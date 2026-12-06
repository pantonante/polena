"""When the tool recommends trading."""

import pytest

from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.models.portfolio import Holding, Portfolio
from robo_advisor.report import ReportGenerator

from conftest import PRICES, make_engine, make_universe

CONSTRAINTS = AllocationConstraints.from_allocation_string("equity:0.8,bond:0.2")


def _run(portfolio, **engine_kwargs):
    engine = make_engine(run_backtest=False, **engine_kwargs)
    return engine.run(portfolio, make_universe(), CONSTRAINTS)


def _on_target_holdings(scale: int = 1) -> list[Holding]:
    """Roughly 80% equity / 20% bond, spread within the 25% cap."""
    shares = {"EQ1": 20, "EQ2": 8, "EQ3": 50, "EQ4": 27, "BD1": 14, "BD2": 22}
    return [Holding(t, n * scale, PRICES[t]) for t, n in shares.items()]


def test_cash_alone_does_not_count_as_drift():
    result = _run(Portfolio(holdings=_on_target_holdings(), cash=40_000.0))

    assert result.drift < 0.01
    assert result.idle_cash_weight > 0.7
    assert result.should_rebalance
    assert len(result.rebalance_reasons) == 1
    assert "uninvested cash" in result.rebalance_reasons[0]


def test_on_target_portfolio_with_little_cash_is_held():
    # Trading costs high enough that reshuffling within classes is not worth it.
    result = _run(
        Portfolio(holdings=_on_target_holdings(), cash=50.0), spread_bps=300
    )

    assert result.drift < 0.01
    assert result.idle_cash_weight < 0.02
    assert result.rebalance_reasons == []
    assert not result.should_rebalance
    assert "HOLD" in ReportGenerator().generate(result, "markdown")


def test_drifted_mix_triggers_rebalancing():
    holdings = [Holding("EQ1", 100, PRICES["EQ1"]), Holding("BD1", 5, PRICES["BD1"])]

    result = _run(Portfolio(holdings=holdings, cash=0.0))

    assert result.drift == pytest.approx(10_000 / 10_350 - 0.8)
    assert result.should_rebalance
    assert "drifted" in result.rebalance_reasons[0]


def test_all_cash_portfolio_has_no_drift_but_is_invested():
    result = _run(Portfolio(cash=10_000.0))

    assert result.drift == 0.0
    assert result.should_rebalance
    assert "uninvested cash" in result.rebalance_reasons[0]


def test_no_recommendation_to_trade_without_trades():
    # Drifted, but every trade is below the minimum size.
    holdings = [Holding("EQ1", 100, PRICES["EQ1"]), Holding("BD1", 5, PRICES["BD1"])]

    result = _run(Portfolio(holdings=holdings), min_trade_value=1e9)

    assert result.trades == []
    assert result.rebalance_reasons
    assert not result.should_rebalance
    assert "nothing to do" in ReportGenerator().generate(result, "markdown")
