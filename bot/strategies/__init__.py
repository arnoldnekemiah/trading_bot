from bot.strategies.base import Decision, MarketData, Strategy
from bot.strategies.quiet_range import QuietRange

STRATEGIES: dict[str, Strategy] = {"quiet_range": QuietRange()}

__all__ = ["STRATEGIES", "Decision", "MarketData", "QuietRange", "Strategy"]
