"""Score candidate ETFs for an idea on the things that do not need a forecast.

Given an idea, the question is not which ETF will do best but which is the
cheapest, largest, most liquid and longest-lived way to hold it, and whether
it adds anything to the core. Past returns are shown but are deliberately
left out of the score.
"""

import math

import numpy as np
import pandas as pd

# Score weights. Momentum is not among them on purpose.
SCORE_WEIGHTS = {"cost": 0.35, "size": 0.25, "liquidity": 0.20, "history": 0.20}

# Thresholds for the flags shown next to a candidate.
EXPENSIVE = 0.006
SMALL_FUND = 100e6
THIN_TRADING = 2e6
DUPLICATE = 0.95


def _scale(value: float | None, low: float, high: float, log: bool = False) -> float | None:
    """Map value to 0-100 between low and high, optionally on a log scale."""
    if value is None or not math.isfinite(value):
        return None
    if log:
        if value <= 0:
            return 0.0
        value, low, high = math.log10(value), math.log10(low), math.log10(high)
    return float(min(100.0, max(0.0, (value - low) / (high - low) * 100.0)))


def core_returns(returns: pd.DataFrame, core: list[str], fallback: str = "SPY") -> pd.Series | None:
    """Daily returns of an equal-weight mix of the core ETFs.

    Uses the core ETFs present in ``returns``, or ``fallback`` when none is.
    """
    present = [t for t in core if t in returns.columns]
    if present:
        return returns[present].mean(axis=1, skipna=True)
    if fallback in returns.columns:
        return returns[fallback]
    return None


def score_candidates(
    candidates: list[str],
    prices: pd.DataFrame,
    info: dict[str, dict],
    core: list[str],
    min_history_days: int = 252,
) -> list[dict]:
    """Measure and score each candidate ETF.

    Args:
        candidates: Tickers to score.
        prices: Daily closes covering several years, tickers as columns,
            NaN before a fund existed. Should include the core ETFs.
        info: Per ticker: name, category, expense_ratio, total_assets and
            avg_volume, any of which may be None.
        core: Tickers of the core portfolio, for the diversification measure.
        min_history_days: History the optimizer needs; younger funds are
            flagged because they would be left out.

    Returns:
        One dictionary per candidate, highest score first. Tickers with no
        price data are kept, flagged, at the end.
    """
    returns = prices.pct_change(fill_method=None)
    core_series = core_returns(returns, [t for t in core if t not in candidates] or core)

    rows = []
    for ticker in candidates:
        meta = info.get(ticker, {}) or {}
        series = prices[ticker].dropna() if ticker in prices.columns else pd.Series(dtype=float)
        days = int(len(series))
        last_price = float(series.iloc[-1]) if days else None
        expense = meta.get("expense_ratio")
        assets = meta.get("total_assets")
        volume = meta.get("avg_volume")
        dollar_volume = volume * last_price if volume and last_price else None

        daily = returns[ticker].dropna() if ticker in returns.columns else pd.Series(dtype=float)
        volatility = float(daily.tail(756).std() * np.sqrt(252)) if len(daily) > 20 else None
        one_year = float(series.iloc[-1] / series.iloc[-253] - 1.0) if days > 252 else None

        correlation = None
        if core_series is not None and len(daily) > 60:
            joined = pd.concat([daily, core_series], axis=1, join="inner").dropna().tail(756)
            if len(joined) > 60:
                value = float(joined.iloc[:, 0].corr(joined.iloc[:, 1]))
                correlation = value if math.isfinite(value) else None

        parts = {
            "cost": None if expense is None else _scale(-expense, -0.0075, 0.0),
            "size": _scale(assets, 50e6, 10e9, log=True),
            "liquidity": _scale(dollar_volume, 1e6, 500e6, log=True),
            "history": _scale(days / 252, 0.0, 5.0) if days else 0.0,
        }
        known = {k: v for k, v in parts.items() if v is not None}
        score = (
            sum(SCORE_WEIGHTS[k] * v for k, v in known.items()) / sum(SCORE_WEIGHTS[k] for k in known)
            if known
            else None
        )

        flags = []
        if not days:
            flags.append("No price data")
        elif days < min_history_days:
            flags.append(f"Only {days} days of history; the optimizer needs {min_history_days}")
        if expense is not None and expense > EXPENSIVE:
            flags.append(f"Expensive at {expense:.2%} a year")
        if assets is not None and assets < SMALL_FUND:
            flags.append("Small fund, closure risk")
        if dollar_volume is not None and dollar_volume < THIN_TRADING:
            flags.append("Thinly traded")
        if correlation is not None and correlation > DUPLICATE:
            flags.append("Moves almost exactly with the core")
        if expense is None or assets is None:
            flags.append("Fund data incomplete")

        rows.append(
            {
                "ticker": ticker,
                "name": meta.get("name"),
                "category": meta.get("category"),
                "expense_ratio": expense,
                "total_assets": assets,
                "dollar_volume": dollar_volume,
                "history_days": days,
                "history_years": days / 252 if days else 0.0,
                "volatility": volatility,
                "return_1y": one_year,
                "correlation_core": correlation,
                "score": None if score is None else round(score, 1),
                "flags": flags,
            }
        )

    rows.sort(key=lambda r: (r["history_days"] == 0, -(r["score"] or 0.0)))
    return rows
