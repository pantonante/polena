"""Tests for the convex Mean-Variance solver."""

import numpy as np
import pytest

from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.optimization.mean_variance import MeanVarianceOptimizer

from conftest import ASSET_CLASSES

TICKERS = list(ASSET_CLASSES)
CONSTRAINTS = AllocationConstraints.from_allocation_string("equity:0.8,bond:0.2")


def _random_feasible_portfolios(n: int) -> list[np.ndarray]:
    rng = np.random.default_rng(3)
    portfolios = []
    while len(portfolios) < n:
        w = rng.dirichlet(np.ones(len(TICKERS)) * 0.7)
        weights = dict(zip(TICKERS, w))
        if CONSTRAINTS.validate_weights(weights, ASSET_CLASSES)[0]:
            portfolios.append(w)
    return portfolios


def test_max_sharpe_beats_every_sampled_feasible_portfolio(returns):
    optimizer = MeanVarianceOptimizer(risk_free_rate=0.02)
    assets = returns[TICKERS]

    result = optimizer.optimize(assets, CONSTRAINTS, ASSET_CLASSES)

    assert result.success, result.message
    mu = optimizer._expected_returns(assets).to_numpy()
    cov = optimizer._covariance(assets).to_numpy()
    best_random = max(
        optimizer._calculate_portfolio_stats(w, mu, cov)[2]
        for w in _random_feasible_portfolios(300)
    )
    assert result.sharpe_ratio >= best_random - 1e-6


def test_risk_aversion_trades_return_for_lower_risk(returns):
    def solve(risk_aversion: float):
        return MeanVarianceOptimizer(
            mode="risk_aversion", risk_aversion=risk_aversion
        ).optimize(returns[TICKERS], CONSTRAINTS, ASSET_CLASSES)

    aggressive, cautious = solve(0.5), solve(20.0)

    assert aggressive.success and cautious.success
    assert cautious.expected_volatility < aggressive.expected_volatility
    assert cautious.expected_return <= aggressive.expected_return + 1e-9


def test_falls_back_to_minimum_variance_when_nothing_beats_cash(returns):
    assets = returns[TICKERS]

    result = MeanVarianceOptimizer(risk_free_rate=0.50).optimize(
        assets, CONSTRAINTS, ASSET_CLASSES
    )
    min_variance = MeanVarianceOptimizer(
        mode="risk_aversion", risk_aversion=1e6
    ).optimize(assets, CONSTRAINTS, ASSET_CLASSES)

    assert result.success
    assert "minimum-variance" in result.message
    assert result.expected_volatility == pytest.approx(
        min_variance.expected_volatility, rel=1e-3
    )
