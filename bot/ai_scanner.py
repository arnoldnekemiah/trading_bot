"""AI scanner (FR-36): every AI_SCAN_MINUTES, while its market is open, the AI reads each watched instrument (the
bot's ANALYZE: the numbers and the M15 chart image) and gives its best trade.

- Auto on a demo account, scanner on (/ai on): sent as AI_TRADE auto=true; the bot trades it by itself with the
  normal risk check, sizing, SL/TP and the 8 h time exit of every AI idea.
- Approve: sent to Telegram with Yes/No; Yes sends AI_TRADE as the owner (the bot checks it again at that price).
- Off, Watch or scanner off: nothing.

An instrument is skipped before any AI call (no credits used) when the market is closed or outside London/New
York hours (crypto: CRYPTO_HOURS_UTC), a bot position is open on it, it already traded today (one trade per
instrument per day), every open-trade slot is used, the news blackout is on or starts within NEWS_MARGIN_MIN, the
spread is above its cap, an idea on it is still waiting for Yes/No, or a tested strategy signals on it now (the
rules take that trade).
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from loguru import logger

from bot.analysis import check_ai_trade
from bot.bus import Ack, Command, CommandType
from bot.news import symbol_currencies

CRYPTO_HOURS_UTC = (7, 21)
SCAN_SESSIONS = ("London", "New York")
NEWS_MARGIN_MIN = 15  # also skip this long before the blackout starts (the idea would be refused or rushed)
IDEA_TTL_S = 900  # a Yes/No idea expires after 15 minutes (price moves on)
SCAN_OFFSET_MIN = 2  # scan just after the hour's candle has closed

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
    guard = state.get("news_guard") or {}
    if not guard.get("enabled"):
        return None
    cur = symbol_currencies(symbol)
    before = timedelta(minutes=guard.get("minutes_before", 30) + NEWS_MARGIN_MIN)
    after = timedelta(minutes=guard.get("minutes_after", 30))
    for e in state.get("calendar") or []:
        t = datetime.fromisoformat(e["time"]).astimezone(UTC)
        if (e.get("impact") in guard.get("impact", ["high"]) and e.get("currency") in cur
                and t - before <= now <= t + after):
            return f"news: {e['currency']} {e['title']} at {t:%H:%M} UTC"
    return None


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


class AiScanner:
    """One scan = every watched instrument once. Telegram wiring (sending, buttons) comes in as callbacks."""

    def __init__(self, llm, *, symbols: list[str], read_state: Callable[[], Awaitable[dict | None]],
                 analyze: Callable[[str], Awaitable[dict]], chart: Callable[[dict], Awaitable[bytes | None]],
                 command: Callable[[Command], Awaitable[Ack | None]],
                 notify: Callable[..., Awaitable[None]], clock: Callable[[], float] = time.time):
        self.llm, self.symbols = llm, symbols
        self.read_state, self.analyze, self.chart = read_state, analyze, chart
        self.command, self.notify = command, notify
        self.clock = clock
        self.ideas: dict[str, Idea] = {}  # waiting for Yes/No (Approve)

    def _expire(self) -> None:
        now = self.clock()
        self.ideas = {k: v for k, v in self.ideas.items() if now - v.created < IDEA_TTL_S}

    async def scan(self, now: datetime) -> dict[str, str]:
        """{symbol: what happened}; also logged."""
        self._expire()
        out = {}
        for sym in self.symbols:
            try:
                out[sym] = await self.scan_one(sym, now)
            except Exception as e:  # one instrument must not stop the others
                logger.exception("ai scanner {} failed", sym)
                out[sym] = f"error: {e}"
            logger.info("ai scanner {}: {}", sym, out[sym])
        return out

    async def scan_one(self, sym: str, now: datetime) -> str:
        state = await self.read_state()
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
        args = {"symbol": sym, "side": idea["side"], "sl": float(idea["stop_loss"]), "tp": float(idea["take_profit"]),
                "reasoning": f"[{idea.get('grade', '?')}] {idea.get('reasoning', '')}"[:300]}
        price = a.get("ask") if idea["side"] == "buy" else a.get("bid")
        head = (f"🤖 AI idea (untested) {idea['side'].upper()} {sym} @ ~{price}  SL {args['sl']:g}  "
                f"TP {args['tp']:g}\n{args['reasoning']}")
        demo = ((state or {}).get("account") or {}).get("trade_mode") == "demo"
        if state.get("mode") == "auto" and demo:
            ack = await self.command(Command(CommandType.AI_TRADE, {**args, "auto": True}, actor="ai-scanner",
                                             source="telegram"))
            result = "no answer from the bot" if ack is None else ack.message
            ok = ack is not None and ack.ok
            await self.notify(f"{head}\n{'✅ traded' if ok else '❌ not traded'}: {result}",
                              key=f"ai:{sym}:{result if not ok else self.clock()}", window_s=3 * 3600)
            return ("traded: " if ok else "not traded: ") + result
        idea_id = uuid.uuid4().hex[:10]
        self.ideas[idea_id] = Idea(idea_id, sym, args, self.clock())
        await self.notify(f"{head}\nTrade it? (expires in {IDEA_TTL_S // 60} min)", photo=png,
                          buttons=[("✅ Trade it", f"ai:{idea_id}"), ("❌ Skip", f"ax:{idea_id}")],
                          key=f"ai-idea:{idea_id}")
        return "sent for Yes/No"

    async def resolve(self, idea_id: str, yes: bool, actor: str) -> str:
        """The owner's Yes/No on an idea: Yes sends AI_TRADE as the owner (the bot re-checks it at the new price)."""
        self._expire()
        idea = self.ideas.pop(idea_id, None)
        if idea is None:
            return "This idea expired or was answered already."
        if not yes:
            return "Skipped."
        ack = await self.command(Command(CommandType.AI_TRADE, idea.args, actor=actor, source="telegram"))
        if ack is None:
            return "No answer from the bot (timeout)."
        return ("✅ " if ack.ok else "❌ ") + ack.message
