"""Loss limits measure the bot's own trades, each in % of the equity it was sized on: manual trades, deposits,
withdrawals, demo resets and a switch to a smaller or bigger account never lock it (owner decisions 2026-10-28 and
2026-10-31)."""

from datetime import UTC, datetime, timedelta

import pytest

from bot.risk import AccountState, bot_result
from db.repo import Repo

DAY = datetime(2026, 10, 30, tzinfo=UTC)


def approx(x):
    return pytest.approx(x, abs=1e-3)  # bot_result rounds its %s to 4 decimals


def test_bot_numbers_win_over_the_account_balance():
    # the account fell 38% (manual trades), the bot itself is flat: no limit is used
    st = AccountState(equity=6_150, day_start_equity=10_000, peak_equity=10_016, bot_pnl_today=0.0,
                      bot_drawdown=0.0, bot_day_pct=0.0, bot_drawdown_pct=0.0)
    assert st.daily_loss_pct == 0.0 and st.drawdown_pct == 0.0


def test_bot_losses_count():
    st = AccountState(equity=9_700, day_start_equity=10_000, peak_equity=10_000, bot_day_pct=-3.0,
                      bot_drawdown_pct=4.9)
    assert st.daily_loss_pct == pytest.approx(3.0) and st.drawdown_pct == pytest.approx(4.9)


def test_without_bot_numbers_the_account_is_used():
    """The backtester's state (every trade is the bot's) keeps the equity-based limits."""
    st = AccountState(equity=9_650, day_start_equity=10_000, peak_equity=11_000)
    assert st.daily_loss_pct == pytest.approx(3.5) and st.drawdown_pct == pytest.approx(1350 / 11_000 * 100)


def test_a_smaller_account_later_does_not_inflate_the_drawdown():
    """30 Oct 2026: 118 USD lost on the 10,000 USD demo read as a 54% drawdown on the new ~100 USD demo."""
    closed = [(DAY - timedelta(days=3), 50.0, 10_000.0), (DAY - timedelta(days=2), -118.0, 10_050.0)]
    r = bot_result(closed, [], equity=99.85, day=DAY)
    assert r.drawdown == 118.0  # the money is still the bot's
    assert r.drawdown_pct == approx((1.005 - 1.005 * (1 - 118 / 10_050)) / 1.005 * 100)
    assert r.drawdown_pct < 1.2 and r.day_pct == 0.0


def test_a_deposit_or_withdrawal_does_not_change_todays_result():
    closed = [(DAY + timedelta(hours=9), -20.0, 1_000.0)]  # the bot lost 2% of the account it traded
    for equity in (50_000.0, 980.0, 100.0):  # deposit, nothing, withdrawal
        r = bot_result(closed, [], equity=equity, day=DAY)
        assert r.day_pct == approx(-2.0) and r.pnl_today == -20.0


def test_open_positions_count_against_their_entry_equity():
    # a manual trade halved the account since the bot's entry: its floating -10 is 1% of what it was sized on
    r = bot_result([], [(-10.0, 1_000.0)], equity=500.0, day=DAY)
    assert r.day_pct == approx(-1.0) and r.drawdown_pct == approx(1.0) and r.pnl_today == -10.0
    # a trade whose entry equity is unknown counts against the current equity
    assert bot_result([], [(-10.0, None)], equity=500.0, day=DAY).day_pct == approx(-2.0)


def test_results_compound_and_the_peak_can_be_reset():
    closed = [(DAY - timedelta(days=2), 100.0, 1_000.0), (DAY - timedelta(days=1), -110.0, 1_100.0),
              (DAY + timedelta(hours=8), -55.0, 990.0)]
    r = bot_result(closed, [], equity=935.0, day=DAY)
    peak, now = 1.1, 1.1 * 0.9 * (1 - 55 / 990)
    assert r.drawdown_pct == approx((peak - now) / peak * 100) and r.drawdown == 165.0
    assert r.day_pct == approx(-55 / 990 * 100)
    # drawdown_peak_since after the first two trades: only today's loss is the drawdown
    fresh = bot_result(closed, [], equity=935.0, day=DAY, peak_since=DAY)
    assert fresh.drawdown_pct == approx(55 / 990 * 100) and fresh.drawdown == 55.0


def _trade(repo, opened, closed=None, net=0.0, ticket=1):
    tid = repo.open_trade(kind="live", strategy="quiet_range", config_version=1, symbol="EURUSD", side="buy", magic=1,
                          position_ticket=ticket, volume=0.1, open_time=opened, open_price=1.1, sl=1.09, tp=1.12,
                          initial_sl=1.09)
    if closed is not None:
        repo.close_trade(tid, close_time=closed, close_price=1.1, close_reason="sl", profit=net, commission=0.0,
                         swap=0.0, r_multiple=-1.0)


def _snapshot(repo, at, equity):
    repo.add_equity(balance=equity, equity=equity, margin=0.0, free_margin=equity, open_positions=0, mode="auto",
                    time=at)


def test_repo_gives_each_trade_the_equity_it_was_sized_on():
    repo = Repo("sqlite://")
    repo.create_all()
    repo.ensure_account(1)
    repo.ensure_account(2)
    one, two = repo.for_account(1), repo.for_account(2)
    _snapshot(one, DAY, 10_000.0)
    _snapshot(one, DAY + timedelta(hours=2), 99.85)  # the owner switched to a ~100 USD demo
    _snapshot(two, DAY + timedelta(hours=1), 555.0)  # another account's snapshots never count
    _trade(one, DAY + timedelta(hours=1), DAY + timedelta(hours=1, minutes=30), -118.0, ticket=1)
    _trade(one, DAY + timedelta(hours=3), ticket=2)
    _trade(one, DAY - timedelta(hours=1), DAY - timedelta(minutes=30), 5.0, ticket=3)  # before any snapshot
    assert one.bot_closed_pnl() == [(DAY - timedelta(minutes=30), 5.0, 10_000.0),
                                    (DAY + timedelta(hours=1, minutes=30), -118.0, 10_000.0)]
    assert one.bot_open_equity() == {2: 99.85}
    assert two.bot_closed_pnl() == [] and two.bot_open_equity() == {}
