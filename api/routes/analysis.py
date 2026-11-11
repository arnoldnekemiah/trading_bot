"""Analysis and confirmed setups on the web (FR-32, FR-56): what Telegram's /analyze and its Take button do.

    POST /analyze {symbol}            the bot's analysis of one pair (ANALYZE): trend, levels, sessions, news, every
                                      strategy's verdict, and each setup that triggers now with the id it is taken by
    POST /setups/{setup_id}/take      trade exactly that setup (EXECUTE_SETUP {setup_id}), once, while it stands

Administrator only, and the administrator's own bot (account 1) only: the analysis crosses the MT5 bridge inside
that bot's one trading loop, and a setup is taken on the bot that analysed it. Taking a setup adds risk, so the
confirm rule applies as to every other such command (bot.commands.needs_confirm): 428 with the question unless
the request says `confirmed`."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from pydantic import BaseModel, Field

from api.access import Scope, scoped
from api.auth import Principal, require_admin
from api.deps import bot_state, send_command
from bot import commands
from bot.bus import OWNER_ACCOUNT, CommandType

router = APIRouter(dependencies=[Depends(require_admin)])


class AnalyzeIn(BaseModel):
    symbol: str = Field(min_length=3, max_length=20)


class TakeIn(BaseModel):
    confirmed: bool = False  # the sender's own Confirm step was answered
    # what the page shows of the setup, for the question's wording only: the bot trades by the id, never by these
    symbol: str | None = Field(None, max_length=20)
    strategy: str | None = Field(None, max_length=40)
    side: str | None = Field(None, max_length=4)


def _own_bot(sc: Scope) -> None:
    if sc.account_id not in (None, OWNER_ACCOUNT):
        raise HTTPException(status.HTTP_409_CONFLICT, "analysis and confirmed setups run on the administrator's own "
                                                      "bot (account 1) only")


@router.post("/analyze")
def analyze(body: AnalyzeIn, request: Request, sc: Scope = Depends(scoped),
            p: Principal = Depends(require_admin)) -> dict:
    """The bot's answer: `ok`, `message`, and in `data` the analysis (or, refused, why in `message`)."""
    _own_bot(sc)
    symbol = body.symbol.upper().replace("/", "").strip()
    return send_command(request, p.name, CommandType.ANALYZE, {"symbol": symbol}, scope=sc)


@router.post("/setups/{setup_id}/take")
def take_setup(request: Request, setup_id: str = Path(pattern=r"^[0-9a-f]{6,32}$"), body: TakeIn | None = None,
               sc: Scope = Depends(scoped), p: Principal = Depends(require_admin)) -> dict:
    """`data.code` says what became of it: sent, blocked, failed, mode, gone, config_changed, stale_candle,
    no_signal, taken."""
    _own_bot(sc)
    body = body or TakeIn()
    args = {"setup_id": setup_id}
    shown = {**args, **{k: v for k, v in (("symbol", body.symbol), ("strategy", body.strategy), ("side", body.side))
                        if v}}
    if not body.confirmed:
        state = bot_state(sc.bus, request.app.state.settings.heartbeat_stale_s)
        if state is not None and commands.needs_confirm(CommandType.EXECUTE_SETUP, args, state.get("mode")):
            raise HTTPException(status.HTTP_428_PRECONDITION_REQUIRED,
                                commands.confirm_question(CommandType.EXECUTE_SETUP, shown, state))
    return send_command(request, p.name, CommandType.EXECUTE_SETUP, args, scope=sc)
