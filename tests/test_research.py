"""Regime, theme scan and ETF scoring on synthetic prices."""

import numpy as np
import pandas as pd
import pytest

from robo_advisor.research.hunter import score_candidates
from robo_advisor.research.regime import detect_regime, read_component, COMPONENTS_BY_KEY
from robo_advisor.research.themes import Theme, describe_trend, scan_themes


def _index(days: int) -> pd.DatetimeIndex:
    return pd.bdate_range(end="2026-12-04", periods=days)


def _path(days: int, annual_drift: float, volatility: float = 0.15, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    daily = rng.normal(annual_drift / 252, volatility / np.sqrt(252), days)
    return 100 * np.exp(np.cumsum(daily))


def test_trend_stages_follow_what_happened():
    days = 400
    rising = pd.Series(_path(days, 0.30, 0.10, seed=1), index=_index(days))
    falling = pd.Series(_path(days, -0.40, 0.10, seed=2), index=_index(days))

    up = describe_trend(rising)
    down = describe_trend(falling)

    assert up["stage"] in ("Rising", "Stretched")
    assert up["momentum"] > 0 and up["strength"] > 0
    assert down["stage"] == "Falling"
    assert down["strength"] < 0


def test_cash_like_fund_does_not_top_the_scan():
    days = 400
    index = _index(days)
    bills = pd.Series(100 * np.exp(np.arange(days) * 0.045 / 252), index=index)
    stocks = pd.Series(_path(days, 0.30, 0.10, seed=1), index=index)
    themes = (
        Theme("bills", "Bills", "bond", "", ("BIL",)),
        Theme("stocks", "Stocks", "equity", "", ("STK",)),
        Theme("gone", "Gone", "equity", "", ("NONE",)),
    )

    rows = scan_themes(pd.DataFrame({"BIL": bills, "STK": stocks}), themes)

    assert [r["key"] for r in rows] == ["stocks", "bills", "gone"]
    assert rows[1]["stage"] in ("Rising", "Stretched") and not rows[1]["extended"]
    assert rows[2]["stage"] == "No data"


def _regime_prices(spread: dict[str, float], days: int = 600, corr_bonds: bool = False) -> pd.DataFrame:
    """Prices where each ticker drifts relative to SPY as given."""
    rng = np.random.default_rng(11)
    market = rng.normal(0.0004, 0.01, days)
    data = {}
    for ticker in ["SPY", "RSP", "IWM", "HYG", "LQD", "TLT", "SHY", "XLY", "XLP"]:
        noise = rng.normal(0, 0.002, days)
        base = market if ticker not in ("TLT", "SHY", "LQD") else rng.normal(0, 0.004, days)
        if ticker == "TLT" and corr_bonds:
            base = 0.8 * market + rng.normal(0, 0.003, days)
        data[ticker] = 100 * np.exp(np.cumsum(base + noise + spread.get(ticker, 0.0) / 252))
    return pd.DataFrame(data, index=_index(days))


def test_broadening_is_recognised():
    prices = _regime_prices({"RSP": 0.15, "IWM": 0.25, "HYG": 0.10, "XLY": 0.15})

    reading = detect_regime(prices)

    assert reading["regime"] == "Broadening"
    assert "equal_weight" in reading["themes"]
    assert read_component(prices, COMPONENTS_BY_KEY["breadth"])["direction"] == "rising"


def test_inflationary_needs_falling_long_bonds_and_positive_correlation():
    prices = _regime_prices({"TLT": -0.25, "SHY": 0.02, "HYG": 0.03, "LQD": -0.02, "RSP": -0.1}, corr_bonds=True)

    reading = detect_regime(prices)

    assert reading["regime"] == "Inflationary"
    assert reading["stock_bond_correlation"] > 0.2
    assert set(reading["themes"]) >= {"t_bills", "tips"}


def test_too_little_history_is_transitional():
    prices = _regime_prices({"RSP": 0.2}, days=150)

    reading = detect_regime(prices)

    assert reading["regime"] == "Transitional"
    assert all(c["direction"] is None for c in reading["components"])


def test_scoring_prefers_cheap_large_liquid_old_funds_and_flags_problems():
    days = 1300
    index = _index(days)
    core = _path(days, 0.08, 0.15, seed=5)
    prices = pd.DataFrame(
        {
            "CORE": core,
            "GOOD": _path(days, 0.10, 0.20, seed=6),
            "COPY": core * (1 + np.random.default_rng(7).normal(0, 0.0005, days)),
            "YOUNG": np.r_[np.full(days - 100, np.nan), _path(100, 0.1, 0.2, seed=8)],
        },
        index=index,
    )
    info = {
        "GOOD": {"expense_ratio": 0.0009, "total_assets": 20e9, "avg_volume": 5e6},
        "COPY": {"expense_ratio": 0.0095, "total_assets": 40e6, "avg_volume": 1e4},
        "YOUNG": {"expense_ratio": 0.0030, "total_assets": None, "avg_volume": 2e5},
    }

    rows = score_candidates(["COPY", "YOUNG", "GOOD", "GHOST"], prices, info, ["CORE"])
    by_ticker = {r["ticker"]: r for r in rows}

    assert rows[0]["ticker"] == "GOOD"
    assert rows[-1]["ticker"] == "GHOST"
    assert by_ticker["GOOD"]["flags"] == []
    copy_flags = " ".join(by_ticker["COPY"]["flags"])
    assert "Expensive" in copy_flags and "Small fund" in copy_flags
    assert "Thinly traded" in copy_flags and "almost exactly with the core" in copy_flags
    assert any("Only 100 days" in f for f in by_ticker["YOUNG"]["flags"])
    assert by_ticker["GHOST"]["flags"][0] == "No price data"
    assert by_ticker["COPY"]["correlation_core"] == pytest.approx(1.0, abs=0.01)
