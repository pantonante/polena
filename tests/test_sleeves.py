"""Sleeves: bounds on the combined weight of a group of ETFs."""

import numpy as np
import pytest

from robo_advisor.models.constraints import AllocationConstraints, Sleeve
from robo_advisor.models.portfolio import Holding, Portfolio
from robo_advisor.optimization.mean_variance import MeanVarianceOptimizer
from robo_advisor.optimization.min_cvar import MinCVaROptimizer
from robo_advisor.optimization.risk_parity import RiskParityOptimizer

from conftest import ASSET_CLASSES, PRICES, make_engine, make_returns, make_universe

OPTIMIZERS = [
    MeanVarianceOptimizer,
    lambda: MeanVarianceOptimizer(mode="risk_aversion", risk_aversion=3.0),
    RiskParityOptimizer,
    MinCVaROptimizer,
]


def _constraints(sleeves, **kwargs):
    kwargs.setdefault("max_weight", 0.6)
    return AllocationConstraints.from_allocation_string(
        "equity:0.8,bond:0.2", sleeves=sleeves, **kwargs
    )


@pytest.mark.parametrize("make_optimizer", OPTIMIZERS)
def test_every_optimizer_keeps_sleeves_within_bounds(make_optimizer, returns):
    sleeves = [
        Sleeve("Satellite", {"EQ2", "EQ5"}, max_weight=0.10),
        Sleeve("Gold", {"GOLD"}, min_weight=0.05, max_weight=0.08),
    ]
    # Gold is outside the asset class targets, so the equity and bond bands
    # are widened to leave it room.
    constraints = AllocationConstraints(
        asset_class_targets={"equity": 0.75, "bond": 0.25},
        asset_class_tolerance=0.1,
        max_position_weight=0.6,
        sleeves=sleeves,
    )

    result = make_optimizer().optimize(returns[list(ASSET_CLASSES)], constraints, ASSET_CLASSES)

    assert result.success, result.message
    valid, violations = constraints.validate_weights(result.weights, ASSET_CLASSES)
    assert valid, violations
    assert sleeves[0].weight(result.weights) <= 0.10 + 1e-6
    assert 0.05 - 1e-6 <= sleeves[1].weight(result.weights) <= 0.08 + 1e-6


def test_overlapping_sleeves_are_both_enforced(returns):
    sleeves = [
        Sleeve("Broad", {"EQ1", "EQ2", "EQ3"}, min_weight=0.5),
        Sleeve("Growth", {"EQ2"}, max_weight=0.05),
    ]

    result = MeanVarianceOptimizer().optimize(
        returns[list(ASSET_CLASSES)], _constraints(sleeves), ASSET_CLASSES
    )

    assert result.success, result.message
    assert sleeves[0].weight(result.weights) >= 0.5 - 1e-6
    assert result.weights.get("EQ2", 0.0) <= 0.05 + 1e-6


def test_sleeve_minimum_out_of_reach_is_explained(returns):
    sleeves = [Sleeve("Gold", {"GOLD"}, min_weight=0.3)]
    constraints = _constraints(sleeves, max_weight=0.2)

    result = MeanVarianceOptimizer().optimize(
        returns[list(ASSET_CLASSES)], constraints, ASSET_CLASSES
    )

    assert not result.success
    assert "Sleeve 'Gold'" in result.message
    assert "at most 20.0%" in result.message


def test_sleeve_without_usable_etfs_is_explained(returns):
    sleeves = [Sleeve("Japan", {"EWJ"}, min_weight=0.05)]

    result = MeanVarianceOptimizer().optimize(
        returns[list(ASSET_CLASSES)], _constraints(sleeves), ASSET_CLASSES
    )

    assert not result.success
    assert "none of its ETFs can be optimized" in result.message


def test_a_sleeve_with_only_a_maximum_and_no_usable_etf_is_ignored(returns):
    sleeves = [Sleeve("Japan", {"EWJ"}, max_weight=0.05)]

    result = MeanVarianceOptimizer().optimize(
        returns[list(ASSET_CLASSES)], _constraints(sleeves), ASSET_CLASSES
    )

    assert result.success, result.message


def test_invalid_sleeves_are_rejected():
    with pytest.raises(ValueError, match="no ETFs"):
        Sleeve("Empty", set())
    with pytest.raises(ValueError, match="minimum <= maximum"):
        Sleeve("Upside down", {"EQ1"}, min_weight=0.3, max_weight=0.1)
    with pytest.raises(ValueError, match="unique"):
        AllocationConstraints(sleeves=[Sleeve("A", {"EQ1"}), Sleeve("A", {"EQ2"})])
    with pytest.raises(ValueError, match="more than 100%"):
        AllocationConstraints(
            sleeves=[Sleeve("A", {"EQ1"}, min_weight=0.6), Sleeve("B", {"EQ2"}, min_weight=0.6)]
        )


