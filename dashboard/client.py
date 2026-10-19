"""Thin API client for the dashboard. The dashboard never talks to Postgres/Redis/MT5 directly (NFR-5)."""

from __future__ import annotations

import os
from typing import Any

import httpx
import streamlit as st


class ApiError(Exception):
    pass


class Api:
    def __init__(self, base: str, token: str | None = None):
        self.base = base.rstrip("/")
        self.token = token

    @classmethod
    def from_session(cls) -> Api:
        return cls(os.environ.get("API_URL", "http://localhost:8000"), st.session_state.get("token"))

    def _req(self, method: str, path: str, **kw: Any) -> Any:
        headers = {"X-Source": "dashboard"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            r = httpx.request(method, self.base + path, headers=headers, timeout=40, **kw)
        except httpx.HTTPError as e:
            raise ApiError(f"API unreachable at {self.base}: {e}") from e
        if r.status_code == 401:
            if not self.token:  # the login call itself
                raise ApiError("wrong username or password (the API checks OWNER_PASSWORD / OWNER_PASSWORD_HASH "
                               "in .env as they were when it started)")
            st.session_state.pop("token", None)
            raise ApiError("session expired - log in again")
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise ApiError(f"{r.status_code}: {detail}")
        return r.json()

    def get_bytes(self, path: str, **params: Any) -> bytes:
        headers = {"X-Source": "dashboard", **({"Authorization": f"Bearer {self.token}"} if self.token else {})}
        try:
            r = httpx.get(self.base + path, headers=headers, timeout=120,
                          params={k: v for k, v in params.items() if v is not None})
        except httpx.HTTPError as e:
            raise ApiError(f"API unreachable at {self.base}: {e}") from e
        if r.status_code >= 400:
            raise ApiError(f"{r.status_code}: {r.text[:200]}")
        return r.content

    def get(self, path: str, **params: Any) -> Any:
        return self._req("GET", path, params={k: v for k, v in params.items() if v is not None})

    def post(self, path: str, json: dict | None = None) -> Any:
        return self._req("POST", path, json=json or {})

    def login(self, username: str, password: str) -> str:
        return self._req("POST", "/auth/login", json={"username": username, "password": password})["access_token"]
