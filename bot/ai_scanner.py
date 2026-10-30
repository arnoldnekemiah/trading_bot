"""AI scanner (FR-36): every AI_SCAN_MINUTES, while its market is open, the AI reads each watched instrument (the
bot's ANALYZE: the numbers and the M15 chart image) and gives its best trade.

Discipline (after 28 Oct 2026, when one scan opened three correlated trades at once): every pair's idea is collected
first, then at most MAX_AI_PER_SCAN is acted on, the best by grade:
- Auto on a demo account, scanner on (/ai on), a pair in AUTO_SYMBOLS, grade in AUTO_GRADES, fewer than
  AI_MAX_OPEN AI trades open: sent as AI_TRADE auto=true; the bot trades it by itself with the normal risk check,
  sizing, SL/TP and the 8 h time exit.
- Approve, or a weak idea in Auto: sent to Telegram with Yes/No; Yes sends AI_TRADE as the owner.
- Every other idea is tracked as a paper trade (AI_PAPER), with why it was not traded: lower-ranked, against the
  H1 / H4 trend, or betting a currency direction an open bot trade already holds. Analytics (paper, ai_chart) then
  shows whether the AI's ideas have an edge.
- Off, Watch or scanner off: nothing.

An instrument is skipped before any AI call (no credits used) when the market is closed or outside London/New
York hours (crypto: CRYPTO_HOURS_UTC), a bot position is open on it, it already traded today (one trade per
instrument per day), every open-trade slot is used, a high-impact event on its currencies is less than
NEWS_BUFFER_MIN away (or just happened), the spread is above its cap, an idea on it is still waiting for Yes/No,
or a tested strategy signals on it now (the rules take that trade).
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

from bot.analysis import AI_MAGIC, AI_MAX_OPEN, check_ai_trade
from bot.bus import Ack, Command, CommandType
from bot.news import symbol_currencies
from bot.risk import exposure_block

CRYPTO_HOURS_UTC = (7, 21)
SCAN_SESSIONS = ("London", "New York")
NEWS_BUFFER_MIN = 120  # no AI entry this long before a high-impact event on the pair's currencies
IDEA_TTL_S = 900  # a Yes/No idea expires after 15 minutes (price moves on)
LATE_ACK_WAIT_S = 60  # an AI_TRADE that timed out: look for the bot's answer again after this long
SCAN_OFFSET_MIN = 2  # scan just after the hour's candle has closed
MAX_AI_PER_SCAN = 1  # ideas acted on (traded or asked) per scan; the rest are paper-tracked
AUTO_GRADES = ("strong", "moderate")  # grades the scanner may trade by itself in Auto; weak ones ask Yes/No
# Pairs the scanner may trade by itself. The AI replay (docs/ai-replay-report.md, 400 past moments of the 2025-26
# holdout year) found its ideas that pass the rules above won on gold (+0.28R a trade), BTC (+0.26R) and USDJPY
# (+0.43R) and lost on EURUSD (-0.32R) and GBPUSD (-0.37R). Small samples: ideas on the other pairs are still
# tracked as paper trades, and in Approve they still ask Yes/No.
AUTO_SYMBOLS = ("XAUUSD", "BTCUSD", "USDJPY")
GRADE_RANK = {"strong": 3, "moderate": 2, "weak": 1}

IDEA_SYSTEM = """You are the AI trader of an automated MetaTrader 5 bot. The owner wants the bot to trade: give your \
single best intraday trade on this instrument NOW, from the analysis numbers and the M15 chart image.
- Market entry now: a buy fills at the ask, a sell at the bid.
- Side: with the H4/H1 trend when it is clear; in a range, fade the edge price is closest to; just after a key level \
breaks, trade the break.
- Stop loss beyond the nearest swing or key level that proves the idea wrong, between 0.5 and 4 x ATR(H1) from the \
entry.
- Take profit at the next key level or swing, at least 1.5 x the stop distance (never below 1.2).
- No trade ONLY if the market is closed, the spread is above its cap, or high-impact news for this instrument is \
less than 60 minutes away. A mixed or quiet chart is not a reason: pick the better side and grade it.
Answer with one JSON object and nothing else:
{"trade": true, "side": "buy" or "sell", "stop_loss": price, "take_profit": price, "grade": "strong" or "moderate" \
or "weak", "reasoning": "one or two sentences: trend, level, trigger"}
or {"trade": false, "reasoning": "why"}"""


def next_scan(now: datetime, every_min: int, offset_min: int = SCAN_OFFSET_MIN) -> datetime:
    """The next scan time: every `every_min` minutes from the hour, `offset_min` after the candle close."""
    every = max(1, every_min)
    base = now.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=offset_min)
    while base <= now:
        base += timedelta(minutes=every)
    return base


def in_scan_hours(a: dict, now: datetime) -> bool:
    if not a.get("market_open"):
        return False
    if a.get("is_crypto"):
        return CRYPTO_HOURS_UTC[0] <= now.hour < CRYPTO_HOURS_UTC[1]
    return any(s in SCAN_SESSIONS for s in a.get("sessions") or [])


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


def open_ai_trades(state: dict | None) -> int:
    return sum(1 for p in (state or {}).get("positions") or [] if p.get("ours") and p.get("magic") == AI_MAGIC)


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
    if any(p.get("ours") and p.get("symbol") == symbol for p in state.get("positions") or []):
        return "a bot position is open on it"
    if ((state.get("today") or {}).get("trades_today") or {}).get(symbol, 0) >= 1:
        return "already traded today (one trade per instrument per day)"
    budget = state.get("risk_budget") or {}
    if budget.get("max_open_trades") and budget.get("open_trades", 0) >= budget["max_open_trades"]:
        return "every open-trade slot is used"
    return news_soon(state, symbol, now)


def analysis_skip(a: dict, now: datetime) -> str | None:
    if a.get("error"):
        return a["error"]
    if not in_scan_hours(a, now):
        return "market closed or outside London/New York hours"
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


def check_idea(idea: dict, a: dict) -> str | None:
    side = str(idea.get("side", "")).lower()
    try:
        sl, tp = float(idea["stop_loss"]), float(idea["take_profit"])
    except (KeyError, TypeError, ValueError):
        return "the idea needs numeric stop_loss and take_profit"
    entry = a.get("ask") if side == "buy" else a.get("bid")
    return check_ai_trade(side, float(entry or 0), sl, tp, (a.get("atr") or {}).get("H1"))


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
                         {"role": "user", "content": f"That idea fails the checks: {problem}. Correct the stop and "
                                                     "target (or answer no trade), JSON only."}]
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
    problem: str | None  # why it may not be acted on (trend, exposure), else None


class AiScanner:
    """One scan = every watched instrument once. Telegram wiring (sending, buttons) comes in as callbacks."""

    def __init__(self, llm, *, symbols: list[str], read_state: Callable[[], Awaitable[dict | None]],
                 analyze: Callable[[str], Awaitable[dict]], chart: Callable[[dict], Awaitable[bytes | None]],
                 command: Callable[[Command], Awaitable[Ack | None]],
                 notify: Callable[..., Awaitable[None]], clock: Callable[[], float] = time.time,
                 late_ack: Callable[[str], Awaitable[Ack | None]] | None = None,
                 late_ack_wait_s: float = LATE_ACK_WAIT_S):
        self.llm, self.symbols = llm, symbols
        self.read_state, self.analyze, self.chart = read_state, analyze, chart
        self.command, self.notify = command, notify
        self.clock = clock
        self.late_ack, self.late_ack_wait_s = late_ack, late_ack_wait_s
        self.ideas: dict[str, Idea] = {}  # waiting for Yes/No (Approve)
        self.follow_ups: set[asyncio.Task] = set()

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

    async def scan(self, now: datetime) -> dict[str, str]:
        """{symbol: what happened}; also logged. Ideas are collected for every pair first, then acted on."""
        self._expire()
        state = await self.read_state()
        out: dict[str, str] = {}
        cands: list[Candidate] = []
        for sym in self.symbols:
            try:
                res = await self.consider(sym, now, state)
            except Exception as e:  # one instrument must not stop the others
                logger.exception("ai scanner {} failed", sym)
                res = f"error: {e}"
            if isinstance(res, Candidate):
                cands.append(res)
            else:
                out[sym] = res
        out.update(await self.act(cands, state))
        for sym in self.symbols:
            if sym in out:
                logger.info("ai scanner {}: {}", sym, out[sym])
        return {sym: out[sym] for sym in self.symbols if sym in out}

    async def consider(self, sym: str, now: datetime, state: dict | None) -> Candidate | str:
        why = state_skip(state, sym, now)
        if why:
            return f"skipped: {why}"
        if any(i.symbol == sym for i in self.ideas.values()):
            return "skipped: an idea on it is waiting for your Yes/No"
        a = await self.analyze(sym)
        why = analysis_skip(a, now)
        if why:
            return f"skipped: {why}"
        png = await self.chart(a)
        idea, note = await decide(self.llm, a, png)
        if idea is None:
            return note
        grade = str(idea.get("grade", "weak")).lower()
        args = {"symbol": sym, "side": idea["side"], "sl": float(idea["stop_loss"]), "tp": float(idea["take_profit"]),
                "reasoning": f"[{grade}] {idea.get('reasoning', '')}"[:300]}
        price = a.get("ask") if idea["side"] == "buy" else a.get("bid")
        head = (f"🤖 AI idea (untested) {idea['side'].upper()} {sym} @ ~{price}  SL {args['sl']:g}  "
                f"TP {args['tp']:g}\n{args['reasoning']}")
        held = [(p["symbol"], p["side"]) for p in (state or {}).get("positions") or [] if p.get("ours")]
        problem = trend_problem(idea["side"], a) or exposure_block(sym, idea["side"], held, 1)
        return Candidate(sym, args, grade, head, png, problem)

    async def act(self, cands: list[Candidate], state: dict | None) -> dict[str, str]:
        """The best idea (by grade) is traded (Auto, demo, strong/moderate, AI slots free) or asked (Yes/No); every
        other idea becomes a paper trade with the reason."""
        demo = ((state or {}).get("account") or {}).get("trade_mode") == "demo"
        auto = (state or {}).get("mode") == "auto" and demo
        n_open = open_ai_trades(state)
        results: dict[str, str] = {}
        acted = 0
        for c in sorted((c for c in cands if c.problem is None), key=lambda c: -GRADE_RANK.get(c.grade, 0)):
            if acted >= MAX_AI_PER_SCAN:
                results[c.symbol] = await self.paper(c, "lower-ranked idea this scan")
            elif auto and c.symbol not in AUTO_SYMBOLS:
                results[c.symbol] = await self.paper(c, f"AI ideas on {c.symbol} lost in the replay: paper only")
            elif auto and c.grade in AUTO_GRADES:
                if n_open >= AI_MAX_OPEN:
                    results[c.symbol] = await self.paper(c, f"{n_open} AI trades already open (max {AI_MAX_OPEN})")
                    continue
                results[c.symbol] = await self.trade(c)
                acted += 1
            else:
                results[c.symbol] = await self.ask(c)
                acted += 1
        for c in cands:
            if c.problem is not None:
                results[c.symbol] = await self.paper(c, c.problem)
        return results

    async def trade(self, c: Candidate) -> str:
        cmd = Command(CommandType.AI_TRADE, {**c.args, "auto": True}, actor="ai-scanner", source="telegram")
        ack = await self.command(cmd)
        if ack is None:
            self._follow_up(cmd, c.head)
        result = "no answer from the bot yet (its answer follows)" if ack is None else ack.message
        ok = ack is not None and ack.ok
        await self.notify(f"{c.head}\n{'✅ traded' if ok else '❌ not traded'}: {result}",
                          key=f"ai:{c.symbol}:{result if not ok else self.clock()}", window_s=3 * 3600)
        return ("traded: " if ok else "not traded: ") + result

    async def ask(self, c: Candidate) -> str:
        idea_id = uuid.uuid4().hex[:10]
        self.ideas[idea_id] = Idea(idea_id, c.symbol, c.args, self.clock())
        await self.notify(f"{c.head}\nTrade it? (expires in {IDEA_TTL_S // 60} min)", photo=c.png,
                          buttons=[("✅ Trade it", f"ai:{idea_id}"), ("❌ Skip", f"ax:{idea_id}")],
                          key=f"ai-idea:{idea_id}")
        return "sent for Yes/No" + ("" if c.grade in AUTO_GRADES else f" ({c.grade} idea)")

    async def paper(self, c: Candidate, why: str) -> str:
        ack = await self.command(Command(CommandType.AI_PAPER, {**c.args, "why": why}, actor="ai-scanner",
                                         source="telegram"))
        ok = ack is not None and ack.ok
        return f"paper: {why}" if ok else f"not tracked ({why}): {ack.message if ack else 'no answer'}"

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
