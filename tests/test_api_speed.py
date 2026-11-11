"""FR-57: the API does less work for the same answers. Each test counts the work (database statements, Redis reads,
columns selected, points returned), not only that the answer is right."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest
import sqlalchemy as sa

from api.routes import accounts as accounts_routes
from api.routes.read import CURVE_POINTS, result_curve
from bot.bus import Bus
from bot.domain import Mode
from tests import test_api
from tests.test_api import headers

pytestmark = pytest.mark.usefixtures("ai_trading")
stack = test_api.stack  # API + bus + engine (fixture)

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
CHART = {"timeframe": "M5", "t": list(range(300)), "o": [1.1] * 300, "h": [1.1] * 300, "l": [1.1] * 300,
         "c": [1.1] * 300}  # the bars around one trade: a JSON document per row


def _trade(repo, n: int, profit: float, kind: str = "live", chart: dict | None = None) -> int:
    opened = NOW - timedelta(hours=100 - n)
    tid = repo.open_trade(kind=kind, signal_id=None, strategy="quiet_range", config_version=1, symbol="EURUSD",
                          side="buy", magic=260101, position_ticket=None, volume=0.1, open_time=opened,
                          open_price=1.1, requested_price=1.1, sl=1.09, tp=1.12, initial_sl=1.09)
    repo.close_trade(tid, close_time=opened + timedelta(minutes=30), close_price=1.11, close_reason="tp",
                     profit=profit, commission=-0.5, swap=0.0, r_multiple=profit / 10, chart=chart or CHART)
    return tid


class Statements:
    """The SQL statements an engine runs while it is watched."""

    def __init__(self, engine):
        self.engine, self.sql = engine, []

    def __enter__(self):
        sa.event.listen(self.engine, "before_cursor_execute", self._seen)
        return self

    def __exit__(self, *exc):
        sa.event.remove(self.engine, "before_cursor_execute", self._seen)

    def _seen(self, conn, cursor, statement, parameters, context, executemany):
        self.sql.append(statement)

    def selecting(self, table: str) -> list[str]:
        return [s for s in self.sql if s.lstrip().upper().startswith("SELECT") and f"FROM {table}" in s]


# ------------------------------------------------------------------ trade lists never load the charts


def test_trade_lists_and_statistics_leave_the_chart_column_in_the_database(stack):
    client, _, repo, _, _ = stack
    own = repo.for_account(1)
    for n in range(5):
        _trade(own, n, 10.0)
    h = headers(client)
    with Statements(repo.engine) as seen:
        rows = client.get("/trades", params={"kind": "live", "limit": 100}, headers=h).json()
        stats = client.get("/stats", params={"kind": "live"}, headers=h).json()
    assert len(rows) == 5 and "chart" not in rows[0] and stats["trades"] == 5  # the answers are as before
    trade_selects = seen.selecting("trades")
    assert len(trade_selects) == 2
    assert all("trades.chart" not in s for s in trade_selects), trade_selects  # the JSON never leaves the database
    with Statements(repo.engine) as seen:
        one = client.get(f"/trades/{rows[0]['id']}", headers=h).json()
    assert one["chart"] == CHART and any("trades.chart" in s for s in seen.selecting("trades"))  # the journal's


def test_a_row_listed_without_its_chart_says_so_instead_of_loading_it_one_by_one(stack):
    _, _, repo, _, _ = stack
    own = repo.for_account(1)
    _trade(own, 1, 10.0)
    (with_it,) = own.trades(kind="live")
    assert with_it.chart == CHART  # the default: every existing caller keeps getting it
    (without,) = own.trades(kind="live", with_chart=False)
    with pytest.raises(sa.exc.SQLAlchemyError):  # not loaded, and never fetched behind the caller's back
        _ = without.chart
    frame = own.trades_frame(kind="live", status="closed")
    assert "chart" not in frame.columns and len(frame) == 1
    window = own.trades_frame(kind="live", closed_start=NOW - timedelta(days=30), closed_end=NOW + timedelta(days=1))
    assert len(window) == 1  # the close-time window still works


# ------------------------------------------------------------------ the result curve comes with the statistics


def test_stats_with_curve_gives_the_cumulative_net_result_by_close_time(stack):
    client, _, repo, _, _ = stack
    own = repo.for_account(1)
    for n, profit in enumerate([10.0, -4.0, 6.5]):
        _trade(own, n, profit)
    h = headers(client)
    plain = client.get("/stats", params={"kind": "live"}, headers=h).json()
    assert "curve" not in plain  # only when asked for
    out = client.get("/stats", params={"kind": "live", "curve": 1}, headers=h).json()
    assert out["curve"]["y"] == [9.5, 5.0, 11.0]  # profit + commission + swap, summed in close order
    assert out["curve"]["t"] == sorted(out["curve"]["t"]) and len(out["curve"]["t"]) == 3
    assert {k: v for k, v in out.items() if k != "curve"} == plain  # the statistics themselves are unchanged
    rows = client.get("/trades", params={"kind": "live", "status": "closed", "limit": 20000}, headers=h).json()
    old = pd.DataFrame(rows).sort_values("close_time")  # what the Analytics page used to compute itself
    assert out["curve"]["y"] == old[["profit", "commission", "swap"]].fillna(0).sum(axis=1).cumsum().round(2).tolist()


def test_paper_curves_are_in_r_and_an_empty_period_has_an_empty_curve(stack):
    client, _, repo, _, _ = stack
    own = repo.for_account(1)
    h = headers(client)
    assert client.get("/stats", params={"kind": "paper", "curve": 1}, headers=h).json()["curve"] == {"t": [], "y": []}
    for n, profit in enumerate([10.0, -10.0, 20.0]):
        _trade(own, n, profit, kind="paper")
    assert client.get("/stats", params={"kind": "paper", "curve": 1}, headers=h).json()["curve"]["y"] == [1.0, 0.0, 2.0]


def test_a_long_curve_is_thinned_to_a_fixed_number_of_points_and_ends_on_the_true_total():
    n = 25_000
    df = pd.DataFrame({"close_time": [NOW + timedelta(minutes=i) for i in range(n)], "profit": [1.0] * n,
                       "commission": [0.0] * n, "swap": [0.0] * n})
    curve = result_curve(df, "live")
    assert len(curve["t"]) == len(curve["y"]) == CURVE_POINTS  # 1,000 points, not 25,000 rows of 30 columns
    assert curve["y"][0] == 1.0 and curve["y"][-1] == float(n)  # every trade is in the sum
    assert curve["y"] == sorted(curve["y"])
    small = result_curve(df.iloc[:10], "live")
    assert small["y"] == [float(i) for i in range(1, 11)]  # nothing thinned below the limit
    assert result_curve(df.iloc[0:0], "live") == {"t": [], "y": []}


# ------------------------------------------------------------------ every config in one answer


def test_every_active_config_comes_in_one_answer_equal_to_the_single_reads(stack):
    client, *_ = stack
    h = headers(client)
    names = client.get("/configs", headers=h).json()
    all_at_once = client.get("/configs/active", headers=h).json()
    assert sorted(all_at_once) == sorted(names) and "risk" in all_at_once
    for name in names:
        assert all_at_once[name] == client.get(f"/configs/{name}", headers=h).json()
    assert client.get("/configs/active").status_code == 401
    assert client.get("/configs/nonsense", headers=h).status_code == 404  # "active" is not taken for a name


# ------------------------------------------------------------------ account rows: shared reads, one Redis round trip


def _accounts(repo, n: int) -> list[int]:
    uid = repo.add_user("ann@example.com", status="active", password_hash="x")
    return [repo.add_account(f"client {i}", user_id=uid, status="active") for i in range(n)]


def test_the_account_list_reads_each_bots_status_in_one_round_trip_and_the_risk_config_once(stack, monkeypatch):
    client, _, repo, bus, _ = stack
    ids = _accounts(repo, 4)
    for i in ids:
        b = bus.for_account(i)
        b.beat(mode="watch")
        b.write_mode(Mode.WATCH)
        b.write_state({"mode": "watch", "account": {"equity": 1000.0 + i, "currency": "USD"}, "pending_approvals": i})
    h = headers(client)
    calls = {"heartbeat_age": 0, "read_state": 0, "read_mode": 0, "risk": 0, "live": 0}
    for name in ("heartbeat_age", "read_state", "read_mode"):
        real = getattr(Bus, name)
        monkeypatch.setattr(Bus, name, lambda self, *a, _n=name, _r=real, **k: (calls.__setitem__(_n, calls[_n] + 1),
                                                                                _r(self, *a, **k))[1])
    real_risk, real_live = accounts_routes._risk_cfg, accounts_routes.bots_live
    monkeypatch.setattr(accounts_routes, "_risk_cfg",
                        lambda request: (calls.__setitem__("risk", calls["risk"] + 1), real_risk(request))[1])
    monkeypatch.setattr(accounts_routes, "bots_live",
                        lambda request, ids: (calls.__setitem__("live", calls["live"] + 1), real_live(request, ids))[1])
    rows = client.get("/admin/accounts", headers=h).json()
    assert len(rows) == 5  # the administrator's own and the four clients'
    # five accounts used to cost 15 Redis reads and 5 validations of the whole risk config
    assert calls == {"heartbeat_age": 0, "read_state": 0, "read_mode": 0, "risk": 1, "live": 1}
    by_id = {r["id"]: r for r in rows}
    for i in ids:  # ... for the same rows
        assert by_id[i]["online"] is True and by_id[i]["mode"] == "watch" and by_id[i]["equity"] == 1000.0 + i
        assert by_id[i]["pending_approvals"] == i and by_id[i]["user_id"] is not None
    calls.update(risk=0, live=0)
    me = client.get("/me", headers=h).json()
    assert len(me["accounts"]) == 5 and calls["risk"] == 1 and calls["live"] == 1
    moving = ("user_email", "heartbeat_age_s")  # the age grows between the two requests

    def same(r: dict) -> dict:
        return {k: v for k, v in r.items() if k not in moving}

    assert [same(a) for a in me["accounts"]] == [same(r) for r in rows]


def test_an_account_whose_bot_never_ran_is_offline_and_off(stack):
    client, _, repo, _, _ = stack
    (new,) = _accounts(repo, 1)
    row = next(r for r in client.get("/admin/accounts", headers=headers(client)).json() if r["id"] == new)
    assert row["online"] is False and row["heartbeat_age_s"] is None and row["mode"] == "off" and row["equity"] is None


def test_the_users_list_reads_every_login_lock_in_one_round_trip(stack, monkeypatch):
    from api.routes import admin as admin_routes
    from api.routes.session import LOCK_AFTER, fail_key

    client, _, repo, bus, _ = stack
    for n in range(6):
        repo.add_user(f"user{n}@example.com", status="active", password_hash="x")
    bus.r.set(fail_key("user3@example.com"), LOCK_AFTER, ex=600)
    bus.r.set(fail_key("user4@example.com"), LOCK_AFTER - 1, ex=600)
    asked = []
    real = admin_routes._locks
    monkeypatch.setattr(admin_routes, "_locks", lambda request, emails: (asked.append(list(emails)),
                                                                         real(request, emails))[1])
    users = client.get("/admin/users", headers=headers(client)).json()
    assert len(asked) == 1 and len(asked[0]) == 6  # one pipeline for six logins (it was one or two reads each)
    locked = {u["email"]: (u["locked"], u["lock_seconds"]) for u in users}
    assert locked["user3@example.com"][0] is True and 0 < locked["user3@example.com"][1] <= 600
    assert locked["user4@example.com"] == (False, None) and locked["user0@example.com"] == (False, None)
