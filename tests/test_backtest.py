"""Tests for the walk-forward backtest."""

import numpy as np
import pandas as pd
import pytest

from robo_advisor.analytics.risk_metrics import RiskMetrics
from robo_advisor.backtest import WalkForwardBacktest, naive_weights, simulate_period
from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.models.portfolio import Portfolio
from robo_advisor.optimization.base import BaseOptimizer, OptimizationResult
from robo_advisor.optimization.mean_variance import MeanVarianceOptimizer
from robo_advisor.optimization.min_cvar import MinCVaROptimizer
from robo_advisor.report import ReportGenerator

from conftest import ASSET_CLASSES, make_engine, make_returns, make_universe

TICKERS = list(ASSET_CLASSES)
CONSTRAINTS = AllocationConstraints.from_allocation_string("equity:0.8,bond:0.2")


class RecordingOptimizer(BaseOptimizer):
    """Records what history it was shown and returns fixed weights."""

    def __init__(self) -> None:
        super().__init__()
        self.last_dates: list[pd.Timestamp] = []

    def _solve(self, problem):
        raise NotImplementedError

    def optimize(self, returns, constraints, ticker_to_asset_class, frictions=None):
        self.last_dates.append(returns.index[-1])
        weights = {t: 1.0 / len(returns.columns) for t in returns.columns}
        return OptimizationResult(weights, 0.0, 0.0, 0.0)


def test_optimizer_never_sees_the_period_it_is_tested_on(returns):
    optimizer = RecordingOptimizer()
    assets = returns[TICKERS]

    result = WalkForwardBacktest(
        optimizer, RiskMetrics(), train_days=252, rebalance_days=63
    ).run(assets, CONSTRAINTS, ASSET_CLASSES)

    assert result.ran
    assert result.n_days == len(assets) - 252
    assert result.n_rebalances == 8
    assert result.start == f"{assets.index[252]:%Y-%m-%d}"
    for i, last_seen in enumerate(optimizer.last_dates):
        assert last_seen == assets.index[252 + 63 * i - 1]


def test_simulated_period_drifts_with_prices():
    period = np.array([[0.10, 0.0], [0.0, -0.50]])

    daily, end_weights = simulate_period(period, np.array([0.5, 0.5]))

    assert daily == pytest.approx([0.05, -0.25 / 1.05])
    assert end_weights == pytest.approx([0.55 / 0.80, 0.25 / 0.80])


def test_costs_reduce_backtested_returns(returns):
    def total_return(cost_rate: float) -> float:
        result = WalkForwardBacktest(
            MeanVarianceOptimizer(), RiskMetrics(), cost_rate=cost_rate
        ).run(returns[TICKERS], CONSTRAINTS, ASSET_CLASSES)
        return result.strategy_metrics["annualized_return"]

    assert total_return(0.01) < total_return(0.0)


def test_naive_mix_follows_the_allocation_targets():
    weights = dict(zip(TICKERS, naive_weights(TICKERS, CONSTRAINTS, ASSET_CLASSES)))

    assert weights["EQ1"] == pytest.approx(0.16)
    assert weights["BD1"] == pytest.approx(0.10)
    assert weights["GOLD"] == 0.0


def test_too_little_history_is_reported_not_faked():
    short = make_returns(n_days=280)[TICKERS]

    result = WalkForwardBacktest(MeanVarianceOptimizer(), RiskMetrics()).run(
        short, CONSTRAINTS, ASSET_CLASSES
    )

    assert not result.ran
    assert "Not enough history" in result.message


def test_cvar_backtest_waits_for_enough_tail_data(returns):
    backtest = WalkForwardBacktest(MinCVaROptimizer(), RiskMetrics(), train_days=252)

    result = backtest.run(returns[TICKERS], CONSTRAINTS, ASSET_CLASSES)

    assert backtest.train_days == 400
    assert result.ran
    assert result.failed_rebalances == 0


@pytest.mark.parametrize("method", ["mean_variance", "risk_parity", "min_cvar"])
def test_engine_reports_the_backtest(method):
    result = make_engine().run(
        Portfolio(cash=20_000.0), make_universe(), CONSTRAINTS, optimizer_method=method
    )

    assert result.backtest is not None and result.backtest.ran
    assert result.backtest.failed_rebalances == 0
    assert "benchmark" not in result.backtest.strategy_metrics
    markdown = ReportGenerator().generate(result, output_format="markdown")
    assert "## Out-of-Sample Backtest" in markdown
    assert "Naive Mix" in markdown
    ReportGenerator().generate(result, output_format="json")


def test_backtest_can_be_disabled():
    result = make_engine(run_backtest=False).run(
        Portfolio(cash=20_000.0), make_universe(), CONSTRAINTS
    )

    assert result.backtest is None
    assert "Out-of-Sample" not in ReportGenerator().generate(result, "markdown")
