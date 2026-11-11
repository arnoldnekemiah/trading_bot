"""What every dashboard page shares (FR-51, FR-54): API access, one way to report an action, one Confirm step,
account badges and page jumps.

Two feedback patterns, each for its own case:
- command() / report(): a bot command (mode, stop, approvals, switches) sent with a spinner; its answer, or the
  error, is a toast plus a "Last action" line that survives the Live page's 2 s refresh;
- done() / act() / note(): a saved setting (users, accounts, risk, instruments): the page re-reads and shows what
  was saved at the top, with what the bot did with it (reload_note()).
One Confirm step (ask_confirm() / confirmed()) for what adds risk or closes trades; the rule and its wording are
bot/commands.py, shared with Telegram.
Pages never send anything on a rerun: every action is a button (never an on_change inside the Live fragment)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import streamlit as st

from bot import commands
from dashboard import ui
from dashboard.client import Api, ApiError, ApiPending

MODES = ["off", "watch", "approve", "auto"]
MODE_LABEL = {"off": "Off", "watch": "Watch", "approve": "Approve", "auto": "Auto"}
MODE_HELP = {"off": "Nothing trades. Analysis and the calendar still work.",
             "watch": "Every closed candle is checked and paper-traded; no orders are sent.",
             "approve": "Every signal asks you Yes/No here and in Telegram before an order is sent.",
             "auto": "Signals are sent within the risk limits."}
ACCOUNT_TONE = {"active": "green", "pending": "orange", "suspended": "red"}
USER_TONE = {"active": "green", "invited": "orange", "suspended": "red"}
# session keys that survive a logout: only the demo app's own (dashboard/demo_app.py)
DEMO_KEYS = ("demo", "demo_role", "me", "role", "api")


def api() -> Api:
    return Api.from_session()


def owner_api() -> Api:
    """The administrator's default scope (account 1, every account's audit and errors), whatever the sidebar
    picked: strategies, risk and users are global."""
    return api().scoped(None)


def call(fn: Callable, *args: Any, **kwargs: Any) -> Any:
    """Run an API call; show the error instead of crashing the page (None on error)."""
    try:
        return fn(*args, **kwargs)
    except ApiError as e:
        st.error(str(e), icon=":material/error:")
        return None


def me(a: Api | None = None) -> dict:
    """Who is logged in (role, accounts, risk ceiling). dashboard/app.py reads it once per page run and keeps it
    in the session; pages take it from there instead of asking the API again (FR-55). Outside the app (a page
    run by itself) it is read from the API, and not kept."""
    return st.session_state.get("me") or call((a or api()).get, "/me") or {}


@st.cache_data(ttl=5, show_spinner=False)
def _me_read(_api: Api, key: tuple) -> dict:
    return _api.get("/me")


def read_me(a: Api) -> dict:
    """GET /me, kept for 5 seconds per login (FR-57). The app asks on EVERY page run (every click, every form
    field) and the answer lists every account with its bot's status: now a burst of clicks asks once. An error is
    raised, never kept; done() and logging out drop the kept answer, so a change the page itself made shows at
    once."""
    return _me_read(a, (a.base, a.token))


def clear_me() -> None:
    _me_read.clear()


def cache_key(a: Api) -> tuple:
    """Page caches are keyed by the API, the session and the account they read."""
    return (a.base, a.token, getattr(a, "account", None))


def is_admin() -> bool:
    return st.session_state.get("role") == "admin"  # fail closed: no role, no administrator controls


def is_live(a: dict) -> bool:
    """A real-money account (MT5 says so; None while its bot never connected)."""
    return a.get("trade_mode") not in (None, "demo")


def clear_session(demo: bool = False) -> None:
    """Log out: forget everything this browser tab held (codes, invite links, picks), so the next person to log in
    here sees nothing of the previous one's (FR-51). The demo app keeps its canned identity."""
    keep = {k: st.session_state[k] for k in DEMO_KEYS if demo and k in st.session_state}
    for k in list(st.session_state.keys()):
        del st.session_state[k]
    st.session_state.update(keep)
    clear_me()


