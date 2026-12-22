"""Walk-forward backtest: how a strategy did on data it had not seen."""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from robo_advisor.analytics.luck import edge
from robo_advisor.analytics.risk_metrics import RiskMetrics
from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.optimization.base import BaseOptimizer, TradingFrictions


@dataclass
class BacktestResult:
    """Outcome of a walk-forward backtest.

    Attributes:
        ran: False when there was too little history to test.
        message: Why the test did not run, or caveats about it.
        start: First out-of-sample date.
        end: Last out-of-sample date.
        n_days: Number of out-of-sample trading days.
        n_rebalances: Number of times the strategy was re-optimized.
        failed_rebalances: Re-optimizations that failed; the previous
            weights were kept for those periods.
        train_days: History used for the first optimization.
        rebalance_days: Trading days between re-optimizations.
        average_turnover: Average one-way turnover per rebalance.
        strategy_metrics: Out-of-sample metrics of the optimized strategy.
        baseline_metrics: Metrics of the naive mix over the same days: each
            asset class at its target, split equally among its ETFs.
        benchmark_metrics: Metrics of the benchmark over the same days.
        edge: How sure the lead over the naive mix is (see
            ``robo_advisor.analytics.luck.edge``); None with too few days.
    """

    ran: bool = False
    message: str = ""
    start: str | None = None
    end: str | None = None
    n_days: int = 0
    n_rebalances: int = 0
    failed_rebalances: int = 0
    train_days: int = 0
    rebalance_days: int = 0
    average_turnover: float = 0.0
    strategy_metrics: dict[str, float] = field(default_factory=dict)
    baseline_metrics: dict[str, float] = field(default_factory=dict)
    benchmark_metrics: dict[str, float] = field(default_factory=dict)
    edge: dict[str, float] | None = None


def naive_weights(
    tickers: list[str],
    constraints: AllocationConstraints,
    ticker_to_asset_class: dict[str, str],
) -> np.ndarray:
    """Weights of the naive mix: class targets split equally within a class.

    With no allocation targets this is an equal-weight portfolio.
    """
    weights = np.zeros(len(tickers))
    for asset_class, target in constraints.asset_class_targets.items():
        members = [
            i for i, t in enumerate(tickers) if ticker_to_asset_class.get(t) == asset_class
        ]
        if members:
            weights[members] = target / len(members)
    if weights.sum() <= 0:
        weights[:] = 1.0
    return weights / weights.sum()


