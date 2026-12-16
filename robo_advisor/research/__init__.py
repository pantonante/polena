"""Idea research: macro regime, theme scan and ETF scoring.

These steps come before the optimization. They put ideas in front of the
owner, who picks the ideas and sets the limits; Claude then builds the
allocation on the optimizer (see `robo_advisor.web.build`), choosing ETFs
for each idea, and each idea becomes a sleeve.
"""

from robo_advisor.research.hunter import score_candidates
from robo_advisor.research.market import MarketData, YahooMarketData
from robo_advisor.research.regime import REGIME_TICKERS, detect_regime
from robo_advisor.research.themes import THEMES, THEMES_BY_KEY, Theme, scan_themes

__all__ = [
    "MarketData",
    "REGIME_TICKERS",
    "THEMES",
    "THEMES_BY_KEY",
    "Theme",
    "YahooMarketData",
    "detect_regime",
    "scan_themes",
    "score_candidates",
]
