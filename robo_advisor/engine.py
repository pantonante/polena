"""Rebalancing engine - orchestrates the full portfolio rebalancing workflow."""

from dataclasses import dataclass, field, replace
from typing import Any

import pandas as pd

from robo_advisor.analytics.overlap import find_redundant_tickers
from robo_advisor.analytics.returns import ReturnsCalculator
from robo_advisor.analytics.risk_metrics import RiskMetrics
from robo_advisor.backtest import BacktestResult, WalkForwardBacktest
from robo_advisor.costs.transaction import (
    TradeCost,
    TradeOrder,
    TransactionCostModel,
)
from robo_advisor.data.fetcher import DataFetcher
from robo_advisor.data.history import select_estimation_window
from robo_advisor.models.constraints import AllocationConstraints, Sleeve
from robo_advisor.models.etf_universe import ETF, ETFUniverse
from robo_advisor.models.portfolio import Portfolio
from robo_advisor.optimization.base import (
    BaseOptimizer,
    OptimizationResult,
    TradingFrictions,
)
from robo_advisor.optimization.mean_variance import MeanVarianceOptimizer
from robo_advisor.optimization.min_cvar import MinCVaROptimizer
from robo_advisor.optimization.risk_parity import RiskParityOptimizer


@dataclass
class RebalancingResult:
    """Complete result of rebalancing analysis.

    Attributes:
        current_weights: Current portfolio weights.
        target_weights: Optimized target weights.
        trades: List of trades to execute.
        trade_costs: Breakdown of costs per trade.
        total_transaction_cost: Total cost of all trades.
        current_metrics: Risk metrics of current portfolio.
        projected_metrics: Expected risk metrics after rebalancing.
        current_expense_ratio: Weighted expense ratio of current portfolio.
        projected_expense_ratio: Weighted expense ratio after rebalancing.
        optimization_result: Full optimization result.
        drift: Largest gap between the invested holdings' asset class mix
            and the target mix. Cash is excluded.
        should_rebalance: Whether rebalancing is recommended.
        portfolio_value: Total portfolio value.
        residual_cash: Cash left after the proposed trades and their costs.
        estimation_start: First date of the return history used.
        estimation_end: Last date of the return history used.
        estimation_days: Number of daily observations used.
        excluded_tickers: Tickers left out of the optimization, with the reason.
        realized_gains: Net capital gains realized by the proposed sales.
        estimated_tax: Tax on those gains at the configured rate.
        backtest: Out-of-sample walk-forward backtest, if it was run.
        rebalance_threshold: Drift at which rebalancing is triggered.
        idle_cash_weight: Share of the portfolio currently in cash.
        cash_threshold: Cash share at which investing it is triggered.
        rebalance_reasons: What triggered the recommendation to trade.
        sleeves: Per sleeve: its bounds and its current and target weight.
            Current weights are shares of the invested holdings (cash left
            out), like drift; target weights are shares of the portfolio.
    """

    current_weights: dict[str, float]
    target_weights: dict[str, float]
    trades: list[TradeOrder]
    trade_costs: list[TradeCost]
    total_transaction_cost: float
    current_metrics: dict[str, float]
    projected_metrics: dict[str, float]
    current_expense_ratio: float
    projected_expense_ratio: float
    optimization_result: OptimizationResult
    drift: float
    should_rebalance: bool
    portfolio_value: float
    residual_cash: float = 0.0
    current_allocation_by_class: dict[str, float] = field(default_factory=dict)
    target_allocation_by_class: dict[str, float] = field(default_factory=dict)
    estimation_start: str | None = None
    estimation_end: str | None = None
    estimation_days: int = 0
    excluded_tickers: dict[str, str] = field(default_factory=dict)
    realized_gains: float = 0.0
    estimated_tax: float = 0.0
    backtest: BacktestResult | None = None
    rebalance_threshold: float = 0.0
    idle_cash_weight: float = 0.0
    cash_threshold: float = 0.0
    rebalance_reasons: list[str] = field(default_factory=list)
    sleeves: list[dict[str, Any]] = field(default_factory=list)


# A sleeve this far outside its bounds is a reason to trade. Smaller misses
# are price noise and not worth the cost of a session.
SLEEVE_SLACK = 0.005