def test_sleeve_from_dict_normalizes_tickers():
    sleeve = Sleeve.from_dict({"name": "Japan", "tickers": [" ewj", "dxj", ""], "max": 0.05})

    assert sleeve.tickers == {"EWJ", "DXJ"}
    assert (sleeve.min_weight, sleeve.max_weight) == (0.0, 0.05)


def test_engine_keeps_correlated_sleeve_etfs_and_reports_the_sleeve():
    # EQ6 is nearly a copy of EQ1 and would normally be dropped as a duplicate.
    returns = make_returns()
    rng = np.random.default_rng(3)
    returns.insert(0, "EQ6", returns["EQ1"] + rng.normal(0, 0.0005, len(returns)))
    classes = {**ASSET_CLASSES, "EQ6": "equity"}
    prices = {"EQ6": 50.0}

    engine = make_engine(returns=returns, prices={**PRICES, **prices}, run_backtest=False)
    sleeves = [Sleeve("Equal weight", {"EQ6"}, min_weight=0.05, max_weight=0.10)]
    result = engine.run(
        Portfolio(holdings=[Holding("EQ1", 100, 90.0), Holding("BD1", 100, 70.0)], cash=0.0),
        make_universe(classes),
        _constraints(sleeves),
    )

    assert "EQ6" not in result.excluded_tickers
    assert result.optimization_result.success, result.optimization_result.message
    report = result.sleeves[0]
    assert report["name"] == "Equal weight"
    assert report["current"] == pytest.approx(0.0)
    assert 0.05 - 1e-4 <= report["target"] <= 0.10 + 1e-4
    assert any("Sleeve Equal weight is at 0.0%" in r for r in result.rebalance_reasons)


def test_sleeve_is_not_measured_before_anything_is_invested():
    engine = make_engine(run_backtest=False)
    sleeves = [Sleeve("Gold", {"GOLD"}, max_weight=0.05)]

    result = engine.run(Portfolio(cash=10_000.0), make_universe(), _constraints(sleeves))

    assert result.sleeves[0]["current"] is None
    assert not any("Sleeve" in r for r in result.rebalance_reasons)


def test_duplicates_inside_one_sleeve_are_still_dropped():
    returns = make_returns()
    rng = np.random.default_rng(3)
    returns.insert(0, "EQ6", returns["EQ3"] + rng.normal(0, 0.0005, len(returns)))
    classes = {**ASSET_CLASSES, "EQ6": "equity"}

    engine = make_engine(returns=returns, prices={**PRICES, "EQ6": 50.0}, run_backtest=False)
    sleeves = [Sleeve("Core", set(classes), min_weight=0.6)]
    result = engine.run(Portfolio(cash=10_000.0), make_universe(classes), _constraints(sleeves))

    dropped = {"EQ3", "EQ6"} & set(result.excluded_tickers)
    assert len(dropped) == 1
    assert "correlated with" in result.excluded_tickers[dropped.pop()]


@pytest.mark.parametrize("method", ["mean_variance", "risk_parity", "min_cvar"])
def test_a_holding_that_copies_a_sleeve_etf_counts_toward_the_sleeve(monkeypatch, capsys, method):
    from robo_advisor.models.etf_universe import ETF

    def fetch_info(self):
        if self.ticker == "GLD2":
            self.asset_class = "commodity"
        self._info_fetched = True

    monkeypatch.setattr(ETF, "fetch_info", fetch_info)
    rng = np.random.default_rng(3)
    returns = make_returns()
    returns["GLD2"] = returns["GOLD"] + rng.normal(0, 0.0005, len(returns))  # the same gold, another fund
    # GLD2 is 7.6% of the portfolio and outside the universe; the Gold idea allows 5% of gold.
    portfolio = Portfolio(holdings=[Holding("GLD2", 4, 150.0)], cash=9240.0)
    constraints = AllocationConstraints(
        asset_class_targets={"equity": 0.75, "bond": 0.25},
        asset_class_tolerance=0.1,
        max_position_weight=0.6,
        sleeves=[Sleeve("Gold", {"GOLD"}, max_weight=0.05)],
    )

    result = make_engine(returns, {**PRICES, "GLD2": 190.0}).run(
        portfolio, make_universe(), constraints, optimizer_method=method
    )

    assert result.optimization_result.success, result.optimization_result.message
    gold = result.target_weights.get("GOLD", 0.0) + result.target_weights.get("GLD2", 0.0)
    assert gold <= 0.05 + 1e-4 < result.current_weights["GLD2"]
    assert any(t.ticker == "GLD2" and t.is_sell for t in result.trades)
    [sleeve] = result.sleeves
    assert sleeve["tickers"] == ["GLD2", "GOLD"]
    assert "counting GLD2 in Gold" in capsys.readouterr().out
