"""Whole-share trades must be affordable."""

import numpy as np
import pytest

from robo_advisor.costs.transaction import TransactionCostModel
from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.models.portfolio import Holding, Portfolio

from conftest import PRICES, make_engine, make_universe


def _cash_flow(orders, model):
    spent = sum(o.shares * o.price for o in orders)
    return spent + model.calculate_total_costs(orders)[1]


def test_never_spends_more_cash_than_available():
    rng = np.random.default_rng(11)
    tickers = [t for t in PRICES if t != "SPY"]

    for _ in range(200):
        model = TransactionCostModel(
            spread_bps=float(rng.choice([0, 5, 50])),
            commission_per_trade=float(rng.choice([0, 0, 4.95])),
            min_trade_value=float(rng.choice([0, 100, 500])),
        )
        held = {
            t: float(rng.integers(0, 30))
            for t in rng.choice(tickers, size=3, replace=False)
        }
        cash = float(rng.uniform(0, 20_000))
        value = cash + sum(n * PRICES[t] for t, n in held.items())
        if value < 2_000:
            continue
        raw = rng.dirichlet(np.ones(len(tickers)))
        targets = {t: float(w) if w > 0.05 else 0.0 for t, w in zip(tickers, raw)}
        total = sum(targets.values())
        targets = {t: w / total for t, w in targets.items()}

        orders, residual = model.calculate_rebalancing_trades(
            held, targets, value, PRICES, cash
        )

        assert residual >= -1e-6
        assert residual == pytest.approx(cash - _cash_flow(orders, model))
        assert all(o.value >= model.min_trade_value for o in orders)
        for order in orders:
            assert held.get(order.ticker, 0.0) + order.shares >= -1e-9


def test_leftover_cash_is_put_to_work():
    model = TransactionCostModel(spread_bps=0, min_trade_value=0)
    targets = {"EQ1": 0.5, "EQ3": 0.5}

    orders, residual = model.calculate_rebalancing_trades(
        {}, targets, 10_000.0, PRICES, 10_000.0
    )

    assert residual < min(PRICES["EQ1"], PRICES["EQ3"])
    assert {o.ticker: o.shares for o in orders} == {"EQ1": 50.0, "EQ3": 125.0}


def test_closed_position_is_sold_in_full_including_fractions():
    model = TransactionCostModel(min_trade_value=0)

    orders, _ = model.calculate_rebalancing_trades(
        {"EQ1": 10.5}, {"BD1": 1.0}, 10.5 * PRICES["EQ1"], PRICES, 0.0
    )

    sells = {o.ticker: o.shares for o in orders if o.is_sell}
    assert sells == {"EQ1": -10.5}


def test_skipped_small_sale_does_not_fund_a_purchase():
    # Selling the 2 spare EQ3 shares ($80) is below the minimum trade, so the
    # purchase it would have funded must shrink instead of overdrawing cash.
    model = TransactionCostModel(spread_bps=0, min_trade_value=100)
    held = {"EQ3": 52.0, "EQ1": 10.0}
    value = 52 * PRICES["EQ3"] + 10 * PRICES["EQ1"] + 20.0
    targets = {"EQ3": 50 * PRICES["EQ3"] / value, "EQ1": 1 - 50 * PRICES["EQ3"] / value}

    orders, residual = model.calculate_rebalancing_trades(
        held, targets, value, PRICES, 20.0
    )

    assert orders == []
    assert residual == pytest.approx(20.0)


def test_engine_trade_list_is_affordable():
    portfolio = Portfolio(holdings=[Holding("EQ5", 3, 400.0)], cash=3_000.0)
    constraints = AllocationConstraints.from_allocation_string("equity:0.8,bond:0.2")

    result = make_engine(run_backtest=False).run(
        portfolio, make_universe(), constraints
    )

    assert result.trades
    assert result.residual_cash >= 0
    spent = sum(t.shares * t.price for t in result.trades)
    assert result.residual_cash == pytest.approx(
        portfolio.cash - spent - result.total_transaction_cost
    )
