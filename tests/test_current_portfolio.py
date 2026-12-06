"""The current portfolio is measured properly, including outside holdings."""

import pytest

from robo_advisor.analytics.returns import ReturnsCalculator
from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.models.etf_universe import ETF
from robo_advisor.models.portfolio import Holding, Portfolio

from conftest import ASSET_CLASSES, make_engine, make_returns, make_universe

CONSTRAINTS = AllocationConstraints.from_allocation_string("equity:0.8,bond:0.2")


def test_cash_is_not_scaled_away():
    returns = make_returns()
    calc = ReturnsCalculator()

    half = calc.calculate_portfolio_returns(returns, {"EQ1": 0.5, "_CASH": 0.5})
    full = calc.calculate_portfolio_returns(returns, {"EQ1": 1.0})

    assert half.std() == pytest.approx(full.std() / 2)


def test_cash_earns_the_cash_rate():
    returns = make_returns()

    cash_only = ReturnsCalculator().calculate_portfolio_returns(
        returns, {"_CASH": 1.0}, cash_rate=0.05
    )

    assert (1 + cash_only).prod() ** (252 / len(cash_only)) - 1 == pytest.approx(0.05)


def test_holding_outside_the_universe_is_classified_and_measured(monkeypatch):
    def fake_fetch_info(self):
        if self.ticker == "GOLD":
            self.asset_class = "commodity"
        self._info_fetched = True

    monkeypatch.setattr(ETF, "fetch_info", fake_fetch_info)

    # GOLD is held but is not in the universe the user wants to buy from.
    universe = make_universe({t: c for t, c in ASSET_CLASSES.items() if t != "GOLD"})
    portfolio = Portfolio(holdings=[Holding("GOLD", 30, 150.0)], cash=4300.0)

    result = make_engine().run(portfolio, universe, CONSTRAINTS)

    assert "unknown" not in result.current_allocation_by_class
    assert result.current_allocation_by_class["commodity"] == pytest.approx(0.57)
    assert result.current_metrics["annualized_volatility"] > 0.01
    assert result.current_metrics["sharpe_ratio"] != 0.0


def test_all_cash_portfolio_has_no_risk():
    result = make_engine().run(Portfolio(cash=10_000.0), make_universe(), CONSTRAINTS)

    assert result.current_metrics["annualized_volatility"] == pytest.approx(0.0, abs=1e-9)
    assert result.current_metrics["annualized_return"] == pytest.approx(0.05)
