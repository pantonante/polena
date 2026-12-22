"""Shared offline fixtures: a synthetic market and an engine that uses it."""

import numpy as np
import pandas as pd
import pytest

from robo_advisor.engine import RebalancingEngine
from robo_advisor.models.etf_universe import ETF, ETFUniverse

ASSET_CLASSES = {
    "EQ1": "equity",
    "EQ2": "equity",
    "EQ3": "equity",
    "EQ4": "equity",
    "EQ5": "equity",
    "BD1": "bond",
    "BD2": "bond",
    "GOLD": "commodity",
}
PRICES = {
    "EQ1": 100.0,
    "EQ2": 250.0,
    "EQ3": 40.0,
    "EQ4": 75.0,
    "EQ5": 480.0,
    "BD1": 70.0,
    "BD2": 45.0,
    "GOLD": 190.0,
    "SPY": 600.0,
}


def make_returns(n_days: int = 756, seed: int = 7) -> pd.DataFrame:
    """Daily returns from a simple factor model, including a SPY benchmark."""
    rng = np.random.default_rng(seed)
    index = pd.bdate_range("2023-01-02", periods=n_days)
    market = rng.normal(0.0005, 0.010, n_days)
    rates = rng.normal(0.0001, 0.003, n_days)

    data = {"SPY": market + rng.normal(0, 0.001, n_days)}
    betas = {"EQ1": 1.0, "EQ2": 1.3, "EQ3": 0.7, "EQ4": 0.9, "EQ5": 1.1}
    for ticker, beta in betas.items():
        data[ticker] = beta * market + rng.normal(0.0001, 0.006, n_days)
    data["BD1"] = rates + rng.normal(0, 0.001, n_days)
    data["BD2"] = 1.5 * rates - 0.05 * market + rng.normal(0, 0.002, n_days)
    data["GOLD"] = rng.normal(0.0003, 0.009, n_days)

    columns = list(ASSET_CLASSES) + ["SPY"]
    return pd.DataFrame(data, index=index)[columns]


class FakeFetcher:
    """Stands in for DataFetcher so tests never touch the network."""

    benchmark_ticker = "SPY"

    def __init__(self, returns: pd.DataFrame, prices: dict[str, float]) -> None:
        self.returns = returns
        self.prices = prices

    def get_current_prices(self, tickers: list[str]) -> dict[str, float]:
        return {t: self.prices.get(t, 0.0) for t in tickers}

    def get_returns(
        self, tickers: list[str], include_benchmark: bool = True
    ) -> pd.DataFrame:
        columns = [t for t in tickers if t in self.returns.columns]
        if include_benchmark and self.benchmark_ticker not in columns:
            columns.append(self.benchmark_ticker)
        return self.returns[columns]


def make_universe(asset_classes: dict[str, str] | None = None) -> ETFUniverse:
    """Universe whose metadata is already set, so nothing is fetched."""
    asset_classes = asset_classes or ASSET_CLASSES
    etfs = [
        ETF(
            ticker=ticker,
            asset_class=asset_class,
            _expense_ratio=0.001,
            _avg_daily_volume=1_000_000,
            _info_fetched=True,
        )
        for ticker, asset_class in asset_classes.items()
    ]
    return ETFUniverse(etfs=etfs, _info_fetched=True)


def make_engine(
    returns: pd.DataFrame | None = None,
    prices: dict[str, float] | None = None,
    **kwargs,
) -> RebalancingEngine:
    """Engine wired to synthetic data."""
    engine = RebalancingEngine(**kwargs)
    engine.data_fetcher = FakeFetcher(
        make_returns() if returns is None else returns, prices or PRICES
    )
    return engine


@pytest.fixture
def returns() -> pd.DataFrame:
    return make_returns()


@pytest.fixture
def universe() -> ETFUniverse:
    return make_universe()


class FakeMarket:
    """Deterministic research prices and fund details for any ticker; counts calls."""

    def __init__(self) -> None:
        self.price_calls: list[list[str]] = []
        self.info_calls: list[str] = []

    def prices(self, tickers, years):
        import zlib

        self.price_calls.append(list(tickers))
        days = int(years * 252)
        index = pd.bdate_range(end="2026-12-04", periods=days)
        data = {}
        for ticker in tickers:
            rng = np.random.default_rng(zlib.crc32(ticker.encode()))
            drift = rng.uniform(-0.1, 0.3) / 252
            data[ticker] = 100 * np.exp(np.cumsum(rng.normal(drift, 0.01, days)))
        return pd.DataFrame(data, index=index)

    def holdings(self, ticker):
        return {
            "EQ1": [("Apex Inc", 0.10), ("Birch Corp", 0.05)],
            "EQ2": [("Apex Inc. Class A", 0.20), ("Cedar Ltd", 0.10)],
        }.get(ticker, [])

    def info(self, ticker):
        self.info_calls.append(ticker)
        return {
            "name": f"{ticker} fund",
            "category": None,
            "expense_ratio": 0.001 * (1 + len(ticker) % 4),
            "total_assets": 5e9,
            "avg_volume": 1e6,
        }