def symbol_filter(where: Any, a: Api, key: str, label: str = "Symbol") -> str | None:
    """The "Symbol" filter of a page (Analytics, Journal, Signals): "all" or one pair. Returns the pair, None for
    all. The choices come from dashboard.reads.symbols: the strategies' pairs for an administrator and, for
    everyone, the pairs the account's own bot trades, watches and is offered (FR-57)."""
    from dashboard import reads  # (reads imports this module)

    pick = where.selectbox(label, ["all", *reads.symbols(a)], key=key)
    return None if pick == "all" else pick


# --------------------------------------------------------------------------- feedback


def report(result: dict | None) -> None:
    """Show a bot command's answer and keep it on screen across the Live page's auto-refresh."""
    if result is None:
        return
    ok, msg = bool(result.get("ok")), result.get("message", "")
    st.session_state["last_result"] = (ok, msg, datetime.now(UTC).timestamp())
    st.toast(msg, icon=":material/check_circle:" if ok else ":material/error:")


def last_result() -> None:
    last = st.session_state.get("last_result")
    if last and datetime.now(UTC).timestamp() - last[2] < 60:
        (st.success if last[0] else st.error)(f"Last action: {last[1]}",
                                               icon=":material/check_circle:" if last[0] else ":material/error:")


def command(fn: Callable, path: str, body: dict | None = None, *, wait: str = "Sending to the bot…",
            what: str | None = None) -> dict:
    """Send one bot command with a spinner (Stop and Close all may take up to 30 s). Its answer, or the error when
    the API refused or could not reach the bot, becomes the "Last action" line, so a failure does not vanish with
    the Live page's next 2 s refresh (FR-54). The words for "bot offline" and "no answer yet" are the API's own,
    which are bot/commands.py's (the same as Telegram's, FR-55). A command the bot has not answered yet may still
    be carried out: it is noted in `pending_cmds` (its id, `what` it was, when, for which account), where the
    late answer is looked up."""
    try:
        with st.spinner(wait):
            res = fn(path, body) if body is not None else fn(path)
    except ApiPending as e:
        note_pending(e, what, path, account=_account_of(fn))
        res = {"ok": False, "message": e.detail, "pending": True, "command_id": e.command_id}
    except ApiError as e:
        if e.status == 428:  # the API asks for the Confirm this page did not show (the bot's mode moved on)
            res = {"ok": False, "message": f"Not sent, it needs your Confirm: {e.detail} Use the button again."}
        else:
            res = {"ok": False, "message": outcome_words(e)}
    report(res)
    return res


def outcome_words(e: ApiError) -> str:
    """What to show for a bot command that failed: for "not sent" (503) and "no answer yet" (504) the API's own
    words, which are bot/commands.py's on every surface; for anything else the error as it is."""
    return e.detail if e.status in (503, 504) else str(e)


_VIEWED = object()  # "the account the sidebar shows"


def _account_of(fn: Callable) -> Any:
    """The account the Api a bound call belongs to addresses (None: the administrator's own bot)."""
    owner = getattr(fn, "__self__", None)
    return getattr(owner, "account", None) if owner is not None else _VIEWED


def note_pending(e: ApiPending, what: str | None = None, path: str = "", account: Any = _VIEWED) -> None:
    """Remember a command the bot has not answered yet (FR-55): its id, what it was, when, and for which account,
    in `pending_cmds`. It may still be carried out; its answer is asked for later (GET /commands/{id}, on the
    account it was sent to: `account`, by default the one the sidebar shows; pending_panel() does the asking)."""
    st.session_state.setdefault("pending_cmds", []).append({
        "id": e.command_id, "what": what or e.command.replace("_", " ") or path, "path": path,
        "account": st.session_state.get("account_id") if account is _VIEWED else account,
        "at": datetime.now(UTC).timestamp()})


