"""AI scanner (FR-36): every AI_SCAN_MINUTES, while its market is open, the AI reads each watched instrument (the
bot's ANALYZE: the numbers and the M15 chart image) and gives its best trade: at the market now, or as an entry plan
at a level (FR-41) that the bot watches for a few hours, so one AI call can still trade later.

One scan serves every account whose AI scanner is on (owner decision 2026-10-31): the owner's (account 1) and each
client account's, switched by that account's owner (/ai on, the dashboard). Each pair is analysed and asked once;
each account then applies its own state (mode, positions, trades today, slots) and the discipline below.

How often it trades is the administrator's choice (the risk config's `ai` limits, Administration -> Instruments;
owner decision 2026-11-01), read from each bot's state. The defaults are the rules before that day.

Discipline (after 28 Oct 2026, when one scan opened three correlated trades at once): every pair's idea is collected
first, then at most ai.max_per_scan are acted on per account, the best by grade first:
- Auto (demo or live account), scanner on (/ai on), a pair in ai.auto_symbols, a grade in ai.auto_grades, fewer
  than ai.max_open AI trades open or waiting as entry plans: a market idea is sent as AI_TRADE auto=true (the bot
  trades it by itself with the normal risk check, sizing, SL/TP and the 8 h time exit); an entry plan as AI_ENTRY
  (the bot trades it the same way when its price is reached).
- Approve, or a grade not in ai.auto_grades in Auto: a market idea asks Yes/No. The owner's comes to the owner's
  Telegram (Yes sends AI_TRADE as the owner); a client's goes to that account's bot as AI_TRADE ask=true, a normal
  approval request (dashboard and the client's Telegram). An entry plan never asks: it becomes a paper plan.
- Every other idea is tracked as a paper trade (AI_PAPER, or a paper AI_ENTRY that opens when its price comes), with
  why it was not traded: lower-ranked, against the H1 / H4 trend, or betting a currency direction an open bot trade
  on another pair already holds. Analytics (paper, ai_chart) then shows whether the AI's ideas have an edge.
- Off, Watch or scanner off: nothing.

An instrument is skipped before any AI call (no credits used) when the market is closed or outside the scan hours
(ai.sessions; crypto: ai.crypto_start_utc-ai.crypto_end_utc), the pair holds as many bot positions as the risk
limits allow per pair, an AI entry plan waits on it, the AI already traded it ai.max_trades_per_symbol_per_day times
today, every open-trade slot is used, a high-impact event on its currencies is less than NEWS_BUFFER_MIN away (or
just happened), the spread is above its cap, an idea on it is still waiting for Yes/No, or a tested strategy signals
on it now (the rules take that trade).
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from loguru import logger

from bot.analysis import AI_ENTRY_MAX_ATR, AI_ENTRY_MAX_HOURS, AI_MAGIC, check_ai_entry, check_ai_trade
from bot.bus import OWNER_ACCOUNT, Ack, Command, CommandType
from bot.config import AiLimits
from bot.news import symbol_currencies
from bot.risk import exposure_block

NEWS_BUFFER_MIN = 120  # no AI entry this long before a high-impact event on the pair's currencies
IDEA_TTL_S = 900  # a Yes/No idea expires after 15 minutes (price moves on)
LATE_ACK_WAIT_S = 60  # an AI_TRADE that timed out: look for the bot's answer again after this long
SCAN_OFFSET_MIN = 2  # scan just after the hour's candle has closed
GRADE_RANK = {"strong": 3, "moderate": 2, "weak": 1}
ENTRY_KINDS = ("market", "limit", "stop")

IDEA_SYSTEM = f"""You are the AI trader of an automated MetaTrader 5 bot. The owner wants the bot to trade: give your \
single best intraday trade on this instrument from the analysis numbers and the M15 chart image, either at the market \
now or as an entry plan at a level that the bot watches for the next hours.
- Entry "market": now; a buy fills at the ask, a sell at the bid. Use it when price is at a good entry now.
- Entry "limit" (a pull-back to a level: a buy below the price, a sell above it) or "stop" (a break through a level: a \
buy above the price, a sell below it): give entry_price, at most {AI_ENTRY_MAX_ATR:g} x ATR(H1) from the price, and \
valid_hours (1-{AI_ENTRY_MAX_HOURS}). The bot enters at the market if price reaches entry_price in that time; \
otherwise nothing happens. Prefer a plan when price sits in the middle of a range or has run away from the level that \
proves the idea.
- Side: with the H4/H1 trend when it is clear; in a range, fade the edge price is closest to; just after a key level \
breaks, trade the break.
- Stop loss beyond the nearest swing or key level that proves the idea wrong, between 0.5 and 4 x ATR(H1) from the \
entry (entry_price for a plan).
- Take profit at the next key level or swing, at least 1.5 x the stop distance (never below 1.2).
- No trade ONLY if the market is closed, the spread is above its cap, or high-impact news for this instrument is \
less than 60 minutes away. A mixed or quiet chart is not a reason: pick the better side and grade it.
Answer with one JSON object and nothing else:
{{"trade": true, "side": "buy" or "sell", "entry": "market" or "limit" or "stop", "entry_price": price (limit or \
stop only), "valid_hours": 1-{AI_ENTRY_MAX_HOURS} (limit or stop only), "stop_loss": price, "take_profit": price, \
"grade": "strong" or "moderate" or "weak", "reasoning": "one or two sentences: trend, level, trigger"}}
or {{"trade": false, "reasoning": "why"}}"""


def limits(state: dict | None) -> AiLimits:
    """The administrator's AI limits as the account's bot published them (defaults for a bot that publishes none)."""
    data = (state or {}).get("ai_limits") or {}
    try:
        return AiLimits.model_validate({k: v for k, v in data.items() if k in AiLimits.model_fields})
    except ValueError:
        return AiLimits()


def next_scan(now: datetime, every_min: int, offset_min: int = SCAN_OFFSET_MIN) -> datetime:
    """The next scan time: every `every_min` minutes from the hour, `offset_min` after the candle close."""
    every = max(1, every_min)
    base = now.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=offset_min)
    while base <= now:
        base += timedelta(minutes=every)
    return base


def in_scan_hours(a: dict, now: datetime, lim: AiLimits | None = None) -> bool:
    lim = lim or AiLimits()
    if not a.get("market_open"):
        return False
    if a.get("is_crypto"):
        return lim.crypto_start_utc <= now.hour < lim.crypto_end_utc
    return any(s in lim.sessions for s in a.get("sessions") or [])


def scan_hours_text(lim: AiLimits) -> str:
    return f"{', '.join(lim.sessions) or 'no session'}; crypto {lim.crypto_start_utc:02d}-{lim.crypto_end_utc:02d} UTC"


def limits_text(state: dict | None) -> str:
    """/ai: what the administrator lets the scanner do (FR-41)."""
    lim = limits(state)
    return (f"Trades by itself (Auto): {', '.join(lim.auto_symbols) or 'no pair'}, {'/'.join(lim.auto_grades) or 'no'} "
            f"ideas; up to {lim.max_per_scan} per scan, {lim.max_open} open or waiting, "
            f"{lim.max_trades_per_symbol_per_day} per pair a day. Scans: {scan_hours_text(lim)}.")


def entries_lines(state: dict | None) -> list[str]:
    """/ai: the entry plans the bot is watching."""
    def g(v: object) -> str:
        return f"{v:g}" if isinstance(v, int | float) else "?"

    out = [f"⏳ {str(e.get('side', '')).upper()} {e.get('symbol')} {e.get('kind')} at {g(e.get('price'))} until "
           f"{str(e.get('until', ''))[11:16]} UTC (SL {g(e.get('sl'))} TP {g(e.get('tp'))})"
           + (" - paper" if e.get("paper") else "") for e in (state or {}).get("ai_entries") or []]
    return ["Entry plans waiting for their price:", *out] if out else []


def news_soon(state: dict, symbol: str, now: datetime) -> str | None:
    """A high-impact event on the pair's currencies within NEWS_BUFFER_MIN ahead or the guard's minutes after
    (whether or not the news guard is on: an AI idea placed just before big news is a coin toss)."""
    guard = state.get("news_guard") or {}
    impacts = guard.get("impact", ["high"]) if guard.get("enabled") else ["high"]
    cur = symbol_currencies(symbol)
    before = timedelta(minutes=NEWS_BUFFER_MIN)
    after = timedelta(minutes=guard.get("minutes_after", 30))
    for e in state.get("calendar") or []:
        t = datetime.fromisoformat(e["time"]).astimezone(UTC)
        if e.get("impact") in impacts and e.get("currency") in cur and t - before <= now <= t + after:
            return f"news: {e['currency']} {e['title']} at {t:%H:%M} UTC"
    return None


def trend_problem(side: str, a: dict) -> str | None:
    """An AI idea must agree with the H1 bias and not fight the H4 bias of the analysis."""
    t = a.get("trend") or {}
    want, against = ("up", "down") if side == "buy" else ("down", "up")
    h1, h4 = (t.get("H1") or {}).get("bias"), (t.get("H4") or {}).get("bias")
    if h1 != want:
        return f"against the H1 trend ({h1 or 'unknown'})"
    if h4 == against:
        return f"against the H4 trend ({h4})"
    return None


NO_CREDITS = "the AI provider is out of credits"
CREDITS_ALERT_S = 6 * 3600  # the administrator's "out of credits" alert repeats at most this often


def out_of_credits(error: object) -> bool:
    """OpenRouter's refusal for an empty balance (HTTP 402, "requires more credits")."""
    text = str(error).lower()
    return "402" in text and "credit" in text


