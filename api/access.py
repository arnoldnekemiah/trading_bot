"""Which account a request addresses, and whether its principal may (FR-25, FR-28).

Admins may address any account (default: the owner's account 1); clients only their own accounts. Any other id
answers 404, the same as a missing one, so account ids do not leak. Reads and commands then go through that account's
Repo/Bus views, which cannot reach another account's rows or keys."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, HTTPException, Query, Request, status
from starlette.requests import HTTPConnection

from api.auth import Principal, current_user
from bot.bus import OWNER_ACCOUNT, Bus
from db.repo import Repo


@dataclass(frozen=True)
class Scope:
    principal: Principal
    account_id: int
    repo: Repo
    bus: Bus


def own_account(repo: Repo, p: Principal, account_id: int):
    """The account row if `p` may address it, else 404."""
    acct = repo.get_account(account_id)
    if acct is None or (not p.is_admin and acct.user_id != p.user_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "account not found")
    return acct


def default_account(repo: Repo, p: Principal) -> int:
    if p.is_admin:
        return OWNER_ACCOUNT
    mine = repo.accounts(user_id=p.user_id)
    if not mine:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no MT5 account connected yet")
    return mine[0].id


def scope_for(request: HTTPConnection, p: Principal, account_id: int | None) -> Scope:
    repo: Repo = request.app.state.repo
    acct = default_account(repo, p) if account_id is None else account_id
    if not (p.is_admin and acct == OWNER_ACCOUNT):  # account 1 exists implicitly (the single-owner bot)
        own_account(repo, p, acct)
    return Scope(p, acct, repo.for_account(acct), request.app.state.bus.for_account(acct))


def scoped(request: Request, account: int | None = Query(None, description="account id (default: your first)"),
           p: Principal = Depends(current_user)) -> Scope:
    return scope_for(request, p, account)
