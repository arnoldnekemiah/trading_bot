from bot.strategies.base import Decision, MarketData, Strategy
from bot.strategies.quiet_range import QuietRange
from bot.strategies.scalp_breakout import ScalpBreakout
from bot.strategies.scalp_reversion import ScalpReversion
from bot.strategies.session_breakout import SessionBreakout
from bot.strategies.trend_pullback import TrendPullback
from bot.strategies.volume_profile import VolumeProfile
from bot.strategies.zones import OrderBlock, SupplyDemand

STRATEGIES: dict[str, Strategy] = {
    "quiet_range": QuietRange(),
    "order_block": OrderBlock(),
    "supply_demand": SupplyDemand(),
    "session_breakout": SessionBreakout(),
    "volume_profile": VolumeProfile(),
    "scalp_reversion": ScalpReversion(),
    "trend_pullback": TrendPullback(),
    "scalp_breakout": ScalpBreakout(),
}

__all__ = ["STRATEGIES", "Decision", "MarketData", "OrderBlock", "QuietRange", "ScalpBreakout", "ScalpReversion",
           "SessionBreakout", "Strategy", "SupplyDemand", "TrendPullback", "VolumeProfile"]
