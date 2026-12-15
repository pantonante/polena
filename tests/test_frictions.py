"""The optimizer starts from the current portfolio and weighs trading costs."""

import numpy as np
import pytest

from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.models.etf_universe import ETF
from robo_advisor.models.portfolio import Holding, Portfolio
from robo_advisor.optimization.base import TradingFrictions
from robo_advisor.optimization.mean_variance import MeanVarianceOptimizer
from robo_advisor.optimization.min_cvar import MinCVaROptimizer

from conftest import ASSET_CLASSES, PRICES, make_engine, make_returns, make_universe

TICKERS = list(ASSET_CLASSES)
CONSTRAINTS = AllocationConstraints.from_allocation_string("equity:0.8,bond:0.2")
# A feasible portfolio that no optimizer would pick on its own.
CURRENT = {"EQ1": 0.2, "EQ2": 0.2, "EQ4": 0.2, "EQ5": 0.2, "BD1": 0.1, "BD2": 0.1}

OPTIMIZERS = [
    MeanVarianceOptimizer,
    lambda: MeanVarianceOptimizer(mode="risk_aversion", risk_aversion=3.0),
    MinCVaROptimizer,
]


def _turnover(weights: dict[str, float]) -> float:
    return sum(abs(weights.get(t, 0.0) - CURRENT.get(t, 0.0)) for t in TICKERS)


def _optimize(make_optimizer, returns, cost: float | None):
    frictions = None
    if cost is not None:
        frictions = TradingFrictions(current_weights=CURRENT, default_cost=cost)
    result = make_optimizer().optimize(
        returns[TICKERS], CONSTRAINTS, ASSET_CLASSES, frictions=frictions
    )
    assert result.success, result.message
    return result.weights


@pytest.mark.parametrize("make_optimizer", OPTIMIZERS)
def test_higher_costs_mean_less_trading(make_optimizer, returns):
    free = _turnover(_optimize(make_optimizer, returns, cost=None))
    cheap = _turnover(_optimize(make_optimizer, returns, cost=0.0005))
    expensive = _turnover(_optimize(make_optimizer, returns, cost=0.05))

    assert free > 0.2
    assert cheap <= free + 1e-6
    assert expensive < cheap - 0.05


@pytest.mark.parametrize("make_optimizer", OPTIMIZERS)
def test_prohibitive_costs_leave_the_portfolio_alone(make_optimizer, returns):
    weights = _optimize(make_optimizer, returns, cost=5.0)

    assert _turnover(weights) < 1e-3


def test_tax_on_gains_discourages_selling_a_winner():
    # EQ2 was bought far below today's price; EQ5 at today's price.
    portfolio = Portfolio(
        holdings=[
            Holding("EQ2", 20, PRICES["EQ2"] * 0.4),
            Holding("EQ5", 10, PRICES["EQ5"]),
            Holding("BD1", 30, PRICES["BD1"]),
        ],
        cash=100.0,
    )
    constraints = AllocationConstraints.from_allocation_string(
        "equity:0.8,bond:0.2", max_weight=0.6
    )

    def eq2_target(tax_rate: float) -> float:
        result = make_engine(tax_rate=tax_rate).run(
            portfolio, make_universe(), constraints
        )
        return result.target_weights["EQ2"], result

    untaxed, _ = eq2_target(0.0)
    taxed, result = eq2_target(0.4)

    assert taxed > untaxed + 0.02
    sold = [t for t in result.trades if t.ticker == "EQ2" and t.is_sell]
    expected_gain = sum(abs(t.shares) for t in sold) * PRICES["EQ2"] * 0.6
    other_gains = result.realized_gains - expected_gain
    assert other_gains == pytest.approx(0.0, abs=1e-6)
    assert result.estimated_tax == pytest.approx(0.4 * max(0.0, result.realized_gains))


def _fake_fetch_info(self):
    if self.ticker == "GOLD":
        self.asset_class = "commodity"
    self._info_fetched = True


def test_holding_outside_universe_is_kept_unless_told_to_sell(monkeypatch):
    monkeypatch.setattr(ETF, "fetch_info", _fake_fetch_info)
    universe = make_universe({t: c for t, c in ASSET_CLASSES.items() if t != "GOLD"})
    portfolio = Portfolio(holdings=[Holding("GOLD", 5, 150.0)], cash=9050.0)

    kept = make_engine(spread_bps=50).run(portfolio, universe, CONSTRAINTS)
    sold = make_engine(spread_bps=50, sell_outside_universe=True).run(
        portfolio, universe, CONSTRAINTS
    )

    assert kept.target_weights.get("GOLD", 0.0) > 0.05
    assert sold.target_weights.get("GOLD", 0.0) == 0.0
    assert any(t.ticker == "GOLD" and t.is_sell for t in sold.trades)


@pytest.mark.parametrize("method", ["mean_variance", "risk_parity", "min_cvar"])
def test_holding_outside_universe_is_kept_or_reduced_never_added_to(monkeypatch, method):
    monkeypatch.setattr(ETF, "fetch_info", _fake_fetch_info)
    portfolio = Portfolio(holdings=[Holding("GOLD", 2, 150.0)], cash=9500.0)

    # In the universe, every optimizer wants more gold than the 3.8% held.
    chosen = make_engine(spread_bps=50).run(portfolio, make_universe(), CONSTRAINTS, optimizer_method=method)
    assert chosen.target_weights["GOLD"] > chosen.current_weights["GOLD"] + 0.01

    outside = make_universe({t: c for t, c in ASSET_CLASSES.items() if t != "GOLD"})
    result = make_engine(spread_bps=50).run(portfolio, outside, CONSTRAINTS, optimizer_method=method)
    assert result.optimization_result.success
    assert result.target_weights.get("GOLD", 0.0) <= result.current_weights["GOLD"] + 1e-6
    assert not any(t.ticker == "GOLD" and not t.is_sell for t in result.trades)


def test_a_class_only_a_capped_holding_could_fill_is_explained(monkeypatch):
    monkeypatch.setattr(ETF, "fetch_info", _fake_fetch_info)
    portfolio = Portfolio(holdings=[Holding("GOLD", 2, 150.0)], cash=9500.0)
    outside = make_universe({t: c for t, c in ASSET_CLASSES.items() if t != "GOLD"})
    constraints = AllocationConstraints.from_allocation_string("equity:0.7,bond:0.2,commodity:0.1")

    result = make_engine().run(portfolio, outside, constraints)

    message = result.optimization_result.message
    assert not result.optimization_result.success and not result.trades
    assert "(GOLD at 3.8%)" in message and "not added to" in message


def test_holding_with_too_little_history_is_left_untouched():
    returns = make_returns()
    returns.loc[returns.index[:-60], "EQ5"] = np.nan
    portfolio = Portfolio(holdings=[Holding("EQ5", 5, 400.0)], cash=7600.0)

    result = make_engine(returns).run(portfolio, make_universe(), CONSTRAINTS)

    assert result.target_weights["EQ5"] == pytest.approx(result.current_weights["EQ5"])
    assert not any(t.ticker == "EQ5" for t in result.trades)
    assert "kept as is" in result.excluded_tickers["EQ5"]
    assert sum(result.target_weights.values()) == pytest.approx(1.0)