PENDING_GIVE_UP_S = 60  # a command still unanswered this long after it was sent: say so and stop asking


def pending_answers(a: Api, pending: list[dict], now: float) -> tuple[list[dict], list[tuple[bool, str]]]:
    """Ask for the answer of every command the bot had not answered (GET /commands/{id} on the account it went
    to): (the ones still waiting, [(ok, what to say)] for the ones that are settled: answered late, or given up
    on after PENDING_GIVE_UP_S)."""
    waiting, settled = [], []
    for c in pending:
        try:
            res = a.scoped(c.get("account")).get(f"/commands/{c['id']}")
        except ApiError:
            res = None
        if res and res.get("status") == "done":
            settled.append((bool(res.get("ok")), f"Late answer to {c['what']}: {res.get('message', '')}"))
        elif now - float(c.get("at") or 0) > PENDING_GIVE_UP_S:
            settled.append((False, f"Still no answer to {c['what']}: check the Live page before repeating it."))
        else:
            waiting.append(c)
    return waiting, settled


@st.fragment(run_every="3s")
def _pending_fragment() -> None:
    pending = st.session_state.get("pending_cmds") or []
    if not pending:
        return
    waiting, settled = pending_answers(api(), pending, datetime.now(UTC).timestamp())
    st.session_state["pending_cmds"] = waiting
    if settled:
        report({"ok": all(ok for ok, _ in settled), "message": "; ".join(msg for _, msg in settled)})
        from dashboard import reads  # (reads imports this module)

        reads.clear_status()
        st.rerun()  # the whole page: what the late answer changed (the mode, a switch) is redrawn
    st.info("Waiting for the bot's answer to: " + ", ".join(str(c["what"]) for c in waiting) + ". It may still be "
            "carried out: do not repeat it yet.", icon=":material/hourglass_top:")


def pending_panel() -> None:
    """Late answers (FR-56). While a command the bot has not answered is noted in `pending_cmds`, look for its
    answer every 3 s: when it comes it becomes the "Last action" line ("Late answer to ...") and the page is
    redrawn; after a minute without one, "Still no answer ...". Nothing is drawn, and nothing is asked, while
    nothing is pending. Read-only: it never sends a command."""
    if st.session_state.get("pending_cmds"):
        _pending_fragment()


def save_config(a: Api, name: str, data: dict, comment: str | None = None, base_version: int | None = None,
                *, validate: bool = True) -> dict | None:
    """The one way the dashboard saves a config (risk or a strategy) as a new version (FR-55; Risk & limits and
    the Config editor each had their own): validate, save, forget the cached configs. `base_version`: the version
    the page was drawn from; the API refuses the save (409) when someone saved a newer one meanwhile, instead of
    silently undoing it. Returns the API's answer ({name, version, reload}), or None with the reason on the page."""
    body = {k: v for k, v in data.items() if k != "version"}
    if validate:
        checked = call(a.post, f"/configs/{name}/validate", {"data": body})
        if checked is None:
            return None
        if not checked.get("ok"):
            st.error("The config was refused:", icon=":material/error:")
            st.dataframe(checked.get("errors") or [], hide_index=True)
            return None
    res = call(a.post, f"/configs/{name}", {"data": body, "comment": comment or None, "base_version": base_version})
    if res is not None:
        from dashboard import reads  # (reads imports this module)

        reads.clear()
        reload = res.get("reload") or {}
        if reload.get("status") == "timeout" and reload.get("command_id"):  # saved; the reload is not answered yet
            note_pending(ApiPending(str(reload.get("message") or ""), reload["command_id"], "reload_config"),
                         f"Reload after saving {name}", f"/configs/{name}", account=None)  # the administrator's bot
    return res


def done(msg: str, tone: str = "success") -> None:
    """A setting was saved: close any open dialog, re-read (the sidebar too) and show `msg` at the top. `tone`:
    success, info or warning (saved, but the bot is offline or fell back to Off)."""
    st.session_state["page_note"] = (msg, tone)
    for k in ("manage_account", "me"):
        st.session_state.pop(k, None)
    clear_me()
    st.rerun()


