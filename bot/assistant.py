"""Telegram conversation mode: plain-language chat with the bot through OpenRouter (an OpenAI-compatible API).

The owner writes ("why no trade today?", "switch to watch", "turn on volume profile for EURUSD"); a model answers
with tools over the bot's own data and commands:

- read tools (status, strategies, signals, performance, test evidence, trade plan, report, market analysis, economic
  calendar) run at once. analyze_market also shows the model the chart as an image and sends it to the chat;
- action tools (mode, test trade, stop / close all, strategy pause or symbols, take a rule setup, an AI chart trade
  idea) only PROPOSE: the Telegram service
  shows a Confirm / Cancel button and nothing happens until the owner taps Confirm. The command then goes over the
  Redis bus exactly like /approve or the dashboard, so the bot applies its own checks and audits it.

Everything the model sends is validated here (modes, symbols, strategies); there are no tools for risk limits,
max spreads, credentials or live trading: those stay with the owner (dashboard, .env). Model and fallbacks come
from OPENROUTER_MODEL / OPENROUTER_FALLBACK_MODELS (an OpenRouter model id or "@preset/<name>").
"""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from loguru import logger

from bot import commands
from bot.ai_scanner import limits
from bot.analysis import AI_MAX_HOLD_MINUTES, AI_RETIRED, ai_trading, chart_lines, check_ai_trade
from bot.bus import Bus, Command, CommandType
from bot.instruments import NO_CRYPTO, SCALP_STRATEGIES, is_crypto, normalise
from bot.news import format_calendar
from bot.strategy_admin import ConfigChangeRefused, set_symbols, strategy_names

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
APP_TITLE = "Neketrader trading bot"
MAX_STEPS = 6  # model turns per message (tool calls in between)
CONFIRM_TTL_S = 300  # a proposed action expires after 5 minutes
CHAT_SOURCE = "telegram-chat"  # the audit source of an action confirmed from the conversation (FR-55)
ANALYSIS_TTL_S = 600  # an AI trade idea must rest on an analysis from the last 10 minutes
DEFAULT_SYMBOLS = ("XAUUSD", "EURUSD", "GBPUSD", "USDJPY")  # never crypto (bot.instruments)
MODES = ("off", "watch", "approve", "auto")
STRATEGY_INFO = {
    "session_breakout": "Asian-range breakout at the London open (15-minute chart)",
    "order_block": "order blocks: first return to the last opposite candle before a structure-breaking impulse (M15)",
    "supply_demand": "supply and demand zones: a base of small candles and a strong leg-out, first return (M15)",
    "volume_profile": "previous-session volume profile: value-area breakout with a retest, POC bounce, value-area "
                      "reversal (M15)",
    "quiet_range": "quiet-hours range fade (M5)",
    "scalp_reversion": "scalping (Gold, and BTCUSD as the one crypto exception): fade of a Bollinger-band extreme "
                       "for a small target, closes within about 90 minutes (M5); its own trades per day; switched "
                       "on per pair by the administrator only (Strategies page or /scalp)",
    "scalp_breakout": "scalping the US open on BTCUSD: the first M5 close beyond the 13:30-14:00 UTC range, 1.5R "
                      "target, out by 20:00 UTC; the one crypto exception, switched on by the administrator only "
                      "(Strategies page or /scalp)",
    "trend_pullback": "trend pullback (H1): with the trend of the 50/200 EMAs, buys or sells the candle that closes "
                      "back across the 20 EMA after a pullback; holds up to three days",
}


class LLMError(RuntimeError):
    pass


# --------------------------------------------------------------------------- OpenRouter


class OpenRouterChat:
    """chat/completions with tools; tries each model in turn (like the accountanta_ai preset chain)."""

    def __init__(self, api_key: str, models: list[str], app_url: str = "http://localhost", timeout_s: float = 60,
                 transport=None, max_tokens: int = 1200, temperature: float = 0.2):
        self.models = [m for m in models if m]
        self._key, self.app_url, self.timeout_s, self.transport = api_key, app_url, timeout_s, transport
        self.max_tokens, self.temperature = max_tokens, temperature
        self.usage: list[dict] = []  # the last answers' OpenRouter usage (tokens and, when given, the USD cost)
        self.on_usage: Callable[[dict], None] | None = None  # told about every answer's usage (the daily count)

    async def complete(self, messages: list[dict], tools: list[dict]) -> tuple[dict, str]:
        import httpx

        headers = {"Authorization": f"Bearer {self._key}", "HTTP-Referer": self.app_url, "X-Title": APP_TITLE}
        errors = []
        async with httpx.AsyncClient(timeout=self.timeout_s, transport=self.transport) as client:
            for model in self.models:
                body = {"model": model, "messages": messages, "max_tokens": self.max_tokens,
                        "temperature": self.temperature, "usage": {"include": True}}
                if tools:  # the AI scanner asks for a plain JSON answer, without tools
                    body.update(tools=tools, tool_choice="auto")
                try:
                    r = await client.post(OPENROUTER_URL, headers=headers, json=body)
                    data = r.json()
                    if r.status_code != 200 or "error" in data:
                        raise LLMError(f"{r.status_code}: {str(data.get('error', data))[:300]}")
                    msg = data["choices"][0]["message"]
                    usage = data.get("usage") or {}
                    self.usage.append(usage)
                    del self.usage[:-200]  # it used to grow for as long as the service ran
                    if self.on_usage is not None:
                        try:
                            self.on_usage(usage)
                        except Exception as e:  # counting must never cost an answer
                            logger.error("assistant usage not counted: {}", e)
                    logger.info("assistant: {} answered ({} in / {} out tokens)", data.get("model", model),
                                usage.get("prompt_tokens"), usage.get("completion_tokens"))
                    return msg, data.get("model", model)
                except (LLMError, httpx.HTTPError, KeyError, IndexError, ValueError) as e:
                    logger.warning("assistant: model {} failed: {}", model, e)
                    errors.append(f"{model}: {e}")
        raise LLMError("; ".join(errors) or "no model configured")


