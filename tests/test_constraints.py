"""Position-level constraints are enforced by every optimizer."""

import pytest

from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.optimization.mean_variance import MeanVarianceOptimizer
from robo_advisor.optimization.min_cvar import MinCVaROptimizer
from robo_advisor.optimization.risk_parity import RiskParityOptimizer

from conftest import ASSET_CLASSES

ALLOCATION = "equity:0.8,bond:0.2"
OPTIMIZERS = [
    MeanVarianceOptimizer,
    lambda: MeanVarianceOptimizer(mode="risk_aversion", risk_aversion=3.0),
    RiskParityOptimizer,
    MinCVaROptimizer,
]


def _optimize(make_optimizer, returns, **kwargs):
    constraints = AllocationConstraints.from_allocation_string(ALLOCATION, **kwargs)
    result = make_optimizer().optimize(
        returns[list(ASSET_CLASSES)], constraints, ASSET_CLASSES
    )
    assert result.success, result.message
    valid, violations = constraints.validate_weights(result.weights, ASSET_CLASSES)
    assert valid, violations
    return result.weights


def _held(weights):
    return {t: w for t, w in weights.items() if w > 0}


@pytest.mark.parametrize("make_optimizer", OPTIMIZERS)
def test_default_caps_every_position_at_a_quarter(make_optimizer, returns):
    weights = _optimize(make_optimizer, returns)

    assert max(weights.values()) <= 0.25 + 1e-6
    assert sum(weights.values()) == pytest.approx(1.0)


@pytest.mark.parametrize("make_optimizer", OPTIMIZERS)
def test_max_positions(make_optimizer, returns):
    weights = _optimize(make_optimizer, returns, max_positions=5, max_weight=0.4)

    assert len(_held(weights)) <= 5


@pytest.mark.parametrize("make_optimizer", OPTIMIZERS)
def test_min_positions(make_optimizer, returns):
    weights = _optimize(make_optimizer, returns, min_positions=7, max_weight=0.6)

    assert len(_held(weights)) >= 7


@pytest.mark.parametrize("make_optimizer", OPTIMIZERS)
def test_held_positions_meet_the_minimum_weight(make_optimizer, returns):
    weights = _optimize(make_optimizer, returns, min_weight=0.08)

    assert all(w >= 0.08 - 1e-6 for w in _held(weights).values())


@pytest.mark.parametrize("make_optimizer", OPTIMIZERS)
def test_required_and_excluded_tickers(make_optimizer, returns):
    weights = _optimize(
        make_optimizer,
        returns,
        required_tickers={"EQ2", "GOLD"},
        excluded_tickers={"EQ3"},
    )

    assert weights["EQ2"] >= 0.01 - 1e-6
    assert weights["GOLD"] >= 0.01 - 1e-6
    assert "EQ3" not in weights


def test_cap_too_tight_for_an_asset_class_is_explained(returns):
    constraints = AllocationConstraints.from_allocation_string(
        ALLOCATION, max_weight=0.05
    )

    result = MeanVarianceOptimizer().optimize(
        returns[list(ASSET_CLASSES)], constraints, ASSET_CLASSES
    )

    assert not result.success
    assert "cannot add up to 100%" in result.message


def test_missing_required_ticker_is_explained(returns):
    constraints = AllocationConstraints.from_allocation_string(
        ALLOCATION, required_tickers={"NOPE"}
    )

    result = MeanVarianceOptimizer().optimize(
        returns[list(ASSET_CLASSES)], constraints, ASSET_CLASSES
    )

    assert not result.success
    assert "NOPE" in result.message


def test_conflicting_settings_are_rejected():
    with pytest.raises(ValueError):
        AllocationConstraints(required_tickers={"A"}, excluded_tickers={"A"})
    with pytest.raises(ValueError):
        AllocationConstraints(min_positions=5, max_positions=3)