def simulate_period(
    period_returns: np.ndarray,
    weights: np.ndarray,
    cash_daily_return: float = 0.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Hold a portfolio over a period without trading.

    Args:
        period_returns: Daily asset returns (days x assets).
        weights: Weights at the start; any shortfall from 1 is cash.
        cash_daily_return: Daily return on the cash part.

    Returns:
        Tuple of (daily portfolio returns, asset weights at the end).
    """
    n_days = period_returns.shape[0]
    cash_weight = max(0.0, 1.0 - float(weights.sum()))

    asset_values = np.cumprod(1.0 + period_returns, axis=0) * weights
    cash_values = cash_weight * (1.0 + cash_daily_return) ** np.arange(1, n_days + 1)
    total = asset_values.sum(axis=1) + cash_values

    previous = np.concatenate([[1.0], total[:-1]])
    return total / previous - 1.0, asset_values[-1] / total[-1]


class WalkForwardBacktest:
    """Re-optimize on past data only, then measure the following period.

    At each rebalance date the optimizer sees every return up to that date
    and nothing after it. Its weights are then held, drifting with prices,
    until the next rebalance. Stitching those holding periods together gives
    a return series the optimizer never trained on, which is compared with a
    naive mix of the same ETFs rebalanced on the same dates at the same cost.
    """

    def __init__(
        self,
        optimizer: BaseOptimizer,
        risk_metrics: RiskMetrics,
        train_days: int = 252,
        rebalance_days: int = 63,
        cost_rate: float = 0.0005,
    ) -> None:
        """Initialize the backtest.

        Args:
            optimizer: Strategy to test.
            risk_metrics: Calculator for the performance metrics.
            train_days: Minimum history before the first optimization.
            rebalance_days: Trading days between re-optimizations.
            cost_rate: Cost per unit of turnover, charged at each rebalance.
        """
        self.optimizer = optimizer
        self.risk_metrics = risk_metrics
        self.train_days = max(train_days, optimizer.min_training_days)
        self.rebalance_days = rebalance_days
        self.cost_rate = cost_rate

    def run(
        self,
        returns: pd.DataFrame,
        constraints: AllocationConstraints,
        ticker_to_asset_class: dict[str, str],
        benchmark_returns: pd.Series | None = None,
    ) -> BacktestResult:
        """Run the backtest.

        Args:
            returns: Daily returns of the candidate ETFs, no missing values.
            constraints: Allocation constraints, as used for the live run.
            ticker_to_asset_class: Mapping of ticker to asset class.
            benchmark_returns: Optional benchmark returns on the same dates.

        Returns:
            BacktestResult; ``ran`` is False if there was too little history.
        """
        n_days = len(returns)
        if n_days < self.train_days + self.rebalance_days:
            return BacktestResult(
                message=(
                    f"Not enough history to backtest: {n_days} days available, "
                    f"{self.train_days} needed to train plus "
                    f"{self.rebalance_days} to test. Raise --lookback-years, "
                    "or raise --min-history-days so that the youngest ETFs "
                    "stop limiting the history."
                ),
                train_days=self.train_days,
                rebalance_days=self.rebalance_days,
            )

        tickers = list(returns.columns)
        values = returns.to_numpy()
        cash_daily = (1 + self.risk_metrics.risk_free_rate) ** (
            1 / self.risk_metrics.trading_days_per_year
        ) - 1
        baseline_target = naive_weights(tickers, constraints, ticker_to_asset_class)

        strategy_weights: np.ndarray | None = None
        baseline_weights = np.zeros(len(tickers))
        strategy_daily: list[np.ndarray] = []
        baseline_daily: list[np.ndarray] = []
        turnovers: list[float] = []
        failed = 0

        for start in range(self.train_days, n_days, self.rebalance_days):
            history = returns.iloc[:start]
            period = values[start : start + self.rebalance_days]

            frictions = None
            if strategy_weights is not None:
                frictions = TradingFrictions(
                    current_weights=dict(zip(tickers, strategy_weights)),
                    default_cost=self.cost_rate,
                )
            result = self.optimizer.optimize(
                history, constraints, ticker_to_asset_class, frictions=frictions
            )

            previous = strategy_weights if strategy_weights is not None else np.zeros(len(tickers))
            if result.success:
                target = np.array([result.weights.get(t, 0.0) for t in tickers])
            else:
                failed += 1
                # Hold what we have; before the first success, the naive mix.
                target = previous if strategy_weights is not None else baseline_target

            turnover = float(np.abs(target - previous).sum())
            turnovers.append(turnover / 2 if strategy_weights is not None else turnover)
            daily, strategy_weights = simulate_period(period, target, cash_daily)
            daily[0] -= turnover * self.cost_rate
            strategy_daily.append(daily)

            baseline_turnover = float(np.abs(baseline_target - baseline_weights).sum())
            daily, baseline_weights = simulate_period(period, baseline_target, cash_daily)
            daily[0] -= baseline_turnover * self.cost_rate
            baseline_daily.append(daily)

        index = returns.index[self.train_days :]
        strategy = pd.Series(np.concatenate(strategy_daily), index=index)
        baseline = pd.Series(np.concatenate(baseline_daily), index=index)
        benchmark = (
            benchmark_returns.reindex(index) if benchmark_returns is not None else None
        )

        return BacktestResult(
            ran=True,
            message=(
                "The ETF list itself was chosen with today's knowledge, so "
                "this still flatters any strategy somewhat."
            ),
            start=f"{index[0]:%Y-%m-%d}",
            end=f"{index[-1]:%Y-%m-%d}",
            n_days=len(index),
            n_rebalances=len(turnovers),
            failed_rebalances=failed,
            train_days=self.train_days,
            rebalance_days=self.rebalance_days,
            average_turnover=float(np.mean(turnovers[1:])) if len(turnovers) > 1 else 0.0,
            strategy_metrics=self.risk_metrics.calculate_all(strategy, benchmark),
            baseline_metrics=self.risk_metrics.calculate_all(baseline, benchmark),
            benchmark_metrics=(
                self.risk_metrics.calculate_all(benchmark) if benchmark is not None else {}
            ),
            edge=edge(
                strategy.to_numpy(), baseline.to_numpy(), cash_daily,
                self.risk_metrics.trading_days_per_year,
            ),
        )