class RebalancingEngine:
    """Orchestrates the complete portfolio rebalancing workflow.

    Responsibilities:
    1. Load portfolio and ETF universe
    2. Fetch market data
    3. Run optimization
    4. Calculate required trades
    5. Estimate transaction costs
    6. Apply rebalancing threshold
    """

    def __init__(
        self,
        lookback_years: int = 3,
        risk_free_rate: float = 0.05,
        rebalance_threshold: float = 0.05,
        cash_threshold: float = 0.02,
        commission_per_trade: float = 0.0,
        spread_bps: float = 5.0,
        min_trade_value: float = 100.0,
        cvar_confidence: float = 0.95,
        min_history_days: int = 252,
        return_estimator: str = "shrunk",
        shrink_covariance: bool = True,
        prior_sharpe: float = 0.3,
        prior_years: float = 10.0,
        max_correlation: float = 0.95,
        tax_rate: float = 0.0,
        cost_horizon_years: float = 1.0,
        sell_outside_universe: bool = False,
        run_backtest: bool = True,
        backtest_train_days: int = 252,
        backtest_rebalance_days: int = 63,
    ) -> None:
        """Initialize RebalancingEngine.

        Args:
            lookback_years: Years of historical data for analysis.
            risk_free_rate: Annual risk-free rate.
            rebalance_threshold: Minimum drift to trigger rebalancing.
            cash_threshold: Minimum share of uninvested cash that triggers
                investing it.
            commission_per_trade: Fixed commission per trade.
            spread_bps: Bid-ask spread in basis points.
            min_trade_value: Minimum trade size.
            cvar_confidence: Confidence level for CVaR.
            min_history_days: Minimum days of history a ticker needs to be
                included in the optimization.
            return_estimator: 'shrunk' or 'historical' expected returns.
            shrink_covariance: Whether to shrink the covariance estimate.
            prior_sharpe: Annual Sharpe ratio assumed by the return prior.
            prior_years: Years of data the return prior is worth.
            max_correlation: ETFs correlated above this with a preferred ETF
                are treated as duplicates and left out (1.0 disables this).
            tax_rate: Tax rate on realized capital gains. Selling a holding
                with a gain is treated as costing this share of the gain.
            cost_horizon_years: Years over which a one-off trading cost is
                spread when weighed against annual expected return.
            sell_outside_universe: Sell holdings that are not in the ETF
                universe. Otherwise they may be kept or reduced, never
                added to, and are sold only when that is worth its cost.
            run_backtest: Whether to run the walk-forward backtest.
            backtest_train_days: History required before the first backtest
                optimization.
            backtest_rebalance_days: Trading days between backtest rebalances.
        """
        self.lookback_years = lookback_years
        self.risk_free_rate = risk_free_rate
        self.rebalance_threshold = rebalance_threshold
        self.cash_threshold = cash_threshold
        self.cvar_confidence = cvar_confidence
        self.min_history_days = min_history_days
        self.max_correlation = max_correlation
        self.tax_rate = tax_rate
        self.cost_horizon_years = cost_horizon_years
        self.sell_outside_universe = sell_outside_universe
        self.run_backtest = run_backtest
        self.backtest_train_days = backtest_train_days
        self.backtest_rebalance_days = backtest_rebalance_days
        self.estimator_params = {
            "return_estimator": return_estimator,
            "shrink_covariance": shrink_covariance,
            "prior_sharpe": prior_sharpe,
            "prior_years": prior_years,
        }

        self.data_fetcher = DataFetcher(
            lookback_years=lookback_years,
            benchmark_ticker="SPY",
        )

        self.cost_model = TransactionCostModel(
            commission_per_trade=commission_per_trade,
            spread_bps=spread_bps,
            min_trade_value=min_trade_value,
        )

        self.risk_metrics = RiskMetrics(
            risk_free_rate=risk_free_rate,
            cvar_confidence=cvar_confidence,
        )

        self.returns_calc = ReturnsCalculator()

    def create_optimizer(
        self,
        method: str,
        **kwargs: Any,
    ) -> BaseOptimizer:
        """Create an optimizer based on method name.

        Args:
            method: Optimization method ('mean_variance', 'risk_parity', 'min_cvar').
            **kwargs: Additional parameters for the optimizer.

        Returns:
            Configured optimizer instance.
        """
        if method == "mean_variance":
            return MeanVarianceOptimizer(
                risk_free_rate=self.risk_free_rate,
                risk_aversion=kwargs.get("risk_aversion", 1.0),
                mode=kwargs.get("mode", "max_sharpe"),
                **self.estimator_params,
            )
        elif method == "risk_parity":
            return RiskParityOptimizer(
                risk_free_rate=self.risk_free_rate,
                target_volatility=kwargs.get("target_volatility"),
                **self.estimator_params,
            )
        elif method == "min_cvar":
            return MinCVaROptimizer(
                risk_free_rate=self.risk_free_rate,
                confidence_level=kwargs.get("confidence_level", self.cvar_confidence),
                min_expected_return=kwargs.get("min_expected_return", 0.0),
                min_tail_observations=kwargs.get("min_tail_observations", 20),
                **self.estimator_params,
            )
        else:
            raise ValueError(f"Unknown optimization method: {method}")

    @staticmethod
    def _ticker_preference(
        tickers: list[str],
        constraints: AllocationConstraints,
        current_weights: dict[str, float],
        etf_universe: ETFUniverse,
    ) -> list[str]:
        """Order tickers by which to keep when two are near-duplicates.

        Required tickers come first, then ETFs chosen for a sleeve, then
        current holdings (largest first, to avoid needless trades), then
        cheaper and more liquid funds.
        """
        expense_ratios = etf_universe.get_expense_ratios()
        volumes = {e.ticker: e.avg_daily_volume for e in etf_universe.etfs}
        in_sleeve = {t for sleeve in constraints.sleeves for t in sleeve.tickers}

        def sort_key(ticker: str) -> tuple:
            return (
                ticker not in constraints.required_tickers,
                ticker not in in_sleeve,
                -current_weights.get(ticker, 0.0),
                expense_ratios.get(ticker, 0.0),
                -volumes.get(ticker, 0),
            )

        return sorted(tickers, key=sort_key)

    def _trading_frictions(
        self,
        portfolio: Portfolio,
        current_weights: dict[str, float],
        current_prices: dict[str, float],
        locked_weights: dict[str, float],
        investable: float,
    ) -> TradingFrictions:
        """Describe the current portfolio and what trading away from it costs.

        Buying or selling costs the spread. Selling a holding that has gained
        also costs the tax on the gain, as a fraction of the amount sold.
        Weights are expressed as shares of the part of the portfolio the
        optimizer may trade.
        """
        spread = self.cost_model.spread_bps / 10000
        sell_cost: dict[str, float] = {}
        for holding in portfolio.holdings:
            price = current_prices.get(holding.ticker, 0.0)
            gain_fraction = (
                max(0.0, 1.0 - holding.cost_basis_per_share / price) if price > 0 else 0.0
            )
            sell_cost[holding.ticker] = spread + self.tax_rate * gain_fraction

        return TradingFrictions(
            current_weights={
                t: w / investable
                for t, w in current_weights.items()
                if t != "_CASH" and t not in locked_weights
            },
            sell_cost=sell_cost,
            default_cost=spread,
            horizon_years=self.cost_horizon_years,
        )

    def calculate_drift(
        self,
        current_allocation: dict[str, float],
        target_allocation: dict[str, float],
    ) -> float:
        """Calculate maximum drift from target allocation.

        Args:
            current_allocation: Current allocation by asset class.
            target_allocation: Target allocation by asset class.

        Returns:
            Largest absolute gap between current and target, over the asset
            classes that have a target.
        """
        return max(
            (
                abs(current_allocation.get(asset_class, 0.0) - target)
                for asset_class, target in target_allocation.items()
            ),
            default=0.0,
        )

    @staticmethod
    def _invested_allocation(
        current_weights: dict[str, float],
        ticker_to_asset_class: dict[str, str],
    ) -> dict[str, float]:
        """Allocation by asset class of the invested part of the portfolio.

        Cash is left out and the rest is scaled to 100%. Drift is about the
        mix of what is invested; cash waiting to be invested is a separate
        reason to trade and would otherwise swamp it.
        """
        invested = {
            t: w for t, w in current_weights.items() if t != "_CASH" and w > 0
        }
        total = sum(invested.values())
        allocation: dict[str, float] = {}
        if total <= 0:
            return allocation
        for ticker, weight in invested.items():
            asset_class = ticker_to_asset_class.get(ticker, "unknown")
            allocation[asset_class] = allocation.get(asset_class, 0.0) + weight / total
        return allocation

    def run(
        self,
        portfolio: Portfolio,
        etf_universe: ETFUniverse,
        constraints: AllocationConstraints,
        optimizer_method: str = "mean_variance",
        optimizer_params: dict[str, Any] | None = None,
    ) -> RebalancingResult:
        """Run the complete rebalancing analysis.

        Args:
            portfolio: Current portfolio.
            etf_universe: Available ETFs.
            constraints: Allocation constraints.
            optimizer_method: Optimization method to use.
            optimizer_params: Additional parameters for optimizer.

        Returns:
            Complete RebalancingResult.
        """
        optimizer_params = optimizer_params or {}

        # Get all tickers (from portfolio and universe)
        portfolio_tickers = portfolio.get_tickers()
        universe_tickers = etf_universe.get_tickers()
        all_tickers = list(set(portfolio_tickers + universe_tickers))

        # Holdings outside the universe still need an asset class, an expense
        # ratio and a return history, or the current portfolio cannot be
        # measured and compared with the proposed one.
        outside_universe = [t for t in portfolio_tickers if t not in universe_tickers]
        known_etfs = ETFUniverse(
            etfs=etf_universe.etfs + [ETF(ticker=t) for t in outside_universe]
        )

        # Fetch ETF info (needed for asset class inference from yfinance categories)
        print("Fetching ETF metadata...")
        known_etfs.fetch_all_info()

        # Fetch current prices
        print("Fetching current prices...")
        current_prices = self.data_fetcher.get_current_prices(all_tickers)

        # Calculate portfolio value
        portfolio_value = portfolio.total_market_value(current_prices)

        # Get current weights
        current_weights = portfolio.get_weights(current_prices)

        # Get ticker to asset class mapping (must be after fetch_all_info for correct categories)
        ticker_to_ac = known_etfs.get_ticker_to_asset_class()

        # Current allocation by asset class
        current_allocation = portfolio.get_allocation_by_asset_class(
            current_prices, ticker_to_ac
        )

        # Set up volume data for cost model
        volumes = {e.ticker: e.avg_daily_volume for e in known_etfs.etfs}
        self.cost_model.set_volumes(volumes)

        # Current holdings stay candidates for the new portfolio even when
        # they are not in the universe, so they are sold only if that is
        # worth its cost rather than by default.
        if self.sell_outside_universe:
            candidates = list(universe_tickers)
        else:
            candidates = universe_tickers + outside_universe
        not_candidates = [t for t in outside_universe if t not in candidates]

        # Fetch historical returns
        print("Fetching historical data...")
        raw_returns = self.data_fetcher.get_returns(
            universe_tickers + outside_universe, include_benchmark=True
        )

        # Drop tickers with too little history rather than letting the
        # youngest one shorten the window for all the others.
        benchmark_ticker = self.data_fetcher.benchmark_ticker
        window = select_estimation_window(
            raw_returns.drop(columns=not_candidates, errors="ignore"),
            min_history_days=self.min_history_days,
            always_keep=[benchmark_ticker],
        )
        returns = window.returns
        excluded_tickers = {
            t: reason for t, reason in window.excluded.items() if t != benchmark_ticker
        }
        for ticker, reason in excluded_tickers.items():
            print(f"Warning: excluding {ticker} from optimization ({reason})")

        optimizable_tickers = [t for t in candidates if t in returns.columns]
        if not optimizable_tickers or window.n_days < 2:
            raise ValueError(
                "No ETF in the universe has enough price history to optimize. "
                "Lower --min-history-days or check the tickers."
            )

        # Keep one ETF from each group of near-duplicates. Holdings are never
        # dropped this way: consolidating them is the optimizer's decision.
        held = {t for t in portfolio_tickers if current_weights.get(t, 0.0) > 0}
        redundant = find_redundant_tickers(
            returns[optimizable_tickers],
            max_correlation=self.max_correlation,
            priority=self._ticker_preference(
                optimizable_tickers, constraints, current_weights, known_etfs
            ),
            protected=held | constraints.required_tickers,
        )
        # A sleeve ETF is dropped only for a duplicate in the same sleeves.
        # Two sleeves may hold correlated ETFs on purpose (an equal-weight
        # fund next to a cap-weighted core), and swapping one for a fund
        # outside its sleeve would empty the sleeve.
        sleeves_of = {
            t: {s.name for s in constraints.sleeves if t in s.tickers}
            for t in optimizable_tickers
        }
        redundant = {
            t: (kept, correlation)
            for t, (kept, correlation) in redundant.items()
            if sleeves_of[t] <= sleeves_of.get(kept, set())
        }
        for ticker, (kept, correlation) in redundant.items():
            excluded_tickers[ticker] = (
                f"{correlation:.2f} correlated with {kept}, which is kept"
            )
            print(f"Warning: excluding {ticker} ({excluded_tickers[ticker]})")
        optimizable_tickers = [t for t in optimizable_tickers if t not in redundant]

        # A duplicate that was dropped must not keep limiting the history of
        # the tickers that remain.
        if redundant:
            window = select_estimation_window(
                raw_returns[
                    [
                        t
                        for t in dict.fromkeys(optimizable_tickers + [benchmark_ticker])
                        if t in raw_returns.columns
                    ]
                ],
                min_history_days=self.min_history_days,
                always_keep=[benchmark_ticker],
            )
            returns = window.returns
        print(
            f"Using {window.n_days} trading days "
            f"({window.start:%Y-%m-%d} to {window.end:%Y-%m-%d}) "
            f"for {len(optimizable_tickers)} ETFs"
        )

        # A holding that cannot be optimized (too little history) is left
        # untouched rather than sold; the rest of the portfolio is optimized
        # around it.
        locked_weights = {
            t: current_weights[t]
            for t in sorted(held)
            if t in candidates and t not in optimizable_tickers
        }
        for ticker in locked_weights:
            reason = excluded_tickers.get(ticker, "cannot be optimized")
            excluded_tickers[ticker] = f"{reason}; current position kept as is"
            print(f"Warning: keeping {ticker} unchanged ({reason})")
        investable = 1.0 - sum(locked_weights.values())
        if investable <= 1e-6:
            raise ValueError(
                "Every holding lacks the history needed to optimize and there "
                "is no cash to invest. Lower --min-history-days."
            )

        # Get benchmark returns
        benchmark_returns = (
            returns[benchmark_ticker] if benchmark_ticker in returns.columns else None
        )

        # Returns for measuring portfolios: the estimation window plus any
        # holding that is not part of it.
        metric_returns = returns.copy()
        for ticker in sorted(held - set(returns.columns)):
            if ticker in raw_returns.columns:
                history = raw_returns[ticker].reindex(returns.index)
            else:
                history = pd.Series(float("nan"), index=returns.index)
            missing = int(history.isna().sum())
            if missing:
                print(
                    f"Warning: {ticker} has no returns on {missing} of "
                    f"{len(history)} days; treated as flat on those days"
                )
            metric_returns[ticker] = history.fillna(0.0)

        # Calculate current portfolio returns (cash earns the risk-free rate)
        current_portfolio_returns = self.returns_calc.calculate_portfolio_returns(
            metric_returns, current_weights, cash_rate=self.risk_free_rate
        )

        # Calculate current risk metrics
        current_metrics = self.risk_metrics.calculate_all(
            current_portfolio_returns, benchmark_returns
        )

        # A holding outside the universe that moves almost exactly like an
        # ETF of a sleeve is the same position in another fund (GLD next to
        # GLDM), so it counts toward that sleeve's limits.
        if not self.sell_outside_universe and constraints.sleeves:
            constraints = replace(
                constraints,
                sleeves=self._absorb_twins(
                    constraints.sleeves,
                    returns[optimizable_tickers],
                    [t for t in outside_universe if t in optimizable_tickers],
                ),
            )

        # A holding outside the universe may be kept or reduced, never added
        # to: nobody chose it for this portfolio. Its cap is its current
        # weight, in the share of the portfolio the optimizer allocates.
        if not self.sell_outside_universe:
            caps = {
                t: min(1.0, current_weights.get(t, 0.0) / investable)
                for t in outside_universe
                if t in optimizable_tickers
            }
            if caps:
                constraints = replace(
                    constraints, max_weights={**constraints.max_weights, **caps}
                )

        # Run optimization
        print(f"Running {optimizer_method} optimization...")
        optimizer = self.create_optimizer(optimizer_method, **optimizer_params)
        optimization_result = optimizer.optimize(
            returns[optimizable_tickers],
            constraints,
            ticker_to_ac,
            frictions=self._trading_frictions(
                portfolio, current_weights, current_prices, locked_weights, investable
            ),
        )

        # The metrics above and below describe the same days the optimizer
        # was fitted on. The backtest is the out-of-sample check.
        backtest = None
        if self.run_backtest:
            print("Running walk-forward backtest...")
            backtest = WalkForwardBacktest(
                optimizer=self.create_optimizer(optimizer_method, **optimizer_params),
                risk_metrics=self.risk_metrics,
                train_days=self.backtest_train_days,
                rebalance_days=self.backtest_rebalance_days,
                cost_rate=self.cost_model.spread_bps / 10000,
            ).run(
                returns[optimizable_tickers],
                constraints,
                ticker_to_ac,
                benchmark_returns,
            )

        optimization_failed = not optimization_result.success
        capped = [t for t in outside_universe if t in constraints.max_weights]
        if optimization_failed and any(t in optimization_result.message for t in capped):
            optimization_result.message += (
                " Holdings outside the ETF list may be kept or reduced but not "
                "added to; add them to the list to let the optimizer buy more."
            )
        if optimization_failed:
            # Without a solution there is nothing to trade towards. Keep the
            # current holdings as the target so no orders are generated.
            print(f"Warning: {optimization_result.message}")
            print("No trades will be recommended.")
            target_weights = {
                t: w for t, w in current_weights.items() if t != "_CASH" and w > 0
            }
        else:
            # The optimizer allocated the part of the portfolio it may trade.
            target_weights = {
                t: w * investable for t, w in optimization_result.weights.items()
            }
            target_weights.update(locked_weights)

        # Calculate target allocation by asset class
        target_allocation: dict[str, float] = {}
        for ticker, weight in target_weights.items():
            if weight > 0:
                ac = ticker_to_ac.get(ticker, "unknown")
                target_allocation[ac] = target_allocation.get(ac, 0.0) + weight
        target_cash = 1.0 - sum(target_weights.values())
        if target_cash > 1e-6:
            target_allocation["cash"] = target_cash

        # Drift of the invested holdings from the target mix
        invested_allocation = self._invested_allocation(current_weights, ticker_to_ac)
        drift = (
            self.calculate_drift(invested_allocation, constraints.asset_class_targets)
            if invested_allocation
            else 0.0
        )
        idle_cash_weight = current_weights.get("_CASH", 0.0)

        if optimization_failed:
            projected_metrics = dict(current_metrics)
            trades: list[TradeOrder] = []
            residual_cash = portfolio.cash
        else:
            # Calculate projected portfolio returns
            projected_portfolio_returns = (
                self.returns_calc.calculate_portfolio_returns(
                    metric_returns, target_weights, cash_rate=self.risk_free_rate
                )
            )

            # Calculate projected risk metrics
            projected_metrics = self.risk_metrics.calculate_all(
                projected_portfolio_returns, benchmark_returns
            )

            # Whole-share trades, sized to the cash actually available and
            # with trades below the minimum size already left out.
            trades, residual_cash = self.cost_model.calculate_rebalancing_trades(
                {h.ticker: h.shares for h in portfolio.holdings},
                target_weights,
                portfolio_value,
                current_prices,
                portfolio.cash,
            )

        # Calculate costs
        trade_costs, total_cost = self.cost_model.calculate_total_costs(trades)

        # Should we rebalance? Either the invested mix has drifted or there
        # is cash to put to work, and in both cases only if the optimizer
        # found trades worth making.
        rebalance_reasons: list[str] = []
        if drift >= self.rebalance_threshold:
            rebalance_reasons.append(
                f"Invested holdings have drifted {drift:.1%} from the target "
                f"allocation (threshold {self.rebalance_threshold:.1%})."
            )
        if idle_cash_weight >= self.cash_threshold:
            rebalance_reasons.append(
                f"{idle_cash_weight:.1%} of the portfolio is uninvested cash "
                f"(threshold {self.cash_threshold:.1%})."
            )
        sleeves = self._sleeve_report(constraints, invested_allocation, current_weights, target_weights)
        for sleeve in sleeves:
            if sleeve["current"] is None:
                continue
            if sleeve["current"] < sleeve["min"] - SLEEVE_SLACK:
                rebalance_reasons.append(
                    f"Sleeve {sleeve['name']} is at {sleeve['current']:.1%} of the "
                    f"invested holdings, below its {sleeve['min']:.1%} minimum."
                )
            elif sleeve["current"] > sleeve["max"] + SLEEVE_SLACK:
                rebalance_reasons.append(
                    f"Sleeve {sleeve['name']} is at {sleeve['current']:.1%} of the "
                    f"invested holdings, above its {sleeve['max']:.1%} maximum."
                )
        should_rebalance = (
            bool(rebalance_reasons) and bool(trades) and not optimization_failed
        )

        # Gains realized by the proposed sales, and the tax they would incur
        realized_gains = 0.0
        for trade in trades:
            holding = portfolio.get_holding(trade.ticker)
            if trade.is_sell and holding is not None:
                realized_gains += abs(trade.shares) * (
                    trade.price - holding.cost_basis_per_share
                )
        estimated_tax = self.tax_rate * max(0.0, realized_gains)

        # Calculate expense ratios
        current_expense_ratio = known_etfs.weighted_expense_ratio(current_weights)
        projected_expense_ratio = known_etfs.weighted_expense_ratio(target_weights)

        return RebalancingResult(
            current_weights=current_weights,
            target_weights=target_weights,
            trades=trades,
            trade_costs=trade_costs,
            total_transaction_cost=total_cost,
            current_metrics=current_metrics,
            projected_metrics=projected_metrics,
            current_expense_ratio=current_expense_ratio,
            projected_expense_ratio=projected_expense_ratio,
            optimization_result=optimization_result,
            drift=drift,
            should_rebalance=should_rebalance,
            portfolio_value=portfolio_value,
            residual_cash=residual_cash,
            current_allocation_by_class=current_allocation,
            target_allocation_by_class=target_allocation,
            estimation_start=f"{window.start:%Y-%m-%d}",
            estimation_end=f"{window.end:%Y-%m-%d}",
            estimation_days=window.n_days,
            excluded_tickers=excluded_tickers,
            realized_gains=realized_gains,
            estimated_tax=estimated_tax,
            backtest=backtest,
            rebalance_threshold=self.rebalance_threshold,
            idle_cash_weight=idle_cash_weight,
            cash_threshold=self.cash_threshold,
            rebalance_reasons=rebalance_reasons,
            sleeves=sleeves,
        )

    def _absorb_twins(
        self, sleeves: list[Sleeve], returns: pd.DataFrame, outside: list[str]
    ) -> list[Sleeve]:
        """Sleeves widened by the outside holdings that copy one of their ETFs.

        A holding joins every sleeve holding an ETF whose daily returns it
        follows above ``max_correlation``.
        """
        if not outside:
            return sleeves
        correlation = returns.corr()
        widened = []
        for sleeve in sleeves:
            members = [t for t in sleeve.tickers if t in correlation.columns and t not in outside]
            joined = {}
            for ticker in outside:
                if ticker in sleeve.tickers or not members:
                    continue
                twin = max(members, key=lambda m: correlation.loc[ticker, m])
                value = float(correlation.loc[ticker, twin])
                if value > self.max_correlation:
                    joined[ticker] = (twin, value)
            for ticker, (twin, value) in joined.items():
                print(
                    f"Warning: counting {ticker} in {sleeve.name} "
                    f"({value:.2f} correlated with {twin}): it is the same "
                    "position in another fund"
                )
            widened.append(
                replace(sleeve, tickers=sleeve.tickers | set(joined)) if joined else sleeve
            )
        return widened

    @staticmethod
    def _sleeve_report(
        constraints: AllocationConstraints,
        invested_allocation: dict[str, float],
        current_weights: dict[str, float],
        target_weights: dict[str, float],
    ) -> list[dict[str, Any]]:
        """Bounds and current and target weight of every sleeve.

        The current weight is measured on the invested holdings, like drift,
        so cash waiting to be invested does not count as a sleeve below its
        minimum. It is None when nothing is invested yet.
        """
        invested = {t: w for t, w in current_weights.items() if t != "_CASH" and w > 0}
        total = sum(invested.values())
        report = []
        for sleeve in constraints.sleeves:
            current = (
                sleeve.weight({t: w / total for t, w in invested.items()})
                if invested_allocation and total > 0
                else None
            )
            report.append(
                {
                    "name": sleeve.name,
                    "tickers": sorted(sleeve.tickers),
                    "min": sleeve.min_weight,
                    "max": sleeve.max_weight,
                    "current": current,
                    "target": sleeve.weight(target_weights),
                }
            )
        return report


