"""Base optimizer class for portfolio optimization."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import cvxpy as cp
import numpy as np
import pandas as pd

from robo_advisor.analytics.estimators import (
    shrunk_covariance,
    shrunk_expected_returns,
)
from robo_advisor.models.constraints import AllocationConstraints

RETURN_ESTIMATORS = ("shrunk", "historical")

# Weights below this are numerical noise and are treated as zero.
WEIGHT_EPSILON = 1e-6
# Floor applied to required tickers when no minimum position weight is set.
REQUIRED_TICKER_MIN_WEIGHT = 0.01


@dataclass
class OptimizationResult:
    """Result of portfolio optimization.

    Attributes:
        weights: Dictionary mapping ticker to optimal weight. Empty when the
            optimization failed: a failed run has no portfolio to recommend.
        expected_return: Expected annual return of optimal portfolio.
        expected_volatility: Expected annual volatility of optimal portfolio.
        sharpe_ratio: Sharpe ratio of optimal portfolio.
        success: Whether optimization was successful.
        message: Additional information about the optimization.
        cash_weight: Share of the portfolio deliberately left in cash. The
            weights sum to one minus this.
    """

    weights: dict[str, float]
    expected_return: float
    expected_volatility: float
    sharpe_ratio: float
    success: bool = True
    message: str = ""
    cash_weight: float = 0.0


@dataclass
class TradingFrictions:
    """What it costs to move away from the current portfolio.

    Costs are fractions of the amount traded. They are spread over
    ``horizon_years`` so that a one-off cost can be weighed against annual
    expected return: a 1% cost with a two-year horizon counts as 0.5% a year.

    Attributes:
        current_weights: Current weight per ticker (cash excluded).
        buy_cost: Cost per ticker of buying, e.g. the bid-ask spread.
        sell_cost: Cost per ticker of selling: spread plus any tax on gains.
        default_cost: Cost used for tickers missing from the maps above.
        horizon_years: Years over which the cost is spread.
    """

    current_weights: dict[str, float] = field(default_factory=dict)
    buy_cost: dict[str, float] = field(default_factory=dict)
    sell_cost: dict[str, float] = field(default_factory=dict)
    default_cost: float = 0.0
    horizon_years: float = 1.0


@dataclass
class OptimizationProblem:
    """Everything a solver needs for one optimization.

    Attributes:
        tickers: Candidate tickers, in the order used by every array below.
        ticker_classes: Asset class of each ticker.
        returns: Daily returns for the candidates (dates x tickers).
        expected_returns: Annualized expected return per ticker.
        covariance: Annualized covariance matrix.
        lower: Minimum weight per ticker.
        upper: Maximum weight per ticker.
        asset_classes: Asset classes that have an allocation target.
        class_matrix: class_matrix[i, j] is 1 if ticker j is in class i.
        class_lower: Minimum total weight per asset class.
        class_upper: Maximum total weight per asset class.
        sleeves: Names of the sleeves that have at least one candidate.
        sleeve_matrix: sleeve_matrix[i, j] is 1 if ticker j is in sleeve i.
        sleeve_lower: Minimum total weight per sleeve.
        sleeve_upper: Maximum total weight per sleeve.
        current_weights: Current weight per ticker, or None to ignore the
            current portfolio.
        buy_cost: Annualized cost of buying, per unit of weight.
        sell_cost: Annualized cost of selling, per unit of weight.
    """

    tickers: list[str]
    ticker_classes: list[str]
    returns: pd.DataFrame
    expected_returns: np.ndarray
    covariance: np.ndarray
    lower: np.ndarray
    upper: np.ndarray
    asset_classes: list[str]
    class_matrix: np.ndarray
    class_lower: np.ndarray
    class_upper: np.ndarray
    sleeves: list[str] = field(default_factory=list)
    sleeve_matrix: np.ndarray = field(default_factory=lambda: np.zeros((0, 0)))
    sleeve_lower: np.ndarray = field(default_factory=lambda: np.zeros(0))
    sleeve_upper: np.ndarray = field(default_factory=lambda: np.zeros(0))
    current_weights: np.ndarray | None = None
    buy_cost: np.ndarray | None = None
    sell_cost: np.ndarray | None = None

    @property
    def n_assets(self) -> int:
        """Number of candidate tickers."""
        return len(self.tickers)


class BaseOptimizer(ABC):
    """Abstract base class for portfolio optimizers.

    All optimizers should inherit from this class and implement
    the optimize method.
    """

    def __init__(
        self,
        risk_free_rate: float = 0.05,
        trading_days_per_year: int = 252,
        return_estimator: str = "shrunk",
        shrink_covariance: bool = True,
        prior_sharpe: float = 0.3,
        prior_years: float = 10.0,
    ) -> None:
        """Initialize optimizer.

        Args:
            risk_free_rate: Annual risk-free rate.
            trading_days_per_year: Trading days for annualization.
            return_estimator: 'shrunk' blends historical means with a prior in
                which every asset has the same Sharpe ratio; 'historical' uses
                the raw historical means.
            shrink_covariance: Whether to shrink the correlation matrix
                (Ledoit-Wolf) instead of using the raw sample covariance.
            prior_sharpe: Annual Sharpe ratio assumed by the return prior.
            prior_years: Years of data the return prior is worth.
        """
        if return_estimator not in RETURN_ESTIMATORS:
            raise ValueError(
                f"Unknown return estimator: {return_estimator}. "
                f"Choose from {RETURN_ESTIMATORS}."
            )
        self.risk_free_rate = risk_free_rate
        self.trading_days_per_year = trading_days_per_year
        self.return_estimator = return_estimator
        self.shrink_covariance = shrink_covariance
        self.prior_sharpe = prior_sharpe
        self.prior_years = prior_years

    def optimize(
        self,
        returns: pd.DataFrame,
        constraints: AllocationConstraints,
        ticker_to_asset_class: dict[str, str],
        frictions: TradingFrictions | None = None,
    ) -> OptimizationResult:
        """Optimize portfolio weights.

        Solves the strategy's problem, then enforces the constraints a single
        convex solve cannot express: a position is either absent or at least
        ``min_position_weight``, and at most ``max_positions`` are held.
        Positions that break those rules are removed one at a time, smallest
        first, and the problem is solved again without them.

        Args:
            returns: DataFrame of asset returns (dates x tickers).
            constraints: Allocation constraints to satisfy.
            ticker_to_asset_class: Mapping of ticker to asset class.
            frictions: Current portfolio and trading costs. When given, the
                cost of trading away from the current weights is weighed
                against the benefit.

        Returns:
            OptimizationResult with optimal weights.
        """
        candidates = [t for t in returns.columns if constraints.is_ticker_allowed(t)]
        if not candidates:
            return self._failure("No assets available for optimization")

        missing = sorted(constraints.required_tickers - set(candidates))
        if missing:
            return self._failure(
                f"Required tickers cannot be optimized: {', '.join(missing)}. "
                "They are excluded, missing from the universe, or lack history."
            )

        dropped: list[str] = []
        while True:
            problem = self._build_problem(
                returns[candidates], constraints, ticker_to_asset_class, frictions
            )
            infeasible = self._check_feasible(problem, constraints)
            if infeasible:
                return self._failure(infeasible)

            weights, message = self._solve(problem)
            if weights is None:
                return self._failure(message)

            weights = np.where(weights < WEIGHT_EPSILON, 0.0, weights)
            weights = weights / weights.sum()

            drop = self._position_to_drop(problem, weights, constraints)
            if drop is None:
                break
            dropped.append(drop)
            candidates.remove(drop)

        port_return, port_vol, sharpe = self._calculate_portfolio_stats(
            weights, problem.expected_returns, problem.covariance
        )
        result_weights = {t: float(w) for t, w in zip(problem.tickers, weights)}
        result_weights.update({t: 0.0 for t in dropped})

        return OptimizationResult(
            weights=result_weights,
            expected_return=port_return,
            expected_volatility=port_vol,
            sharpe_ratio=sharpe,
            success=True,
            message=message,
        )

    @property
    def min_training_days(self) -> int:
        """Fewest days of history this strategy can be optimized on."""
        return 0

    @abstractmethod
    def _solve(self, problem: OptimizationProblem) -> tuple[np.ndarray | None, str]:
        """Solve one optimization problem.

        Args:
            problem: Estimates, bounds and asset class limits.

        Returns:
            Tuple of (weights, message). Weights are None if no solution was
            found, in which case the message says why.
        """

    @staticmethod
    def _failure(message: str) -> OptimizationResult:
        """Build the result for an optimization that produced no portfolio."""
        return OptimizationResult(
            weights={},
            expected_return=0.0,
            expected_volatility=0.0,
            sharpe_ratio=0.0,
            success=False,
            message=message,
        )

    def _build_problem(
        self,
        returns: pd.DataFrame,
        constraints: AllocationConstraints,
        ticker_to_asset_class: dict[str, str],
        frictions: TradingFrictions | None = None,
    ) -> OptimizationProblem:
        """Estimate inputs and translate the constraints into bounds."""
        tickers = list(returns.columns)
        n_assets = len(tickers)

        min_weight, max_weight = constraints.get_position_bounds()
        # A cap below 1 / (k - 1) forces at least k positions to be held.
        if constraints.min_positions > 1:
            max_weight = min(max_weight, 0.999 / (constraints.min_positions - 1))

        # Only required tickers have a floor. For the others the minimum
        # position size is enforced by dropping positions that fall below it.
        required_floor = max(min_weight, REQUIRED_TICKER_MIN_WEIGHT)
        lower = np.array(
            [required_floor if t in constraints.required_tickers else 0.0 for t in tickers]
        )
        upper = np.array([min(max_weight, constraints.max_weights.get(t, max_weight)) for t in tickers])
        lower = np.minimum(lower, upper)  # a capped required ticker keeps what its cap allows

        asset_classes = list(constraints.asset_class_targets.keys())
        class_matrix = self._build_asset_class_matrix(
            tickers, ticker_to_asset_class, asset_classes
        )
        bounds = [constraints.get_asset_class_bounds(ac) for ac in asset_classes]

        # A sleeve none of whose ETFs can be optimized still matters when it
        # has a minimum: it is kept so the feasibility check can explain it.
        sleeves = [
            s
            for s in constraints.sleeves
            if s.min_weight > 0 or s.tickers & set(tickers)
        ]
        sleeve_matrix = np.array(
            [[1.0 if t in s.tickers else 0.0 for t in tickers] for s in sleeves]
        ).reshape(len(sleeves), n_assets)

        current_weights = buy_cost = sell_cost = None
        if frictions is not None:
            horizon = max(frictions.horizon_years, 1e-9)
            default = frictions.default_cost
            current_weights = np.array(
                [frictions.current_weights.get(t, 0.0) for t in tickers]
            )
            buy_cost = np.array(
                [frictions.buy_cost.get(t, default) for t in tickers]
            ) / horizon
            sell_cost = np.array(
                [frictions.sell_cost.get(t, default) for t in tickers]
            ) / horizon

        return OptimizationProblem(
            tickers=tickers,
            ticker_classes=[ticker_to_asset_class.get(t, "unknown") for t in tickers],
            returns=returns,
            expected_returns=self._expected_returns(returns).to_numpy(),
            covariance=self._covariance(returns).to_numpy(),
            lower=lower,
            upper=upper,
            asset_classes=asset_classes,
            class_matrix=class_matrix,
            class_lower=np.array([b[0] for b in bounds]),
            class_upper=np.array([b[1] for b in bounds]),
            sleeves=[s.name for s in sleeves],
            sleeve_matrix=sleeve_matrix,
            sleeve_lower=np.array([s.min_weight for s in sleeves]),
            sleeve_upper=np.array([s.max_weight for s in sleeves]),
            current_weights=current_weights,
            buy_cost=buy_cost,
            sell_cost=sell_cost,
        )

    @staticmethod
    def _group_constraints(
        problem: OptimizationProblem,
        weights: cp.Expression,
        scale: cp.Expression | float = 1.0,
    ) -> list[cp.Constraint]:
        """Asset class and sleeve bounds on ``weights``.

        Args:
            problem: Problem carrying the group matrices and bounds.
            weights: cvxpy expression for the weights.
            scale: Total of ``weights``, for solvers that work with scaled
                weights; the bounds are multiplied by it, which keeps them
                linear.

        Returns:
            List of cvxpy constraints.
        """
        constraints: list[cp.Constraint] = []
        groups = [
            (problem.asset_classes, problem.class_matrix, problem.class_lower, problem.class_upper),
            (problem.sleeves, problem.sleeve_matrix, problem.sleeve_lower, problem.sleeve_upper),
        ]
        for names, matrix, lower, upper in groups:
            if names:
                totals = matrix @ weights
                constraints.append(totals >= lower * scale)
                constraints.append(totals <= upper * scale)
        return constraints

    @staticmethod
    def _trading_cost(
        problem: OptimizationProblem, weights: cp.Expression, scale: cp.Expression | float = 1.0
    ) -> cp.Expression | float:
        """Annualized cost of trading from the current weights to ``weights``.

        Convex in the weights, so it can be subtracted from a return that is
        being maximized.

        Args:
            problem: Problem carrying the current weights and cost rates.
            weights: cvxpy expression for the new weights.
            scale: Multiplier applied to the current weights, for solvers that
                work with scaled weights.

        Returns:
            cvxpy expression for the cost, or 0.0 when there are no frictions.
        """
        if problem.current_weights is None:
            return 0.0
        change = weights - problem.current_weights * scale
        return problem.buy_cost @ cp.pos(change) + problem.sell_cost @ cp.pos(-change)

    @staticmethod
    def _check_feasible(
        problem: OptimizationProblem, constraints: AllocationConstraints
    ) -> str | None:
        """Explain why the constraints cannot be met, or return None."""
        n_assets = problem.n_assets
        cap = float(problem.upper.max())
        cap_all = constraints.get_position_bounds()[1]
        if constraints.min_positions > 1:
            cap_all = min(cap_all, 0.999 / (constraints.min_positions - 1))

        if n_assets < constraints.min_positions:
            return (
                f"Only {n_assets} ETFs are available but min_positions is "
                f"{constraints.min_positions}."
            )
        if problem.upper.sum() < 1.0 - 1e-9:
            return (
                f"{n_assets} ETFs capped at {cap:.1%} each cannot add up to 100%. "
                "Raise --max-position-weight or add ETFs to the universe."
            )
        if problem.lower.sum() > 1.0 + 1e-9:
            return "The minimum weights of the required tickers exceed 100%."

        def own_caps(members: np.ndarray) -> str:
            # Tickers with a cap of their own, below the general one.
            named = [
                f"{t} at {problem.upper[j]:.1%}"
                for j, t in enumerate(problem.tickers)
                if members[j] and t in constraints.max_weights and problem.upper[j] < cap_all - 1e-9
            ]
            return f" ({', '.join(named)})" if named else ""

        for i, asset_class in enumerate(problem.asset_classes):
            members = problem.class_matrix[i] > 0
            capacity = float(problem.upper[members].sum())
            if capacity < problem.class_lower[i] - 1e-9:
                return (
                    f"Asset class '{asset_class}' needs at least "
                    f"{problem.class_lower[i]:.1%} but its {int(members.sum())} "
                    f"ETFs capped at {cap_all:.1%} each{own_caps(members)} can hold at most "
                    f"{capacity:.1%}. Add ETFs in that class, raise "
                    "--max-position-weight or widen --allocation-tolerance."
                )
            floor = float(problem.lower[members].sum())
            if floor > problem.class_upper[i] + 1e-9:
                return (
                    f"Required tickers in asset class '{asset_class}' need "
                    f"{floor:.1%}, above its maximum of {problem.class_upper[i]:.1%}."
                )

        for i, sleeve in enumerate(problem.sleeves):
            members = problem.sleeve_matrix[i] > 0
            capacity = float(problem.upper[members].sum())
            if capacity < problem.sleeve_lower[i] - 1e-9:
                if not members.any():
                    return (
                        f"Sleeve '{sleeve}' needs at least {problem.sleeve_lower[i]:.1%} "
                        "but none of its ETFs can be optimized (they are excluded, "
                        "lack history or are missing from the ETF list)."
                    )
                return (
                    f"Sleeve '{sleeve}' needs at least {problem.sleeve_lower[i]:.1%} "
                    f"but its {int(members.sum())} usable ETFs capped at {cap_all:.1%} "
                    f"each{own_caps(members)} can hold at most {capacity:.1%}. Add ETFs to the sleeve, "
                    "lower its minimum or raise the largest position."
                )
            floor = float(problem.lower[members].sum())
            if floor > problem.sleeve_upper[i] + 1e-9:
                return (
                    f"Required tickers in sleeve '{sleeve}' need {floor:.1%}, "
                    f"above its maximum of {problem.sleeve_upper[i]:.1%}."
                )
        return None

    @staticmethod
    def _position_to_drop(
        problem: OptimizationProblem,
        weights: np.ndarray,
        constraints: AllocationConstraints,
    ) -> str | None:
        """Pick the next position to remove, or None if the rules are met."""
        held = weights > 0
        too_small = held & (weights < constraints.min_position_weight - 1e-9)
        too_many = (
            constraints.max_positions is not None
            and int(held.sum()) > constraints.max_positions
        )
        if not too_small.any() and not too_many:
            return None

        # Never remove a required ticker, or the last ETF an asset class or
        # a sleeve needs to reach its minimum.
        protected = np.array([t in constraints.required_tickers for t in problem.tickers])
        groups = [
            (problem.class_matrix, problem.class_lower),
            (problem.sleeve_matrix, problem.sleeve_lower),
        ]
        for matrix, lower in groups:
            for i in range(len(lower)):
                members = (matrix[i] > 0) & (weights > 0)
                if lower[i] > 0 and int(members.sum()) == 1:
                    protected |= members

        pool = (too_small if too_small.any() else held) & ~protected
        if not pool.any():
            return None
        smallest = int(np.argmin(np.where(pool, weights, np.inf)))
        return problem.tickers[smallest]

    def _daily_covariance(self, returns: pd.DataFrame) -> pd.DataFrame:
        """Estimate the daily covariance matrix."""
        if self.shrink_covariance:
            covariance, _ = shrunk_covariance(returns)
            return covariance
        return returns.cov()

    def _expected_returns(self, returns: pd.DataFrame) -> pd.Series:
        """Estimate annualized expected returns.

        Args:
            returns: DataFrame of daily returns.

        Returns:
            Series of annualized expected returns.
        """
        if self.return_estimator == "historical":
            daily = returns.mean()
        else:
            daily, _ = shrunk_expected_returns(
                returns,
                self._daily_covariance(returns),
                risk_free_rate=self.risk_free_rate / self.trading_days_per_year,
                prior_sharpe=self.prior_sharpe,
                prior_years=self.prior_years,
                periods_per_year=self.trading_days_per_year,
            )
        return daily * self.trading_days_per_year

    def _covariance(self, returns: pd.DataFrame) -> pd.DataFrame:
        """Estimate the annualized covariance matrix.

        Args:
            returns: DataFrame of daily returns.

        Returns:
            Annualized covariance matrix.
        """
        return self._daily_covariance(returns) * self.trading_days_per_year

    def _calculate_portfolio_stats(
        self,
        weights: np.ndarray,
        expected_returns: np.ndarray,
        cov_matrix: np.ndarray,
    ) -> tuple[float, float, float]:
        """Calculate portfolio expected return, volatility, and Sharpe.

        Args:
            weights: Array of portfolio weights.
            expected_returns: Array of expected returns.
            cov_matrix: Covariance matrix.

        Returns:
            Tuple of (expected_return, volatility, sharpe_ratio).
        """
        port_return = float(weights @ expected_returns)
        port_vol = float(np.sqrt(weights @ cov_matrix @ weights))
        sharpe = (port_return - self.risk_free_rate) / port_vol if port_vol > 0 else 0.0
        return port_return, port_vol, sharpe

    def _build_asset_class_matrix(
        self,
        tickers: list[str],
        ticker_to_asset_class: dict[str, str],
        asset_classes: list[str],
    ) -> np.ndarray:
        """Build matrix mapping tickers to asset classes.

        Args:
            tickers: List of ticker symbols.
            ticker_to_asset_class: Mapping of ticker to asset class.
            asset_classes: List of asset classes.

        Returns:
            Matrix where A[i,j] = 1 if ticker j belongs to asset class i.
        """
        n_assets = len(tickers)
        n_classes = len(asset_classes)
        matrix = np.zeros((n_classes, n_assets))

        for j, ticker in enumerate(tickers):
            ac = ticker_to_asset_class.get(ticker, "unknown")
            if ac in asset_classes:
                i = asset_classes.index(ac)
                matrix[i, j] = 1.0

        return matrix



