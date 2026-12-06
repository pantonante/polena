"""A failed optimization must not turn into trades."""

import pytest

from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.models.portfolio import Holding, Portfolio
from robo_advisor.optimization.mean_variance import MeanVarianceOptimizer
from robo_advisor.optimization.min_cvar import MinCVaROptimizer
from robo_advisor.optimization.risk_parity import RiskParityOptimizer
from robo_advisor.report import ReportGenerator

from conftest import ASSET_CLASSES, make_engine, make_universe

# Real estate has no ETF in the synthetic universe, so 30% cannot be met.
INFEASIBLE = "equity:0.7,real_estate:0.3"


@pytest.mark.parametrize(
    "optimizer",
    [MeanVarianceOptimizer(), RiskParityOptimizer(), MinCVaROptimizer()],
)
def test_infeasible_problem_returns_no_weights(optimizer, returns):
    constraints = AllocationConstraints.from_allocation_string(INFEASIBLE)

    result = optimizer.optimize(
        returns[list(ASSET_CLASSES)], constraints, ASSET_CLASSES
    )

    assert not result.success
    assert result.weights == {}


@pytest.mark.parametrize("method", ["mean_variance", "risk_parity", "min_cvar"])
def test_engine_recommends_no_trades_when_optimization_fails(method):
    portfolio = Portfolio(holdings=[Holding("EQ1", 50, 90.0)], cash=5000.0)
    constraints = AllocationConstraints.from_allocation_string(INFEASIBLE)

    result = make_engine().run(
        portfolio, make_universe(), constraints, optimizer_method=method
    )

    assert not result.optimization_result.success
    assert result.trades == []
    assert result.total_transaction_cost == 0.0
    assert not result.should_rebalance
    assert result.target_weights == {"EQ1": pytest.approx(0.5)}

    markdown = ReportGenerator().generate(result, output_format="markdown")
    assert "NO RECOMMENDATION" in markdown