def scanning(state: dict | None) -> bool:
    """An account's scanner is working: switched on and its mode may trade (Approve or Auto)."""
    return bool(state and state.get("ai_auto") and state.get("mode") in ("approve", "auto"))


def open_ai_trades(state: dict | None) -> int:
    return sum(1 for p in (state or {}).get("positions") or [] if p.get("ours") and p.get("magic") == AI_MAGIC)


def waiting_entries(state: dict | None, paper: bool = False) -> int:
    """The account's AI entry plans waiting for their price (trading ones, or paper ones)."""
    return sum(1 for e in (state or {}).get("ai_entries") or [] if bool(e.get("paper")) == paper)


def state_skip(state: dict | None, symbol: str, now: datetime) -> str | None:
    """Why the scanner does not look at `symbol` now (from the bot's state alone), else None."""
    if not state:
        return "no state from the bot"
    if not state.get("ai_auto"):
        return "AI scanner off"
    if state.get("mode") not in ("approve", "auto"):
        return f"mode {state.get('mode')}"
    if not state.get("connected"):
        return "MT5 not connected"
    lim, today = limits(state), state.get("today") or {}
    per_pair = (state.get("ai_limits") or {}).get("max_open_per_symbol") or 1
    here = sum(1 for p in state.get("positions") or [] if p.get("ours") and p.get("symbol") == symbol)
    if here >= per_pair:
        return "a bot position is open on it" if per_pair == 1 else \
            f"{here} bot positions open on it (max {per_pair} per pair)"
    if any(e.get("symbol") == symbol for e in state.get("ai_entries") or []):
        return "an AI entry plan is waiting on it"
    done = (today.get("ai_trades_today") if "ai_trades_today" in today else today.get("trades_today") or {}) or {}
    if done.get(symbol, 0) >= lim.max_trades_per_symbol_per_day:
        return (f"already traded today ({done[symbol]} AI trade(s); max {lim.max_trades_per_symbol_per_day} per pair "
                "a day)")
    budget = state.get("risk_budget") or {}
    if budget.get("max_open_trades") and budget.get("open_trades", 0) >= budget["max_open_trades"]:
        return "every open-trade slot is used"
    return news_soon(state, symbol, now)