# --------------------------------------------------------------------------- tools


def _fn(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties or {}, "required": required or []}}}


SYMBOL = {"type": "string", "description": "instrument, e.g. XAUUSD (gold), EURUSD, GBPUSD, USDJPY (no crypto)"}
STRATEGY = {"type": "string", "enum": list(STRATEGY_INFO)}

READ_TOOLS = [
    _fn("get_status", "Live state: mode, MT5 connection, account equity, today's P&L, open positions, risk budget, "
                      "pending approvals, enabled strategies."),
    _fn("get_strategies", "Every strategy with its config version, enabled instruments, settings and pause "
                          "switches."),
    _fn("get_recent_signals", "Recent signals and what happened to each (traded, paper, blocked and why, "
                              "rejected, expired). Use it to explain why a trade did or did not happen.",
        {"limit": {"type": "integer", "minimum": 1, "maximum": 30}, "symbol": SYMBOL}),
    _fn("get_performance", "Closed live and paper trades over the last N days: count, win rate, net result, "
                           "average R, by strategy.", {"days": {"type": "integer", "minimum": 1, "maximum": 365}}),
    _fn("get_strategy_evidence", "Saved test results (walk-forward holdout and full history) for a strategy on an "
                                 "instrument, plus its own live/paper trades. Call before enabling a strategy.",
        {"strategy": STRATEGY, "symbol": SYMBOL}, ["strategy", "symbol"]),
    _fn("show_trade_plan", "Ask the bot to post its current trade plan (zones and levels it is watching) to this "
                           "chat. Read-only: places nothing."),
    _fn("send_report", "Send the performance PDF for the last N days to this chat.",
        {"days": {"type": "integer", "minimum": 1, "maximum": 365}}),
    _fn("analyze_market", "Analyse an instrument now through the bot: trend on H4/H1/M15 (EMA, swings, breaks), ATR, "
                          "key levels with distances, open sessions, spread, news in the next 24 h, and every "
                          "strategy's verdict, plan and any setup that triggers now. You also receive the M15 chart "
                          "as an image, and it is sent to the chat. Call it for any 'analyse / what do you see / "
                          "is there a trade' question.", {"symbol": SYMBOL}, ["symbol"]),
    _fn("get_calendar", "High and medium-impact economic events for the bot's instruments in the next N hours, and "
                        "whether the news guard pauses entries around them.",
        {"hours": {"type": "integer", "minimum": 1, "maximum": 168}}),
]
ACTION_TOOLS = [
    _fn("set_mode", "PROPOSE a mode change (off = nothing; watch = paper trades only; approve = every trade asks "
                    "Yes/No first; auto = orders are sent). Needs the administrator's Confirm.",
        {"mode": {"type": "string", "enum": list(MODES)}, "reason": {"type": "string"}}, ["mode"]),
    _fn("request_trade", "PROPOSE one test trade through the bot's pipeline: market entry now, automatic stop, 1R "
                         "target, closes after 30 minutes, sized by the risk settings. Needs Confirm; in Approve "
                         "mode a Yes/No follows; refused in Off/Watch.",
        {"symbol": SYMBOL, "side": {"type": "string", "enum": ["buy", "sell"]},
         "stop_points": {"type": "number", "exclusiveMinimum": 0, "description": "optional stop distance in points"}},
        ["symbol", "side"]),
    _fn("stop_trading", "PROPOSE stopping now (mode Off). close_positions=true also closes every bot position. "
                        "Needs Confirm.", {"close_positions": {"type": "boolean"}}),
    _fn("close_all_positions", "PROPOSE closing every bot position now (mode unchanged). Needs Confirm."),
    _fn("pause_strategy", "PROPOSE pausing or resuming an enabled strategy on an instrument for now, without "
                          "changing its configuration. Needs Confirm.",
        {"strategy": STRATEGY, "symbol": SYMBOL, "enabled": {"type": "boolean"}}, ["strategy", "symbol", "enabled"]),
    _fn("set_strategy_symbol", "PROPOSE adding (enabled=true) or removing (enabled=false) an instrument from a "
                               "strategy's configuration: a new config version the bot reloads. Needs Confirm.",
        {"strategy": STRATEGY, "symbol": SYMBOL, "enabled": {"type": "boolean"}}, ["strategy", "symbol", "enabled"]),
    _fn("take_setup", "PROPOSE taking a rule-based setup that analyze_market showed triggering now: the bot re-checks "
                      "the strategy on the last closed candle and trades only if it still signals, with the rules' "
                      "entry, stop and target, sized by the risk settings. Approve/Auto only. Needs Confirm.",
        {"symbol": SYMBOL, "strategy": STRATEGY}, ["symbol", "strategy"]),
    _fn("propose_ai_trade", "PROPOSE your own chart-reading trade idea (UNTESTED, not a tested strategy): market "
                            "entry now with your stop loss and take profit. Only after analyze_market on the same "
                            "instrument. The stop must be 0.5-4 x ATR(H1) from price, on the correct side, and "
                            "reward:risk at least 1.2. Sized by the risk settings, closes within 8 h and before the "
                            "daily rollover. Approve/Auto only. Needs Confirm.",
        {"symbol": SYMBOL, "side": {"type": "string", "enum": ["buy", "sell"]},
         "stop_loss": {"type": "number"}, "take_profit": {"type": "number"},
         "reasoning": {"type": "string", "description": "one or two sentences: trend, level, trigger"}},
        ["symbol", "side", "stop_loss", "take_profit", "reasoning"]),
]
TOOLS = READ_TOOLS + ACTION_TOOLS
ACTION_NAMES = {t["function"]["name"] for t in ACTION_TOOLS}
AI_TRADE_TOOLS = {"propose_ai_trade"}  # retired with AI trading (FR-44)


