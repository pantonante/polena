"""Near-duplicate ETFs are collapsed to one."""

import numpy as np

from robo_advisor.analytics.overlap import find_redundant_tickers
from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.models.portfolio import Holding, Portfolio

from conftest import ASSET_CLASSES, PRICES, make_engine, make_returns, make_universe


def _returns_with_clone():
    returns = make_returns()
    noise = np.random.default_rng(1).normal(0, 0.0005, len(returns))
    returns.insert(0, "EQ1B", returns["EQ1"] + noise)
    return returns


def test_duplicate_is_dropped_in_favour_of_the_preferred_ticker():
    returns = _returns_with_clone()[["EQ1", "EQ1B", "EQ2", "BD1"]]

    redundant = find_redundant_tickers(returns, priority=["EQ1B", "EQ1"])

    assert list(redundant) == ["EQ1"]
    kept, correlation = redundant["EQ1"]
    assert kept == "EQ1B"
    assert correlation > 0.95


def test_no_duplicates_and_disabled():
    returns = _returns_with_clone()

    assert find_redundant_tickers(returns[["EQ1", "EQ3", "BD1", "GOLD"]]) == {}
    assert find_redundant_tickers(returns, max_correlation=1.0) == {}


def test_engine_keeps_the_held_duplicate():
    asset_classes = {"EQ1B": "equity", **ASSET_CLASSES}
    prices = {"EQ1B": 100.0, **PRICES}
    portfolio = Portfolio(holdings=[Holding("EQ1B", 20, 95.0)], cash=8000.0)
    constraints = AllocationConstraints.from_allocation_string("equity:0.8,bond:0.2")

    result = make_engine(_returns_with_clone(), prices).run(
        portfolio, make_universe(asset_classes), constraints
    )

    assert "EQ1" in result.excluded_tickers
    assert "EQ1B" in result.excluded_tickers["EQ1"]
    assert "EQ1" not in result.target_weights
    assert "EQ1B" in result.target_weights