def act(fn: Callable, path: str, body: dict | None, msg: str) -> bool:
    """Send one action; on success, done(msg)."""
    out = call(fn, path, body) if body is not None else call(fn, path)
    if out is not None:
        done(msg)
    return out is not None


NOTE_BOX = {"success": (st.success, ":material/check_circle:"), "info": (st.info, ":material/info:"),
            "warning": (st.warning, ":material/warning:")}


def note() -> None:
    if saved := st.session_state.pop("page_note", None):
        msg, tone = saved if isinstance(saved, tuple) else (saved, "success")
        box, icon = NOTE_BOX.get(tone, NOTE_BOX["success"])
        box(msg, icon=icon)


def reload_note(reload: dict | None) -> tuple[str, str]:
    """(what the bot did with a config just saved, the tone to show it in), from the API's `reload` answer
    (api/routes/configs.py reload_bots). A saved config is saved whatever the bot answered; this says whether the
    bot runs it yet, and whether loading it switched the bot Off (FR-54)."""
    r = reload or {}
    status, msg = r.get("status") or ("ok" if r.get("ok") else "offline"), str(r.get("message") or "")
    if status == "offline":
        return "Bot offline: it loads the new version when it starts.", "info"
    if status == "timeout":
        return "The bot did not confirm the reload in time: check the Live page.", "warning"
    if "fell back to Off" in msg:
        return f"The bot reloaded it and fell back to Off: {msg.split('fell back to Off:', 1)[-1].strip()}.", "warning"
    if status == "refused" or not r.get("ok", True):
        return f"The bot did not reload it: {msg}.", "warning"
    return "The bot reloaded it.", "success"


def saved_note(saved: str, reload: dict | None) -> tuple[str, str]:
    """"<saved>. <what the bot did>", with the tone of the second part."""
    text, tone = reload_note(reload)
    return f"{saved.rstrip('.')}. {text}", tone


# --------------------------------------------------------------------------- one Confirm step (FR-54)

CONFIRM_VALID_S = 60  # a question left unanswered this long is dropped: the market and the mode move on


def ask_confirm(cid: str, bot_mode: str | None = None, **payload: Any) -> None:
    """Park one action that waits for its Confirm (one at a time per browser tab). It is tied to the account being
    looked at and, when given, to the bot's mode now (`bot_mode`): if either changes before the answer, nothing is
    sent. `payload`: what the action needs once confirmed."""
    st.session_state["confirm"] = {"id": cid, "payload": payload, "account": st.session_state.get("account_id"),
                                   "mode": bot_mode, "asked_at": datetime.now(UTC).timestamp()}
    st.rerun()


def confirming(cid: str) -> bool:
    c = st.session_state.get("confirm")
    return bool(c) and c["id"] == cid


def confirmed(cid: str, question: str, yes: str, *, bot_mode: str | None = None, yes_key: str | None = None,
              no_key: str | None = None) -> dict | None:
    """Draw the question of the parked action `cid` with its Confirm and Cancel buttons. Returns the action's
    payload once, on Confirm; None otherwise. A question whose account or mode changed meanwhile, or older than
    CONFIRM_VALID_S, is dropped with a line saying so."""
    c = st.session_state.get("confirm")
    if not c or c["id"] != cid:
        return None
    old = datetime.now(UTC).timestamp() - c["asked_at"] > CONFIRM_VALID_S
    moved = c["account"] != st.session_state.get("account_id") or (bot_mode is not None and c["mode"] != bot_mode)
    if old or moved:
        st.session_state.pop("confirm", None)
        st.info(f"{commands.CANCELLED} " + ("The question was left unanswered for more than a minute." if old
                                            else "The account or the mode changed meanwhile."),
                icon=":material/info:")
        return None
    st.warning(question, icon=":material/warning:")
    c1, c2 = st.columns(2)
    if c1.button(yes, key=yes_key or f"confirm_yes_{cid}", type="primary", icon=":material/check:",
                 width="stretch"):
        st.session_state.pop("confirm", None)
        return c["payload"]
    if c2.button(commands.CANCEL, key=no_key or f"confirm_no_{cid}", icon=":material/close:", width="stretch"):
        st.session_state.pop("confirm", None)
        st.rerun()
    return None


