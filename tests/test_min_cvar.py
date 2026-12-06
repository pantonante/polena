"""Tests for the minimum CVaR optimizer."""

from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.optimization.min_cvar import MinCVaROptimizer

from conftest import ASSET_CLASSES, make_returns

CONSTRAINTS = AllocationConstraints.from_allocation_string("equity:0.8,bond:0.2")


def _optimize(n_days: int, **kwargs):
    returns = make_returns(n_days=n_days)[list(ASSET_CLASSES)]
    return MinCVaROptimizer(**kwargs).optimize(returns, CONSTRAINTS, ASSET_CLASSES)


def test_refuses_to_optimize_a_thin_tail():
    result = _optimize(70)

    assert not result.success
    assert result.weights == {}
    assert "3 tail observations" in result.message
    assert "400 days" in result.message


def test_optimizes_when_the_tail_is_populated():
    result = _optimize(756)

    assert result.success
    assert abs(sum(result.weights.values()) - 1.0) < 1e-6
    assert "37 tail observations" in result.message


def test_lower_confidence_needs_less_history():
    assert not _optimize(250).success
    assert _optimize(250, confidence_level=0.90).success


def test_threshold_is_configurable():
    assert _optimize(70, min_tail_observations=3).success
