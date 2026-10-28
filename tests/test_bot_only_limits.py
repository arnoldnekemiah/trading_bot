"""Loss limits measure the bot's own trades: manual trades, deposits and demo resets never lock it."""

import pytest

from bot.risk import AccountState


def test_bot_numbers_win_over_the_account_balance():
    # the account fell 38% (manual trades), the bot itself is flat: no limit is used
    st = AccountState(equity=6_150, day_start_equity=10_000, peak_equity=10_016, bot_pnl_today=0.0,
                      bot_drawdown=0.0)
    assert st.daily_loss_pct == 0.0 and st.drawdown_pct == 0.0


def test_bot_losses_count():
    st = AccountState(equity=9_700, day_start_equity=10_000, peak_equity=10_000, bot_pnl_today=-300.0,
                      bot_drawdown=500.0)
    assert st.daily_loss_pct == pytest.approx(3.0)
    assert st.drawdown_pct == pytest.approx(500 / 10_200 * 100)


def test_without_bot_numbers_the_account_is_used():
    """The backtester's state (every trade is the bot's) keeps the equity-based limits."""
    st = AccountState(equity=9_650, day_start_equity=10_000, peak_equity=11_000)
    assert st.daily_loss_pct == pytest.approx(3.5) and st.drawdown_pct == pytest.approx(1350 / 11_000 * 100)
