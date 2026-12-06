"""Macro regime read from the relative prices of liquid ETFs.

Six ratios between ETFs say how markets have been pricing the economy over
the last year: whether gains are spreading beyond the largest companies,
whether credit is calm, whether long bonds are rallying or selling off,
whether stocks and bonds move together. Each ratio's six-month average is
compared with its twelve-month average, and the pattern is matched to one of
five named regimes.

The approach follows the cross-asset ratio idea of the macro-regime-detector
skill in tradermonty/claude-trading-skills, re-implemented here so it can be
run on any past date and tested. The rules and weights are judgement, not
estimates; nobody has shown that they predict returns. They describe the
past year in a few words and suggest which ideas fit it.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

REGIME_TICKERS = ["RSP", "SPY", "IWM", "HYG", "LQD", "TLT", "SHY", "XLY", "XLP"]

# A ratio whose six-month average is within this of its twelve-month average
# is treated as flat.
FLAT_BAND = 0.005
# Daily stock-bond correlation above this over the last six months means
# bonds stopped hedging stocks.
POSITIVE_CORRELATION = 0.2
# The best-matching regime must match at least this share of its evidence,
# or the reading is "Transitional".
MIN_MATCH = 0.7


@dataclass(frozen=True)
class Component:
    """One ETF ratio and what its direction means."""

    key: str
    name: str
    numerator: str
    denominator: str
    weight: float
    rising: str
    falling: str


COMPONENTS = (
    Component("breadth", "Equal-weight against cap-weight", "RSP", "SPY", 0.25,
              "Gains are spreading beyond the largest companies.",
              "The largest companies are leading; the market is concentrated."),
    Component("duration", "Long against short Treasuries", "TLT", "SHY", 0.20,
              "Long bonds are rallying: markets expect lower rates or a slowdown.",
              "Long bonds are selling off: inflation or term premium is pushing long yields up."),
    Component("credit", "High-yield against investment-grade bonds", "HYG", "LQD", 0.15,
              "Credit is calm; investors are taking risk.",
              "Credit is under stress; investors are avoiding risk."),
    Component("size", "Small caps against large caps", "IWM", "SPY", 0.15,
              "Small companies are keeping up with large ones.",
              "Small companies are lagging large ones."),
    Component("stocks_bonds", "Stocks against long Treasuries", "SPY", "TLT", 0.15,
              "Stocks are beating long bonds.",
              "Long bonds are beating stocks."),
    Component("rotation", "Discretionary against staples", "XLY", "XLP", 0.10,
              "Consumers' cyclical spending is leading defensives.",
              "Defensive staples are leading cyclical spending."),
)
COMPONENTS_BY_KEY = {c.key: c for c in COMPONENTS}

# Evidence for each regime: (component, direction it needs). "corr+" is the
# stock-bond correlation being positive. Weights come from the components.
REGIME_RULES: dict[str, list[tuple[str, str]]] = {
    "Broadening": [("breadth", "rising"), ("size", "rising"), ("credit", "rising"), ("rotation", "rising")],
    "Concentration": [("breadth", "falling"), ("size", "falling"), ("credit", "flat_or_rising")],
    "Contraction": [("credit", "falling"), ("duration", "rising"), ("stocks_bonds", "falling"), ("rotation", "falling")],
    "Inflationary": [("duration", "falling"), ("stocks_bonds_corr", "positive"), ("credit", "flat_or_rising")],
}

REGIMES = {
    "Broadening": {
        "summary": "Gains are spreading out: equal-weight and small companies are keeping up and credit is calm.",
        "posture": "Leaning away from the largest companies has worked lately. An equal-weight or small-cap sleeve fits this regime.",
        "themes": ["equal_weight", "small_caps", "industrials"],
    },
    "Concentration": {
        "summary": "A few large companies are carrying the market while breadth narrows.",
        "posture": "A cap-weighted core already owns the leaders. Adding more of them raises concentration; a small equal-weight sleeve hedges a reversal.",
        "themes": ["equal_weight", "health_care"],
    },
    "Contraction": {
        "summary": "Credit is weakening, defensives lead and long bonds are rallying.",
        "posture": "Quality and duration have protected in this regime: Treasuries, health care and staples.",
        "themes": ["intermediate_treasuries", "t_bills", "health_care", "staples"],
    },
    "Inflationary": {
        "summary": "Long yields are rising and stocks and bonds are falling together.",
        "posture": "Long bonds have not hedged stocks in this regime. Short Treasuries, inflation-protected bonds and real assets have.",
        "themes": ["t_bills", "tips", "gold", "commodities"],
    },
    "Transitional": {
        "summary": "No regime fits clearly; the signals disagree.",
        "posture": "No tilt is suggested. Keep the core allocation and wait for a clearer reading.",
        "themes": [],
    },
}


def _monthly_ratio(prices: pd.DataFrame, numerator: str, denominator: str) -> pd.Series:
    ratio = (prices[numerator] / prices[denominator]).dropna()
    return ratio.resample("ME").last().dropna()


def read_component(prices: pd.DataFrame, component: Component) -> dict:
    """Direction of one ratio: its 6-month against its 12-month average.

    Args:
        prices: Daily closes with tickers as columns.
        component: The ratio to read.

    Returns:
        Dictionary with the trend (6-month average over 12-month average,
        minus one), the 3-month change, the direction and what it means.
        Direction is None when there is less than a year of data.
    """
    base = {
        "key": component.key,
        "name": component.name,
        "pair": f"{component.numerator}/{component.denominator}",
        "weight": component.weight,
    }
    if component.numerator not in prices or component.denominator not in prices:
        return {**base, "trend": None, "change_3m": None, "direction": None, "reading": "No data."}
    monthly = _monthly_ratio(prices, component.numerator, component.denominator)
    if len(monthly) < 12:
        return {**base, "trend": None, "change_3m": None, "direction": None,
                "reading": "Less than a year of data."}

    trend = float(monthly.tail(6).mean() / monthly.tail(12).mean() - 1.0)
    change_3m = float(monthly.iloc[-1] / monthly.iloc[-4] - 1.0)
    if trend > FLAT_BAND:
        direction, reading = "rising", component.rising
    elif trend < -FLAT_BAND:
        direction, reading = "falling", component.falling
    else:
        direction, reading = "flat", "No clear direction."
    return {**base, "trend": trend, "change_3m": change_3m, "direction": direction, "reading": reading}


def stock_bond_correlation(prices: pd.DataFrame, days: int = 126) -> float | None:
    """Correlation of daily SPY and TLT returns over the last ``days``."""
    if "SPY" not in prices or "TLT" not in prices:
        return None
    returns = prices[["SPY", "TLT"]].pct_change().dropna().tail(days)
    if len(returns) < 40:
        return None
    value = float(returns["SPY"].corr(returns["TLT"]))
    return value if np.isfinite(value) else None


def _matches(need: str, direction: str | None, correlation: float | None) -> bool | None:
    if need == "positive":
        return None if correlation is None else correlation > POSITIVE_CORRELATION
    if direction is None:
        return None
    if need == "flat_or_rising":
        return direction in ("flat", "rising")
    return direction == need


def detect_regime(prices: pd.DataFrame) -> dict:
    """Name the macro regime of the last year.

    Args:
        prices: Daily closes covering at least 13 months, with the tickers in
            ``REGIME_TICKERS`` as columns.

    Returns:
        Dictionary with the regime name, its summary and suggested posture,
        the theme keys that fit it, a score per regime (share of its evidence
        that matches) and the reading of every component.
    """
    components = {c.key: read_component(prices, c) for c in COMPONENTS}
    correlation = stock_bond_correlation(prices)

    scores: dict[str, float] = {}
    for regime, rules in REGIME_RULES.items():
        matched = considered = 0.0
        for key, need in rules:
            source = "stocks_bonds" if key == "stocks_bonds_corr" else key
            weight = COMPONENTS_BY_KEY[source].weight
            result = _matches(need, components[source]["direction"], correlation)
            if result is None:
                continue
            considered += weight
            matched += weight if result else 0.0
        scores[regime] = matched / considered if considered else 0.0

    usable = sum(1 for c in components.values() if c["direction"] is not None)
    best = max(scores, key=lambda r: (scores[r], len(REGIME_RULES[r])))
    name = best if usable >= 4 and scores[best] >= MIN_MATCH else "Transitional"
    runner_up = sorted(scores, key=scores.get, reverse=True)

    return {
        "regime": name,
        "summary": REGIMES[name]["summary"],
        "posture": REGIMES[name]["posture"],
        "themes": REGIMES[name]["themes"],
        "scores": scores,
        "closest": [r for r in runner_up if r != name][:2],
        "components": list(components.values()),
        "stock_bond_correlation": correlation,
        "as_of": prices.index[-1].strftime("%Y-%m-%d") if len(prices.index) else None,
    }
