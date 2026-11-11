"""Thin API client for the dashboard. The dashboard never talks to Postgres/Redis/MT5 directly (NFR-5).

Every request carries the session's account (`?account=<id>`): a client's chosen account, or the one an admin picked
in the sidebar. Without one the API uses the default (an admin: the owner's account 1, with every account's audit
log and errors)."""

from __future__ import annotations

import os
import threading
from typing import Any

import httpx
import streamlit as st

GENERIC_401 = ("invalid or expired token", "login required")
# Without API_URL (a `streamlit run` on the Mac, outside Docker): the API's port as the host sees it. Compose
# publishes uvicorn's 8000 as 127.0.0.1:9000 and gives the dashboard container API_URL=http://api:8000 itself.
DEFAULT_API_URL = "http://localhost:9000"

_client: httpx.Client | None = None
_client_lock = threading.Lock()


def _http() -> httpx.Client:
    """The one HTTP client of this dashboard process (FR-57). Its pool keeps the connection to the API open
    between requests; every call used to open, use and close its own connection (`httpx.request`), and the Live
    page alone makes a request every 2 seconds per open tab. Safe to share between the sessions' threads."""
    global _client
    with _client_lock:
        if _client is None or _client.is_closed:
            _client = httpx.Client(timeout=40, limits=httpx.Limits(max_connections=20, max_keepalive_connections=10))
        return _client


class ApiError(Exception):
    """An API call that did not succeed. `status`: the HTTP status when the API answered; `detail`: its own
    words without the status number (the shared outcome texts of bot/commands.py for a bot command)."""

    def __init__(self, message: str, status: int | None = None, detail: str | None = None):
        super().__init__(message)
        self.status, self.detail = status, detail if detail is not None else message


class ApiUnreachable(ApiError):
    """The API did not answer at all (down, restarting, network): nothing was refused, the session is still good."""


class ApiAuthError(ApiError):
    """The API refused the session (expired, suspended): the tab has been logged out."""


class ApiPending(ApiError):
    """A bot command was sent but not answered in time (504 with its id, FR-55): it may still be carried out.
    `command_id` asks for the answer later (GET /commands/{id}); `command`: its type, e.g. "set_mode"."""

    def __init__(self, detail: str, command_id: str, command: str = ""):
        super().__init__(f"504: {detail}", 504, detail)
        self.command_id, self.command = command_id, command


def _detail(r: httpx.Response) -> str:
    try:
        detail = r.json().get("detail", r.text)
    except ValueError:
        detail = r.text
    if isinstance(detail, list):  # FastAPI validation errors
        detail = "; ".join(str(d.get("msg", d)) for d in detail)
    return str(detail)


def _command_id(r: httpx.Response) -> tuple[str, str] | None:
    """(command id, command type) of a 504 that names the command the bot has not answered yet."""
    try:
        body = r.json()
    except ValueError:
        return None
    if isinstance(body, dict) and body.get("command_id"):
        return str(body["command_id"]), str(body.get("command") or "")
    return None


class Api:
    def __init__(self, base: str, token: str | None = None, account: int | None = None):
        self.base = base.rstrip("/")
        self.token = token
        self.account = account

    @classmethod
    def from_session(cls) -> Api:
        return cls(os.environ.get("API_URL", DEFAULT_API_URL), st.session_state.get("token"),
                   st.session_state.get("account_id"))

    def scoped(self, account: int | None) -> Api:
        """The same session addressed to another account (None: the administrator's default, account 1)."""
        return Api(self.base, self.token, account)

    def _headers(self) -> dict:
        return {"X-Source": "dashboard", **({"Authorization": f"Bearer {self.token}"} if self.token else {})}

    def _params(self, params: dict | None) -> dict:
        out = {k: v for k, v in (params or {}).items() if v is not None}
        if self.account is not None:
            out.setdefault("account", self.account)
        return out

    def _req(self, method: str, path: str, params: dict | None = None, **kw: Any) -> Any:
        try:
            r = _http().request(method, self.base + path, headers=self._headers(), params=self._params(params),
                                **kw)
        except httpx.HTTPError as e:
            raise ApiUnreachable(f"API unreachable at {self.base}: {e}") from e
        if r.status_code == 401:
            detail = _detail(r)
            if not self.token:  # a login step itself
                raise ApiError(detail)
            msg = "session expired - log in again" if detail in GENERIC_401 else detail
            from dashboard.common import clear_session  # the whole tab forgets the session, not only the token

            clear_session(demo=bool(st.session_state.get("demo")))
            st.session_state["login_error"] = msg  # shown on the login page (e.g. "your access is suspended")
            raise ApiAuthError(msg)
        if r.status_code >= 400:
            detail = _detail(r)
            if r.status_code == 504 and (pending := _command_id(r)):
                raise ApiPending(detail, *pending)
            raise ApiError(f"{r.status_code}: {detail}", r.status_code, detail)
        return r.json()

    def get_bytes(self, path: str, **params: Any) -> bytes:
        try:
            r = _http().get(self.base + path, headers=self._headers(), timeout=120, params=self._params(params))
        except httpx.HTTPError as e:
            raise ApiUnreachable(f"API unreachable at {self.base}: {e}") from e
        if r.status_code >= 400:
            raise ApiError(f"{r.status_code}: {r.text[:200]}")
        return r.content

    def get(self, path: str, **params: Any) -> Any:
        return self._req("GET", path, params=params)

    def post(self, path: str, json: dict | None = None) -> Any:
        return self._req("POST", path, json=json or {})

    def put(self, path: str, json: dict | None = None) -> Any:
        return self._req("PUT", path, json=json or {})

    def patch(self, path: str, json: dict | None = None) -> Any:
        return self._req("PATCH", path, json=json or {})

    def delete(self, path: str) -> Any:
        return self._req("DELETE", path)

    # login steps (FR-28): password, then the authenticator code (or the first-time 2FA set-up)

    def login(self, username: str, password: str) -> dict:
        """{mfa_token, mfa_required, enroll_required}: the password step opens nothing by itself."""
        return self._req("POST", "/auth/login", json={"username": username, "password": password})

    def mfa(self, mfa_token: str, code: str) -> dict:
        return self._req("POST", "/auth/mfa", json={"mfa_token": mfa_token, "code": code})

    def enroll_start(self, mfa_token: str) -> dict:
        return self._req("POST", "/auth/mfa/enroll/start", json={"mfa_token": mfa_token})

    def enroll_confirm(self, mfa_token: str, code: str) -> dict:
        return self._req("POST", "/auth/mfa/enroll/confirm", json={"mfa_token": mfa_token, "code": code})

    def accept_invite(self, code: str, password: str) -> dict:
        return self._req("POST", "/auth/accept-invite", json={"code": code, "password": password})

    def invite_info(self, code: str) -> dict:
        """Who an invite link is for (email, name, expiry), shown on the invite page before the password."""
        return self._req("GET", f"/auth/invite/{code}")
