"""Tests for hierarchical risk parity."""

import numpy as np
import pytest

from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.optimization.risk_parity import RiskParityOptimizer

from conftest import ASSET_CLASSES

UNCONSTRAINED = AllocationConstraints(max_position_weight=1.0)


def _class_risk_shares(optimizer, returns, tickers, weights):
    cov = optimizer._covariance(returns[tickers]).to_numpy()
    w = np.array([weights[t] for t in tickers])
    shares = optimizer._risk_shares(w, cov)
    by_class: dict[str, float] = {}
    for ticker, share in zip(tickers, shares):
        by_class[ASSET_CLASSES[ticker]] = by_class.get(ASSET_CLASSES[ticker], 0.0) + share
    return by_class, dict(zip(tickers, shares))


@pytest.mark.parametrize(
    "tickers",
    [
        list(ASSET_CLASSES),
        ["EQ1", "EQ2", "BD1", "BD2", "GOLD"],
        ["EQ1", "BD1", "GOLD"],
    ],
)
def test_classes_share_risk_equally_however_many_etfs_each_has(returns, tickers):
    optimizer = RiskParityOptimizer()

    result = optimizer.optimize(returns[tickers], UNCONSTRAINED, ASSET_CLASSES)

    assert result.success, result.message
    by_class, _ = _class_risk_shares(optimizer, returns, tickers, result.weights)
    for share in by_class.values():
        assert share == pytest.approx(1 / 3, abs=0.005)


def test_etfs_within_a_class_share_its_risk_equally(returns):
    optimizer = RiskParityOptimizer()
    tickers = list(ASSET_CLASSES)

    result = optimizer.optimize(returns[tickers], UNCONSTRAINED, ASSET_CLASSES)

    _, shares = _class_risk_shares(optimizer, returns, tickers, result.weights)
    equity = [shares[t] for t in tickers if ASSET_CLASSES[t] == "equity"]
    assert max(equity) - min(equity) < 0.005


def test_allocation_band_is_respected(returns):
    constraints = AllocationConstraints.from_allocation_string("equity:0.8,bond:0.2")

    result = RiskParityOptimizer().optimize(
        returns[list(ASSET_CLASSES)], constraints, ASSET_CLASSES
    )

    assert result.success, result.message
    valid, violations = constraints.validate_weights(result.weights, ASSET_CLASSES)
    assert valid, violations


def test_target_volatility_is_met_by_holding_cash(returns):
    tickers = list(ASSET_CLASSES)
    base = RiskParityOptimizer().optimize(returns[tickers], UNCONSTRAINED, ASSET_CLASSES)
    target = base.expected_volatility / 2

    result = RiskParityOptimizer(target_volatility=target).optimize(
        returns[tickers], UNCONSTRAINED, ASSET_CLASSES
    )

    assert result.expected_volatility == pytest.approx(target)
    assert result.cash_weight == pytest.approx(0.5)
    assert sum(result.weights.values()) == pytest.approx(0.5)
    assert result.weights["EQ1"] == pytest.approx(base.weights["EQ1"] / 2)


def test_target_volatility_above_the_portfolio_does_not_lever(returns):
    tickers = list(ASSET_CLASSES)

    result = RiskParityOptimizer(target_volatility=0.9).optimize(
        returns[tickers], UNCONSTRAINED, ASSET_CLASSES
    )

    assert result.cash_weight == 0.0
    assert sum(result.weights.values()) == pytest.approx(1.0)
    assert "leverage" in result.message