def tools() -> list[dict]:
    """The tools offered to the model: no AI trade idea while AI trading is retired (FR-44)."""
    return TOOLS if ai_trading() else [t for t in TOOLS if t["function"]["name"] not in AI_TRADE_TOOLS]


@dataclass
class PendingAction:
    id: str
    chat_id: int
    tool: str
    args: dict
    summary: str
    created: float = field(default_factory=time.time)


@dataclass
class AssistantReply:
    text: str
    pending: PendingAction | None = None
    photos: list[tuple[str, bytes]] = field(default_factory=list)  # (caption, PNG) charts to send before the text


class ToolInputError(ValueError):
    pass


# --------------------------------------------------------------------------- assistant


class Assistant:
    def __init__(self, settings, bus: Bus, repo, llm, *, on_report: Callable[[int], Awaitable[None]] | None = None,
                 clock: Callable[[], float] = time.time):
        self.settings, self.bus, self.repo, self.llm = settings, bus, repo, llm
        self.on_report = on_report
        self.clock = clock
        n = max(2, int(getattr(settings, "assistant_history_messages", 20)))
        self.max_history = n - n % 2  # whole user/assistant pairs, so history always starts with the user
        self._history: dict[int, list[dict]] = {}
        self._pending: dict[int, PendingAction] = {}
        self._analyses: dict[str, tuple[float, dict]] = {}  # symbol -> (time, ANALYZE data) for AI trade checks
        self._turn_images: list[tuple[str, bytes]] = []  # charts produced by tools in the current reply
        self._tasks: set[asyncio.Task] = set()  # background work started by a tool (the report)
        # set by the Telegram service: analyze(symbol) reads the market through whichever bot is running, and
        # on_timeout(cmd, chat_id) schedules the late answer of a command the bot has not answered yet (FR-55)
        self.analyze: Callable[[str], Awaitable[dict]] | None = None
        self.on_timeout: Callable[[Command, int], None] | None = None

    # conversation ------------------------------------------------------------------

    def reset(self, chat_id: int) -> None:
        self._history.pop(chat_id, None)
        self._pending.pop(chat_id, None)

    def drop_pending(self, chat_id: int) -> None:
        """Forget a proposal that will get no Confirm button (its answer failed or was stopped), so nothing
        half-proposed can be confirmed later (FR-54)."""
        self._pending.pop(chat_id, None)

    async def reply(self, chat_id: int, text: str, actor: str) -> AssistantReply:
        history = self._history.setdefault(chat_id, [])
        messages = [{"role": "system", "content": self.system_prompt()}, *history, {"role": "user", "content": text}]
        proposed: PendingAction | None = None
        answer = ""
        photos: list[tuple[str, bytes]] = []
        for _ in range(MAX_STEPS):
            try:
                msg, _model = await self.llm.complete(messages, tools())
            except LLMError as e:
                logger.error("assistant: no model answered: {}", e)
                if proposed is not None:
                    self.drop_pending(chat_id)
                return AssistantReply("The AI service did not answer (see the logs). Nothing was changed. Commands "
                                      "still work: /help", photos=photos)
            calls = msg.get("tool_calls") or []
            if not calls:
                answer = (msg.get("content") or "").strip() or "I have no answer to that."
                break
            messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
            self._turn_images = []
            for call in calls:
                result, action = await self.run_tool(chat_id, call, proposed)
                if action is not None:
                    proposed = action
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "content": json.dumps(result, default=str)[:8000]})
            if self._turn_images:  # the model reads the charts (image input) after the tool results
                messages.append({"role": "user", "content": [
                    {"type": "text", "text": "Charts from analyze_market (M15, key levels drawn; tool output above "
                                             "has the exact numbers). Read them together with the data."},
                    *({"type": "image_url", "image_url": {"url": "data:image/png;base64," +
                                                          base64.b64encode(png).decode()}}
                      for _, png in self._turn_images)]})
                photos += self._turn_images
        if not answer:  # the steps ran out before an answer: a proposal made on the way gets no Confirm button
            if proposed is not None:
                self.drop_pending(chat_id)
                proposed = None
            answer = "That needed too many steps and nothing was changed; please ask more specifically."
        # the next turn must know what is waiting: tool calls are not kept in the history, so the proposal is
        # noted in the answer the model will read back (and its outcome is added by confirm / cancel)
        noted = answer if proposed is None else \
            f"{answer}\n[proposed, waiting for the administrator's Confirm button: {proposed.summary}]"
        history += [{"role": "user", "content": text}, {"role": "assistant", "content": noted}]
        del history[:-self.max_history]
        return AssistantReply(answer, proposed, photos)

    def pending_for(self, chat_id: int) -> PendingAction | None:
        """The proposal still waiting for this chat's Confirm, if any and not expired."""
        action = self._pending.get(chat_id)
        if action is not None and self.clock() - action.created > CONFIRM_TTL_S:
            self._pending.pop(chat_id, None)
            return None
        return action

    def _note(self, chat_id: int, text: str) -> None:
        """Add what became of a proposal to the last answer in the history, so the model knows next turn."""
        history = self._history.get(chat_id) or []
        if history and history[-1].get("role") == "assistant":
            history[-1] = {**history[-1], "content": f"{history[-1]['content']}\n[{text}]"}

    async def run_tool(self, chat_id: int, call: dict,
                       proposed: PendingAction | None) -> tuple[dict, PendingAction | None]:
        fn = call.get("function") or {}
        name = fn.get("name", "")
        try:
            args = json.loads(fn.get("arguments") or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments must be an object")
        except ValueError:
            return {"error": "arguments were not valid JSON"}, None
        try:
            if name in ACTION_NAMES:
                if proposed is not None:
                    return {"error": "one action at a time: the administrator must answer the first proposal"}, None
                action = self.propose(chat_id, name, args)
                return {"status": "awaiting_confirmation", "summary": action.summary,
                        "note": "NOT done yet: the administrator must tap Confirm under your reply."}, action
            reader = getattr(self, f"tool_{name}", None)
            if reader is None:
                return {"error": f"unknown tool {name}"}, None
            return await reader(**args), None
        except ToolInputError as e:
            return {"error": str(e)}, None
        except TypeError as e:
            return {"error": f"bad arguments for {name}: {e}"}, None
        except Exception as e:  # a broken read must not end the conversation
            logger.exception("assistant tool {} failed", name)
            return {"error": f"{name} failed: {e}"}, None

    def system_prompt(self) -> str:
        now = datetime.now(UTC)
        local = now.astimezone(ZoneInfo(getattr(self.settings, "display_tz", "Africa/Kampala")))
        place = str(getattr(self.settings, "display_tz", "Africa/Kampala")).split("/")[-1].replace("_", " ")
        strategies = "\n".join(f"- {k}: {v}" for k, v in STRATEGY_INFO.items())
        watch = ", ".join(getattr(self.settings, "watchlist_symbols", None) or DEFAULT_SYMBOLS)
        try:  # the administrator's AI limits, as the bot publishes them (FR-41)
            lim = limits(self.bus.read_state())
        except Exception:
            lim = limits(None)
        auto, grades = ", ".join(lim.auto_symbols) or "no pair", " and ".join(lim.auto_grades)
        ai_text = self.ai_text(watch, auto, grades)
        return f"""You are the assistant in the administrator's Telegram chat for an automated trading bot on an \
Exness MetaTrader 5 account (demo unless the account says otherwise). Now: {now:%a %d %b %Y %H:%M} UTC \
({local:%H:%M} {local.tzname()}, {place}).

How the bot works: each instrument is assigned a strategy by walk-forward testing; on every closed candle the \
enabled strategy checks its exact rules; a signal then passes risk checks (open trades per instrument and trades \
per instrument per day as the administrator set them - the rule strategies and scalping each have their own \
daily count -, a cap on open trades, a daily loss stop, a drawdown stop, spread caps, a news blackout). The \
mode decides what happens: off = nothing, watch = paper trades only, approve = the administrator gets Yes/No, \
auto = the order is sent. Every order carries a stop loss and a take profit, sized by the risk settings.
Strategies:
{strategies}

Rules:
1. Use the tools for every fact (state, positions, results, settings, prices). Never invent numbers. get_status \
includes "decisions": each strategy's latest check on a closed candle and why it did or did not signal; use it, and \
show_trade_plan for the levels it is waiting for, to explain why nothing has traded.
2. Mode changes, trades, stopping, closing and strategy changes happen only through the action tools, and an action \
tool only PROPOSES: the administrator must tap Confirm under your reply. Never say an action is done; say it is \
waiting for Confirm.
3. You cannot change risk limits, max spreads, account credentials or live trading. Say the administrator sets those \
on the dashboard or in .env.
4. Before proposing to enable a strategy on an instrument, call get_strategy_evidence and say plainly whether it \
passed testing there.
5. Analysis: for "analyse X", "what do you see", "any trade?" call analyze_market and read the chart image with \
the numbers. Summarise trend per timeframe, the nearest levels, sessions, news ahead, and each strategy's verdict. \
If a rule-based setup triggers now, offer take_setup (say whether that strategy is enabled and tested on the pair). \
{ai_text} The bot does not trade crypto (Bitcoin, Ethereum, \
Litecoin, XRP, ...) on any account: say so when asked about one, and offer no analysis or idea on it. The one \
exception is scalping on BTCUSD, which only the administrator switches on (Strategies page or /scalp); you cannot.
6. News: use get_calendar for "news", "calendar", "what's on today".
7. Reply briefly in plain text for Telegram: no Markdown, no tables. Give times in UTC and {place} time."""

    def ai_text(self, watch: str, auto: str, grades: str) -> str:
        """The AI-trading part of the prompt (FR-36, FR-41), or what to say now that it is retired (FR-44)."""
        if not ai_trading():
            return ("AI trading is retired: the bot trades its rule strategies only. "
                    "Never propose a trade idea of your own; when asked for a trade, read the chart and offer "
                    "take_setup only if a rule-based setup triggers now, otherwise say which strategies watch the "
                    "pair and why none trades yet. There is no AI scanner any more: /ai answers that it is retired.")
        return f"""Otherwise, when the administrator asks for a trade ("any trade?", "trade gold"), give your best \
idea with propose_ai_trade: say it is an UNTESTED AI idea, give the reason (trend, level, trigger), a stop beyond \
the level that proves it wrong and a target at the next level, and grade it strong, moderate or weak. On a demo \
account the owner wants trades: a mixed or quiet chart is not a reason to hold back; pick the better side and \
grade it weak. Decline only when the market is closed, the spread is above its cap, or high-impact news for \
the instrument is less than 60 minutes away. Never promise an outcome.
The AI scanner (/ai on, demo or live account) does this by itself every hour for every watchlist pair ({watch}), \
whether or not a rule strategy trades it: in Auto it trades its {grades} ideas by itself only on {auto} (the \
administrator's choice) and tracks the others as paper trades; in Approve it asks Yes/No. Its idea may be an entry \
plan at a level instead of at the market: the bot watches it for up to a few hours and trades when price gets \
there. So a pair with no rule strategy is still traded through the AI: when asked which pairs are enabled, name \
both the rule strategies' pairs and the AI scanner's. get_status shows whether the scanner is on ("ai_auto"), its \
limits ("ai_limits") and the entry plans waiting ("ai_entries")."""

    # read tools ----------------------------------------------------------------------

    def _symbols(self) -> set[str]:
        out = set(DEFAULT_SYMBOLS)
        risk = self.repo.active_config("risk")
        if risk:
            out |= set(normalise(risk[1].get("symbols") or {}))
        for name in strategy_names():
            row = self.repo.active_config(name)
            if row:
                out |= set(normalise(row[1].get("symbols")))
        return out

    def _symbol(self, value) -> str:
        sym = str(value or "").upper().replace("/", "").strip()
        aliases = {"GOLD": "XAUUSD", "BITCOIN": "BTCUSD", "BTC": "BTCUSD", "ETHEREUM": "ETHUSD", "ETH": "ETHUSD",
                   "LITECOIN": "LTCUSD", "LTC": "LTCUSD", "RIPPLE": "XRPUSD", "XRP": "XRPUSD"}
        sym = aliases.get(sym, sym)
        if is_crypto(sym):
            raise ToolInputError(f"{sym}: {NO_CRYPTO}")
        if sym not in self._symbols():
            raise ToolInputError(f"unknown instrument {value!r}; known: {sorted(self._symbols())}")
        return sym

    @staticmethod
    def _strategy(value) -> str:
        name = str(value or "")
        if name not in strategy_names():
            raise ToolInputError(f"unknown strategy {value!r}; known: {strategy_names()}")
        return name

    async def tool_get_status(self) -> dict:
        state = await asyncio.to_thread(self.bus.read_state) or {}
        age = await asyncio.to_thread(self.bus.heartbeat_age)
        online = age is not None and age <= self.settings.heartbeat_stale_s
        keep = ("mode", "connected", "account", "today", "risk_budget", "pending_approvals", "risk_missing",
                "configs", "switches", "connection_lost_for_s", "server_time", "decisions",
                # FR-55: why it is Off, what it still does in Off, closes it keeps trying, and what blocks entries
                "off_reason", "managing_in_off", "close_retrying", "spread_paused", "news_guard", "instruments",
                "scalping", "missed_candles", "disconnects_today")
        out = {k: state[k] for k in keep if k in state}
        out["bot_online"] = online
        out["heartbeat_age_s"] = None if age is None else round(age)
        if state.get("ts"):
            out["state_age_s"] = max(0, round(time.time() - float(state["ts"])))
        if not online:
            out["note"] = ("The bot is NOT running: everything here is its last published state, not the present. "
                           "A restarted bot starts in Off.")
        out["positions"] = [p for p in state.get("positions", []) if p.get("ours")]
        return out

    async def tool_get_strategies(self) -> dict:
        def read() -> dict:
            switches = self.bus.switches()
            out = {}
            for name in strategy_names():
                row = self.repo.active_config(name)
                if not row:
                    continue
                version, data = row
                out[name] = {"about": STRATEGY_INFO.get(name, ""), "version": version,
                             "timeframe": data.get("timeframe"), "symbols": data.get("symbols") or [],
                             "per_symbol_settings": data.get("overrides") or {},
                             "paused": sorted(k for k, on in switches.items()
                                              if not on and (k == name or k.startswith(name + ":")))}
            return out

        return await asyncio.to_thread(read)

    async def tool_get_recent_signals(self, limit: int = 10, symbol: str | None = None) -> dict:
        sym = self._symbol(symbol) if symbol else None
        rows = await asyncio.to_thread(self.repo.signals, max(1, min(int(limit), 30)), None, sym)
        return {"signals": [{"time_utc": f"{s.created_at:%Y-%m-%d %H:%M}", "strategy": s.strategy, "symbol": s.symbol,
                             "side": s.side, "mode": s.mode, "status": s.status, "why": s.status_reason,
                             "setup": (s.reason or "")[:200]} for s in rows]}

    async def tool_get_performance(self, days: int = 7) -> dict:
        from bot.analytics.metrics import summarize

        start = datetime.now(UTC) - timedelta(days=max(1, min(int(days), 365)))

        def read() -> dict:
            out = {"days": days}
            for kind in ("live", "paper"):
                t = self.repo.trades_frame(kind=kind, status="closed", start=start)
                m = summarize(t)
                out[kind] = {k: m[k] for k in ("trades", "win_rate", "net_profit", "avg_r", "units") if k in m}
                if len(t):
                    by = t.groupby("strategy")["r_multiple"].agg(["count", "mean"]).round(3)
                    out[kind]["by_strategy"] = {k: {"trades": int(v["count"]), "avg_r": float(v["mean"])}
                                                for k, v in by.iterrows()}
            return out

        return await asyncio.to_thread(read)

    async def tool_get_strategy_evidence(self, strategy: str, symbol: str) -> dict:
        name, sym = self._strategy(strategy), self._symbol(symbol)

        def read() -> dict:
            tests = []
            for run in self.repo.backtest_runs(limit=200):
                if run.strategy != name or sym not in (run.symbols or {}).get("symbols", []):
                    continue
                m = run.metrics or {}
                trades = m.get("trades") or 0
                tests.append({"test": run.name, "trades": trades, "avg_r": m.get("avg_r"),
                              "win_rate": round((m.get("wins") or 0) / trades, 3) if trades else None,
                              "period": f"{run.start:%Y-%m-%d} to {run.end:%Y-%m-%d}"})
            row = self.repo.active_config(name)
            enabled = bool(row and sym in (row[1].get("symbols") or []))
            own = self.repo.trades_frame(strategy=name, symbol=sym, status="closed")
            mine = {"trades": int(len(own)),
                    "avg_r": round(float(own["r_multiple"].mean()), 3) if len(own) else None}
            lab = next((part.strip() for v in self.repo.config_versions(name) for part in (v.comment or "").split(";")
                        if part.strip().startswith(f"{sym}: lab ")), None)
            verdict = (lab if lab else
                       "saved test results below (positive avg_r = it made money in that test)" if tests else
                       "no test on record for this instrument: it was not chosen by testing")
            return {"strategy": name, "symbol": sym, "enabled_now": enabled, "verdict": verdict,
                    "saved_tests": tests[:6], "own_closed_trades": mine}

        return await asyncio.to_thread(read)

    async def tool_show_trade_plan(self) -> dict:
        return {"result": await self._send(Command(CommandType.PLAN, {}, actor="assistant", source="telegram"))}

    async def tool_analyze_market(self, symbol: str) -> dict:
        sym = self._symbol(symbol)
        if self.analyze is not None:  # the Telegram service's reader: this bot, else another one that is running
            data = dict(await self.analyze(sym))
            if data.get("error"):
                return {"error": data["error"]}
        else:
            if not await asyncio.to_thread(self.bus.bot_online, self.settings.heartbeat_stale_s):
                return {"error": "the bot is offline (no heartbeat): it is the only one that reads MT5"}
            ack = await asyncio.to_thread(self.bus.send_command, Command(CommandType.ANALYZE, {"symbol": sym},
                                                                         actor="assistant", source="telegram"), 30.0)
            if ack is None:
                return {"error": "no answer from the bot (timeout)"}
            if not ack.ok:
                return {"error": ack.message}
            data = dict(ack.data)
        self._analyses[sym] = (self.clock(), data)
        chart = data.pop("chart", None)
        if chart:
            from bot.reporting.charts import setup_png

            try:
                png = await asyncio.to_thread(setup_png, chart, f"{sym} M15: bias {data.get('bias')}",
                                              lines=chart_lines(data))
                self._turn_images.append((f"{sym} M15 analysis chart", png))
            except Exception as e:
                logger.error("analysis chart failed: {}", e)
        return data

    async def tool_get_calendar(self, hours: int = 48) -> dict:
        state = await asyncio.to_thread(self.bus.read_state) or {}
        hours = max(1, min(int(hours), 168))
        syms = sorted(set(state.get("enabled_symbols") or []) | set(state.get("watchlist") or []))
        tz = getattr(self.settings, "display_tz", "Africa/Kampala")
        return {"calendar": format_calendar(state.get("calendar") or [], datetime.now(UTC), tz, hours,
                                            state.get("news_guard"), syms, status=state.get("news_status")),
                "note": "Forex Factory weekly feed + config/news.csv; next week's events appear when the feed "
                        "rolls over at the weekend."}

    async def tool_send_report(self, days: int = 7) -> dict:
        if self.on_report is None:
            return {"error": "reports are not available here"}
        task = asyncio.get_running_loop().create_task(self.on_report(max(1, min(int(days), 365))))
        self._tasks.add(task)  # keep a reference: an unreferenced task can be collected before it finishes
        task.add_done_callback(self._tasks.discard)
        return {"result": f"the {days}-day report is being built and will arrive as a PDF"}

    # actions -------------------------------------------------------------------------

    def propose(self, chat_id: int, tool: str, args: dict) -> PendingAction:
        """Validate an action the model asked for and park it until the owner confirms (replaces an older one)."""
        if tool == "set_mode":
            mode = str(args.get("mode", "")).lower()
            if mode not in MODES:
                raise ToolInputError(f"mode must be one of {list(MODES)}")
            clean, summary = {"mode": mode, "reason": str(args.get("reason") or "telegram chat")[:200]}, \
                f"Switch the bot to {mode.upper()}"
        elif tool == "request_trade":
            side = str(args.get("side", "")).lower()
            if side not in ("buy", "sell"):
                raise ToolInputError("side must be buy or sell")
            pts = args.get("stop_points")
            if pts is not None:
                try:
                    pts = float(pts)
                except (TypeError, ValueError):
                    raise ToolInputError("stop_points must be a number") from None
                if pts <= 0:
                    raise ToolInputError("stop_points must be > 0")
            sym = self._symbol(args.get("symbol"))
            clean = {"symbol": sym, "side": side, "stop_points": pts}
            summary = (f"Test trade: {side.upper()} {sym} at market, "
                       f"{'automatic stop' if pts is None else f'{pts:g}-point stop'}, 1R target, closes after 30 "
                       f"min, sized by the risk settings (Approve mode asks Yes/No again)")
        elif tool == "stop_trading":
            close = bool(args.get("close_positions"))
            clean = {"close_positions": close}
            summary = "Stop trading now (mode OFF)" + (" and CLOSE every bot position" if close else
                                                        "; open trades keep their stop and target")
        elif tool == "close_all_positions":
            clean, summary = {}, "CLOSE every bot position now (mode unchanged)"
        elif tool in ("pause_strategy", "set_strategy_symbol"):
            name, sym = self._strategy(args.get("strategy")), self._symbol(args.get("symbol"))
            enabled = bool(args.get("enabled"))
            clean = {"strategy": name, "symbol": sym, "enabled": enabled}
            if tool == "set_strategy_symbol" and name in SCALP_STRATEGIES:
                # scalping has its own switch (lab settings, the lab verdict shown first): never through here
                raise ToolInputError("Scalping is switched with /scalp or on the dashboard's Strategies page, not "
                                     "from the chat.")
            if tool == "pause_strategy":
                summary = f"{'Resume' if enabled else 'Pause'} {name} on {sym} (configuration unchanged)"
            else:
                current = list((self.repo.active_config(name) or (0, {}))[1].get("symbols") or [])
                if enabled == (sym in current):
                    raise ToolInputError(f"{name} is already {'enabled' if enabled else 'off'} for {sym}")
                new = current + [sym] if enabled else [s for s in current if s != sym]
                clean["symbols"] = new
                summary = (f"{'Enable' if enabled else 'Disable'} {name} on {sym} (new config version; "
                           f"instruments: {', '.join(new) or 'none'})")
        elif tool == "take_setup":
            name, sym = self._strategy(args.get("strategy")), self._symbol(args.get("symbol"))
            g = self._shown_setup(sym, name)
            clean = {"setup_id": g["setup_id"], "symbol": sym, "strategy": name, "side": g["side"]}
            enabled = sym in ((self.repo.active_config(name) or (0, {}))[1].get("symbols") or [])
            summary = (f"Take the {name} {str(g['side']).upper()} setup on {sym} that the analysis showed (entry "
                       f"~{g['entry']:g}, stop {g['sl']:g}, target {g['tp']:g}), if it still stands on the same "
                       f"candle; sized by the risk settings"
                       + ("" if enabled else f". NOTE: {name} is not enabled on {sym}: not chosen by testing there"))
        elif tool == "propose_ai_trade":
            if not ai_trading():
                raise ToolInputError(AI_RETIRED)
            clean, summary = self._ai_trade(args)
        else:
            raise ToolInputError(f"unknown action {tool}")
        action = PendingAction(secrets.token_hex(4), chat_id, tool, clean, summary, created=self.clock())
        self._pending[chat_id] = action
        return action

    def _shown_setup(self, sym: str, name: str) -> dict:
        """The setup a fresh analyze_market showed for this strategy, with the id it is taken by (FR-55: "Take"
        trades exactly what was shown, never a re-run of the rules at confirm time)."""
        seen = self._analyses.get(sym)
        if seen is None or self.clock() - seen[0] > ANALYSIS_TTL_S:
            raise ToolInputError(f"call analyze_market for {sym} first: a setup is taken from a fresh analysis")
        row = next((x for x in seen[1].get("strategies") or [] if x.get("strategy") == name), None)
        g = (row or {}).get("signal")
        if not g:
            raise ToolInputError(f"the analysis showed no {name} setup on {sym}"
                                 + (f": {row.get('decision')}" if row and row.get("decision") else ""))
        if not g.get("setup_id"):
            raise ToolInputError(f"this {name} setup on {sym} cannot be taken: "
                                 + str(g.get("not_tradable") or "the bot that analysed it places no orders"))
        return g

    def _ai_trade(self, args: dict) -> tuple[dict, str]:
        sym = self._symbol(args.get("symbol"))
        side = str(args.get("side", "")).lower()
        seen = self._analyses.get(sym)
        if seen is None or self.clock() - seen[0] > ANALYSIS_TTL_S:
            raise ToolInputError(f"call analyze_market for {sym} first (an AI idea needs a fresh analysis)")
        a = seen[1]
        try:
            sl, tp = float(args["stop_loss"]), float(args["take_profit"])
        except (KeyError, TypeError, ValueError):
            raise ToolInputError("stop_loss and take_profit must be numbers") from None
        entry = a["ask"] if side == "buy" else a["bid"]
        atr_h1 = (a.get("atr") or {}).get("H1")
        problem = check_ai_trade(side, entry, sl, tp, atr_h1)
        if problem:
            raise ToolInputError(f"AI idea not allowed: {problem}")
        reasoning = " ".join(str(args.get("reasoning") or "").split())[:300]
        rr = abs(tp - entry) / abs(entry - sl)
        clean = {"symbol": sym, "side": side, "sl": sl, "tp": tp, "reasoning": reasoning}
        summary = (f"AI idea (UNTESTED): {side.upper()} {sym} at market (~{entry:g}), SL {sl:g}, TP {tp:g} "
                   f"({rr:.1f}R, stop {abs(entry - sl) / atr_h1:.1f} ATR). Why: {reasoning}. Sized by the risk "
                   f"settings; closes within {AI_MAX_HOLD_MINUTES // 60} h and before the rollover")
        return clean, summary

    def cancel(self, chat_id: int, action_id: str) -> str:
        action = self._pending.get(chat_id)
        if action is None or action.id != action_id:
            return "Nothing to cancel (already answered or expired)."
        del self._pending[chat_id]
        self._note(chat_id, f"the administrator cancelled it: {action.summary}")
        return f"Cancelled: {action.summary}."

    async def confirm(self, chat_id: int, action_id: str, actor: str) -> str:
        action = self._pending.get(chat_id)
        if action is None or action.id != action_id:
            return "This proposal was already answered, replaced or expired: nothing was done."
        del self._pending[chat_id]
        if self.clock() - action.created > CONFIRM_TTL_S:
            return "This proposal expired (5 minutes): nothing was done. Ask again if you still want it."
        result = await self._carry_out(chat_id, action, actor)
        self._note(chat_id, f"the administrator confirmed it; the bot answered: {result}")
        return result

    async def _carry_out(self, chat_id: int, action: PendingAction, actor: str) -> str:
        """Send a confirmed proposal as its command. The audit source is "telegram-chat", so the trail tells a
        chat-confirmed action from a typed /command."""
        a = action.args
        if action.tool == "set_mode":
            cmd = Command(CommandType.SET_MODE, {"mode": a["mode"], "reason": a["reason"]}, actor=actor,
                          source=CHAT_SOURCE)
        elif action.tool == "request_trade":
            cmd = Command(CommandType.MANUAL_TRADE, {k: a[k] for k in ("symbol", "side", "stop_points")}, actor=actor,
                          source=CHAT_SOURCE)
        elif action.tool == "stop_trading":
            cmd = Command(CommandType.STOP, {"close_positions": a["close_positions"], "reason": "telegram chat"},
                          actor=actor, source=CHAT_SOURCE)
        elif action.tool == "close_all_positions":
            cmd = Command(CommandType.CLOSE_ALL, {}, actor=actor, source=CHAT_SOURCE)
        elif action.tool == "take_setup":
            cmd = Command(CommandType.EXECUTE_SETUP, a, actor=actor, source=CHAT_SOURCE)
        elif action.tool == "propose_ai_trade":
            cmd = Command(CommandType.AI_TRADE, a, actor=actor, source=CHAT_SOURCE)
        elif action.tool == "pause_strategy":
            cmd = Command(CommandType.SET_SWITCH, {"strategy": a["strategy"], "symbol": a["symbol"],
                                                   "enabled": a["enabled"]}, actor=actor, source=CHAT_SOURCE)
        else:  # set_strategy_symbol: a new config version, then the bot reloads
            try:
                version, _ = await asyncio.to_thread(set_symbols, self.repo, a["strategy"], a["symbols"],
                                                     actor=actor, source=CHAT_SOURCE)
            except ConfigChangeRefused as e:
                return f"❌ Not changed: {e}"
            saved = f"✅ {a['strategy']} v{version} saved: {', '.join(a['symbols']) or 'no instruments'}."
            reload = Command(CommandType.RELOAD_CONFIG, {}, actor=actor, source=CHAT_SOURCE)
            return saved + " " + await self._send(reload, chat_id=chat_id,
                                                  offline="The bot is offline: it loads it when it starts.")
        return await self._send(cmd, chat_id=chat_id)

    async def _send(self, cmd: Command, chat_id: int | None = None, offline: str | None = None) -> str:
        """Through the one sender every surface uses (bot/commands.py, FR-55): the same wait per command, the same
        words, and a late answer in the chat when the bot has not answered yet (`on_timeout`, set by the Telegram
        service; without it the reply does not promise one)."""
        result = await asyncio.to_thread(commands.send, self.bus, cmd, stale_s=self.settings.heartbeat_stale_s,
                                         audit=getattr(self.repo, "audit", None), surface="tg")
        if result.outcome is commands.Outcome.OFFLINE and offline:
            return offline
        coming = (result.outcome is commands.Outcome.TIMEOUT and self.on_timeout is not None
                  and chat_id is not None)
        if coming:
            self.on_timeout(cmd, chat_id)
        return commands.text(result, follow_up=coming)


def build_assistant(settings, bus: Bus, repo, on_report=None) -> Assistant | None:
    """The assistant when OPENROUTER_API_KEY is set, else None (conversation mode off)."""
    secret = getattr(settings, "openrouter_api_key", None)
    key = secret.get_secret_value() if secret else ""
    if not key:
        return None
    models = [settings.openrouter_model] + [m.strip() for m in settings.openrouter_fallback_models.split(",")]
    llm = OpenRouterChat(key, models, settings.openrouter_app_url)
    return Assistant(settings, bus, repo, llm, on_report=on_report)