def analysis_skip(a: dict, now: datetime) -> str | None:
    if a.get("error"):
        return a["error"]
    if not a.get("market_open"):
        return "market closed"
    if a.get("spread_ok") is False:
        return f"spread {a.get('spread_points')} above the cap {a.get('max_spread_points')}"
    rules = [s["strategy"] for s in a.get("strategies") or [] if s.get("enabled") and s.get("signal")]
    if rules:
        return f"{', '.join(rules)} signals now: the tested rules take it"
    return None


def idea_messages(a: dict, png: bytes | None) -> list[dict]:
    import base64

    data = {k: v for k, v in a.items() if k not in ("chart", "mode")}
    text = f"Analysis of {a.get('symbol')} at {a.get('time')} (JSON):\n{json.dumps(data, default=str)[:12000]}"
    content: list[dict] | str = text
    if png:
        url = "data:image/png;base64," + base64.b64encode(png).decode()
        content = [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": url}}]
    return [{"role": "system", "content": IDEA_SYSTEM}, {"role": "user", "content": content}]


def parse_idea(text: str) -> dict:
    """The JSON object in the model's answer; {"trade": false, ...} when there is none."""
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        return {"trade": False, "reasoning": f"no JSON in the answer: {text[:120]}"}
    try:
        out = json.loads(text[i:j + 1])
    except ValueError:
        return {"trade": False, "reasoning": f"unreadable answer: {text[i:i + 120]}"}
    return out if isinstance(out, dict) else {"trade": False, "reasoning": "the answer was not an object"}


def entry_kind(idea: dict) -> str:
    """"market" (also when the answer gives none), "limit" or "stop"; anything else as written (refused)."""
    return str(idea.get("entry") or "market").lower().strip()


def check_idea(idea: dict, a: dict) -> str | None:
    side = str(idea.get("side", "")).lower()
    try:
        sl, tp = float(idea["stop_loss"]), float(idea["take_profit"])
    except (KeyError, TypeError, ValueError):
        return "the idea needs numeric stop_loss and take_profit"
    now_price = float((a.get("ask") if side == "buy" else a.get("bid")) or 0)
    atr_h1 = (a.get("atr") or {}).get("H1")
    kind = entry_kind(idea)
    if kind == "market":
        return check_ai_trade(side, now_price, sl, tp, atr_h1)
    if kind not in ENTRY_KINDS:
        return f"entry must be market, limit or stop, not {kind!r}"
    try:
        price = float(idea["entry_price"])
    except (KeyError, TypeError, ValueError):
        return f"a {kind} entry needs a numeric entry_price"
    return check_ai_entry(side, kind, price, now_price, sl, tp, atr_h1)


def entry_hours(idea: dict) -> int:
    try:
        return max(1, min(AI_ENTRY_MAX_HOURS, round(float(idea.get("valid_hours") or AI_ENTRY_MAX_HOURS))))
    except (TypeError, ValueError):
        return AI_ENTRY_MAX_HOURS


async def decide(llm, a: dict, png: bytes | None) -> tuple[dict | None, str]:
    """(idea, note): a checked idea or None with the reason. One retry when the first idea fails the checks."""
    messages = idea_messages(a, png)
    for attempt in range(2):
        msg, _ = await llm.complete(messages, [])
        answer = (msg.get("content") or "").strip()
        idea = parse_idea(answer)
        if not idea.get("trade"):
            return None, f"no trade: {idea.get('reasoning', '')}"[:300]
        problem = check_idea(idea, a)
        if problem is None:
            idea["side"] = str(idea["side"]).lower()
            return idea, "ok"
        if attempt == 0:
            messages += [{"role": "assistant", "content": answer},
                         {"role": "user", "content": f"That idea fails the checks: {problem}. Correct the entry, "
                                                     "stop and target (or answer no trade), JSON only."}]
    return None, f"idea refused: {problem}"


@dataclass
class Idea:
    id: str
    symbol: str
    args: dict
    created: float


@dataclass
class Candidate:
    """A checked AI idea on one pair, before the scan decides what to do with it."""

    symbol: str
    args: dict
    grade: str
    head: str
    png: bytes | None
    problem: str | None  # why no account may act on it (against the trend), else None
    entry: dict | None = None  # an entry plan: {kind, price, until (ISO UTC)}; None = at the market now


@dataclass
class Target:
    """An account the scan acts for, with its bot's state and a way to send it commands."""

    account_id: int
    state: dict | None
    command: Callable[[Command], Awaitable[Ack | None]]
    symbols: frozenset[str] | None = None  # a client account's AI pairs (FR-39); None = every watched pair

    @property
    def owner(self) -> bool:
        return self.account_id == OWNER_ACCOUNT


class AiScanner:
    """One scan = every watched instrument once, for the owner's account and every client account whose scanner is
    on. Telegram wiring (sending, buttons) and the client accounts come in as callbacks."""

    def __init__(self, llm, *, symbols: list[str], read_state: Callable[[], Awaitable[dict | None]],
                 analyze: Callable[[str], Awaitable[dict]], chart: Callable[[dict], Awaitable[bytes | None]],
                 command: Callable[[Command], Awaitable[Ack | None]],
                 notify: Callable[..., Awaitable[None]], clock: Callable[[], float] = time.time,
                 late_ack: Callable[[str], Awaitable[Ack | None]] | None = None,
                 late_ack_wait_s: float = LATE_ACK_WAIT_S,
                 clients: Callable[[], Awaitable[list[Target]]] | None = None):
        self.llm, self.symbols = llm, symbols
        self.read_state, self.analyze, self.chart = read_state, analyze, chart
        self.command, self.notify = command, notify
        self.clock = clock
        self.late_ack, self.late_ack_wait_s = late_ack, late_ack_wait_s
        self.clients = clients  # client accounts whose AI scanner is on (their bots online)
        self.ideas: dict[str, Idea] = {}  # the owner's, waiting for Yes/No in Telegram
        self.follow_ups: set[asyncio.Task] = set()
        self.last: dict[int, dict[str, str]] = {}  # the last scan's results per account id
        self.no_credits = False  # this scan: the AI provider refused for credits, so no more AI calls

    def _follow_up(self, cmd: Command, head: str) -> None:
        """A trade command that timed out may still have been carried out: report it when the late ack arrives."""
        if self.late_ack is None:
            return

        async def check() -> None:
            await asyncio.sleep(self.late_ack_wait_s)
            ack = await self.late_ack(cmd.id)
            if ack is None:
                text = f"{head}\n⚠️ still no answer from the bot: check /status and the Journal"
            else:
                text = f"{head}\n{'✅ traded after all' if ack.ok else '❌ not traded'}: {ack.message}"
            await self.notify(text, key=f"ai-late:{cmd.id}", window_s=3 * 3600)

        task = asyncio.create_task(check())
        self.follow_ups.add(task)
        task.add_done_callback(self.follow_ups.discard)

    def _expire(self) -> None:
        now = self.clock()
        self.ideas = {k: v for k, v in self.ideas.items() if now - v.created < IDEA_TTL_S}

    async def targets(self) -> list[Target]:
        """The owner's account (always: its state says whether its scanner is on) and the client accounts."""
        owner = Target(OWNER_ACCOUNT, await self.read_state(), self.command)
        return [owner, *(await self.clients() if self.clients is not None else [])]

    async def scan(self, now: datetime, targets: list[Target] | None = None) -> dict[str, str]:
        """The owner's {symbol: what happened}; every account's results are in self.last and logged. Ideas are
        collected for every pair first (one AI call per pair for all accounts), then each account acts."""
        self._expire()
        self.no_credits = False
        targets = targets if targets is not None else await self.targets()
        out: dict[int, dict[str, str]] = {t.account_id: {} for t in targets}
        cands: list[tuple[Candidate, set[int]]] = []
        for sym in self.symbols:
            try:
                res = await self.consider(sym, now, targets, out)
            except Exception as e:  # one instrument must not stop the others
                if out_of_credits(e):  # every later call would fail the same way: stop asking, tell the admin
                    self.no_credits = True
                    logger.error("ai scanner {}: {}", sym, NO_CREDITS)
                else:
                    logger.exception("ai scanner {} failed", sym)
                for t in targets:
                    out[t.account_id].setdefault(sym, f"error: {NO_CREDITS}" if self.no_credits else f"error: {e}")
                continue
            if res is not None:
                cands.append(res)
        for t in targets:
            out[t.account_id].update(await self.act([c for c, who in cands if t.account_id in who], t))
        self.last = {aid: {sym: res[sym] for sym in self.symbols if sym in res} for aid, res in out.items()}
        if self.no_credits:
            await self.notify(f"⚠️ AI scanner: {NO_CREDITS} (OpenRouter refused with 402), so no AI ideas for any "
                              "account. Add credits at openrouter.ai → Settings → Credits; the next hourly scan "
                              "picks them up.", key="ai-credits", window_s=CREDITS_ALERT_S)
        for aid, res in self.last.items():
            for sym, what in res.items():
                logger.info("ai scanner {}{}: {}", "" if aid == OWNER_ACCOUNT else f"account {aid} ", sym, what)
        return self.last[OWNER_ACCOUNT]

    async def consider(self, sym: str, now: datetime, targets: list[Target],
                       out: dict[int, dict[str, str]]) -> tuple[Candidate, set[int]] | None:
        """The pair's checked idea and the accounts that may act on it; the others' reasons go to `out`. No AI call
        when no account may act on the pair."""
        live: list[Target] = []
        for t in targets:
            why = state_skip(t.state, sym, now)
            if why is None and t.symbols is not None and sym not in t.symbols:
                why = "not one of this account's AI pairs"
            if why is None and t.owner and any(i.symbol == sym for i in self.ideas.values()):
                why = "an idea on it is waiting for your Yes/No"
            if why:
                out[t.account_id][sym] = f"skipped: {why}"
            else:
                live.append(t)
        if not live:
            return None
        a = await self.analyze(sym)
        why = analysis_skip(a, now) or (NO_CREDITS if self.no_credits else None)
        if why:
            for t in live:
                out[t.account_id][sym] = f"skipped: {why}"
            return None
        for t in live:  # each account's scan hours (the administrator's ai limits)
            if not in_scan_hours(a, now, lim := limits(t.state)):
                out[t.account_id][sym] = f"skipped: outside the AI scan hours ({scan_hours_text(lim)})"
        live = [t for t in live if sym not in out[t.account_id]]
        if not live:
            return None
        png = await self.chart(a)
        idea, note = await decide(self.llm, a, png)
        if idea is None:
            for t in live:
                out[t.account_id][sym] = note
            return None
        grade = str(idea.get("grade", "weak")).lower()
        args = {"symbol": sym, "side": idea["side"], "sl": float(idea["stop_loss"]), "tp": float(idea["take_profit"]),
                "reasoning": f"[{grade}] {idea.get('reasoning', '')}"[:300]}
        price = a.get("ask") if idea["side"] == "buy" else a.get("bid")
        entry = None
        kind = entry_kind(idea)
        if kind == "market":
            head = f"🤖 AI idea (untested) {idea['side'].upper()} {sym} @ ~{price}"
        else:
            until = now + timedelta(hours=entry_hours(idea))
            entry = {"kind": kind, "price": float(idea["entry_price"]), "until": until.isoformat()}
            head = (f"🤖 AI entry plan (untested) {idea['side'].upper()} {sym} {kind} at {entry['price']:g} until "
                    f"{until:%H:%M} UTC (now ~{price})")
        head += f"  SL {args['sl']:g}  TP {args['tp']:g}\n{args['reasoning']}"
        problem = trend_problem(idea["side"], a)
        return Candidate(sym, args, grade, head, png, problem, entry), {t.account_id for t in live}

    async def act(self, cands: list[Candidate], target: Target) -> dict[str, str]:
        """For one account: the best ideas (by grade, up to ai.max_per_scan) are traded or watched as entry plans
        (Auto, a grade in ai.auto_grades, AI slots free) or asked (Yes/No; an entry plan then becomes a paper plan);
        every other idea becomes a paper trade with the reason."""
        state = target.state or {}
        lim = limits(state)
        auto = state.get("mode") == "auto"
        n_open = open_ai_trades(state) + waiting_entries(state)
        held = [(p["symbol"], p["side"]) for p in state.get("positions") or [] if p.get("ours")]
        # the currency exposure guard is about other pairs; more trades on the same pair follow the per-pair limits
        problem = {c.symbol: c.problem or exposure_block(c.symbol, c.args["side"],
                                                         [h for h in held if h[0] != c.symbol], 1) for c in cands}
        results: dict[str, str] = {}
        acted = 0
        for c in sorted((c for c in cands if problem[c.symbol] is None), key=lambda c: -GRADE_RANK.get(c.grade, 0)):
            if acted >= lim.max_per_scan:
                results[c.symbol] = await self.paper(target, c, "lower-ranked idea this scan")
            elif auto and c.symbol not in lim.auto_symbols:
                results[c.symbol] = await self.paper(target, c, f"the AI does not trade {c.symbol} by itself "
                                                                "(Administration → Instruments): paper only")
            elif auto and c.grade in lim.auto_grades:
                if n_open >= lim.max_open:
                    results[c.symbol] = await self.paper(target, c, f"{n_open} AI trades open or waiting "
                                                                    f"(max {lim.max_open})")
                    continue
                ok, results[c.symbol] = await self.trade(target, c)
                acted += 1
                n_open += ok
            elif c.entry is not None:
                why = f"a {c.grade} idea" if auto else f"mode {state.get('mode')}"
                results[c.symbol] = await self.paper(target, c, f"entry plans trade only by themselves in Auto ({why})")
            else:
                results[c.symbol] = await self.ask(target, c)
                acted += 1
        for c in cands:
            if problem[c.symbol] is not None:
                results[c.symbol] = await self.paper(target, c, problem[c.symbol])
        return results

    async def trade(self, target: Target, c: Candidate) -> tuple[bool, str]:
        """(sent ok, what happened): a market idea traded now, or an entry plan the bot now watches."""
        if c.entry is not None:
            cmd = Command(CommandType.AI_ENTRY, {**c.args, **c.entry, "paper": False}, actor="ai-scanner",
                          source="telegram")
        else:
            cmd = Command(CommandType.AI_TRADE, {**c.args, "auto": True}, actor="ai-scanner", source="telegram")
        ack = await target.command(cmd)
        if ack is None and target.owner and c.entry is None:
            self._follow_up(cmd, c.head)
        result = "no answer from the bot yet (its answer follows)" if ack is None else ack.message
        ok = ack is not None and ack.ok
        done = ("⏳ waiting for its price" if c.entry is not None else "✅ traded") if ok else \
            ("❌ not watched" if c.entry is not None else "❌ not traded")
        if target.owner:  # a client's trade reaches the client's chat as its bot's "trade opened" event
            await self.notify(f"{c.head}\n{done}: {result}",
                              key=f"ai:{c.symbol}:{result if not ok else self.clock()}", window_s=3 * 3600)
        if c.entry is not None:
            return ok, ("entry plan: " if ok else "entry plan not watched: ") + result
        return ok, ("traded: " if ok else "not traded: ") + result

    async def ask(self, target: Target, c: Candidate) -> str:
        weak = "" if c.grade in limits(target.state).auto_grades else f" ({c.grade} idea)"
        if not target.owner:  # the client account's own approval: dashboard and the client's Telegram
            ack = await target.command(Command(CommandType.AI_TRADE, {**c.args, "ask": True}, actor="ai-scanner",
                                               source="telegram"))
            if ack is None or not ack.ok:
                return f"not offered: {ack.message if ack else 'no answer from the bot'}"
            return "sent for Yes/No" + weak
        idea_id = uuid.uuid4().hex[:10]
        self.ideas[idea_id] = Idea(idea_id, c.symbol, c.args, self.clock())
        await self.notify(f"{c.head}\nTrade it? (expires in {IDEA_TTL_S // 60} min)", photo=c.png,
                          buttons=[("✅ Trade it", f"ai:{idea_id}"), ("❌ Skip", f"ax:{idea_id}")],
                          key=f"ai-idea:{idea_id}")
        return "sent for Yes/No" + weak

    async def paper(self, target: Target, c: Candidate, why: str) -> str:
        """Tracked without risk: a market idea opens a paper trade now, an entry plan when its price comes."""
        if c.entry is not None:
            cmd = Command(CommandType.AI_ENTRY, {**c.args, **c.entry, "paper": True, "why": why}, actor="ai-scanner",
                          source="telegram")
        else:
            cmd = Command(CommandType.AI_PAPER, {**c.args, "why": why}, actor="ai-scanner", source="telegram")
        ack = await target.command(cmd)
        ok = ack is not None and ack.ok
        what = "paper plan" if c.entry is not None else "paper"
        return f"{what}: {why}" if ok else f"not tracked ({why}): {ack.message if ack else 'no answer'}"

    async def resolve(self, idea_id: str, yes: bool, actor: str) -> str:
        """The owner's Yes/No on an idea: Yes sends AI_TRADE as the owner (the bot re-checks it at the new price)."""
        self._expire()
        idea = self.ideas.pop(idea_id, None)
        if idea is None:
            return "This idea expired or was answered already."
        if not yes:
            return "Skipped."
        cmd = Command(CommandType.AI_TRADE, idea.args, actor=actor, source="telegram")
        ack = await self.command(cmd)
        if ack is None:
            a = idea.args
            self._follow_up(cmd, f"🤖 AI idea {str(a.get('side', '')).upper()} {idea.symbol} SL {a.get('sl')} "
                                 f"TP {a.get('tp')}")
            return "No answer from the bot yet (timeout); its answer follows."
        return ("✅ " if ack.ok else "❌ ") + ack.message