# --------------------------------------------------------------------------- accounts and navigation


def account_badges(a: dict, status_text: dict[str, str] | None = None) -> list[tuple]:
    """Status, bot, mode and demo/live of an account, the same on every page."""
    items = [((status_text or {}).get(a.get("status"), a.get("status") or "?"),
              ACCOUNT_TONE.get(a.get("status"), "gray")),
             ("bot online" if a.get("online") else "bot offline", "green" if a.get("online") else "gray",
              ":material/smart_toy:"),
             (f"mode {MODE_LABEL.get(a.get('mode'), a.get('mode') or '?')}", ui.mode_tone(a.get("mode")),
              ui.MODE_ICON.get(a.get("mode")))]
    if a.get("trade_mode"):
        items.append(("LIVE · real money" if is_live(a) else "demo", "orange" if is_live(a) else "blue",
                      ":material/warning:" if is_live(a) else ":material/science:"))
    return items


def risk_pct_input(x: dict, ceiling: float | None, *, prefix: str, default_label: str, input_label: str,
                   default_help: str | None = None, input_help: str | None = None) -> float | None:
    """An account's risk per trade, the same control for the administrator (Accounts) and a client (My account):
    "Default (n%)" or its own value, never above the administrator's ceiling. Returns what to save: the value, or
    None for the default. Widget keys: `{prefix}def_{id}` and `{prefix}pct_{id}`."""
    aid = x["id"]
    default = x.get("default_risk_pct", ceiling)
    use_default = st.checkbox(f"{default_label} ({default:g}%)" if default else default_label,
                              value=x.get("risk_pct") is None, key=f"{prefix}def_{aid}", help=default_help)
    pct = st.number_input(input_label, min_value=0.01, max_value=float(ceiling or 100),
                          value=float(x.get("risk_pct") or ceiling or 0.5), step=0.05, key=f"{prefix}pct_{aid}",
                          disabled=use_default, help=input_help)
    return None if use_default else pct


def rename_form(a: Api, x: dict, path: str, *, prefix: str, saved: str) -> None:
    """Rename an account (its own name, shown everywhere). Widget keys: `{prefix}label_{id}`, `{prefix}rename_{id}`."""
    aid = x["id"]
    label = st.text_input("Name", x.get("label") or "", key=f"{prefix}label_{aid}")
    if st.button("Rename", key=f"{prefix}rename_{aid}", icon=":material/badge:",
                 disabled=not label.strip() or label.strip() == (x.get("label") or "")):
        act(a.patch, path, {"label": label.strip()}, saved)


def password_form(a: Api, x: dict, *, form_key: str, help: str, saved: str) -> None:
    """Replace an account's MT5 password. A form that clears itself: the password is sealed on the server at once
    and must not stay in the browser tab."""
    with st.form(form_key, border=False, clear_on_submit=True):
        pw = st.text_input("New MT5 password", type="password", help=help)
        if st.form_submit_button("Replace MT5 password", icon=":material/key:") and pw:
            act(a.post, f"/accounts/{x['id']}/password", {"password": pw}, saved)


def owner_of(a: dict) -> str:
    """Who an account belongs to, as people read it."""
    return a.get("user_email") or ("the administrator" if a.get("user_id") is None else "a client")


def go_to(page: str, **state: Any) -> None:
    """Open another page (dashboard/app.py switches before the sidebar is drawn). `state`: what it should open
    with: account (Live), cfg (Config editor), manage (Accounts dialog), user (Users panel)."""
    st.session_state["goto"] = {"page": page, **state}
    st.session_state.pop("manage_account", None)
    st.rerun()
