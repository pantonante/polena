"""Risk Parity portfolio optimization."""

import cvxpy as cp
import numpy as np
import pandas as pd

from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.optimization.base import (
    BaseOptimizer,
    OptimizationProblem,
    OptimizationResult,
    TradingFrictions,
)


class RiskParityOptimizer(BaseOptimizer):
    """Hierarchical Risk Parity portfolio optimizer.

    Risk is budgeted in two levels. Asset classes share portfolio risk
    equally, and within a class every ETF contributes the same share of that
    class's risk. Budgeting by class first means that listing more ETFs for
    one theme does not give that theme more of the risk.

    The risk contribution of asset i is:
        RC_i = w_i * (Σw)_i / σ_p

    Allocation targets and position caps still apply as hard constraints, so
    when a target band is tight the class-level split ends at the edge of the
    band closest to equal risk.

    Attributes:
        target_volatility: Optional volatility target. When the risk parity
            portfolio is more volatile than this, part of it is held in cash.
    """

    def __init__(
        self,
        risk_free_rate: float = 0.05,
        trading_days_per_year: int = 252,
        target_volatility: float | None = None,
        return_estimator: str = "shrunk",
        shrink_covariance: bool = True,
        prior_sharpe: float = 0.3,
        prior_years: float = 10.0,
    ) -> None:
        """Initialize Risk Parity optimizer.

        Args:
            risk_free_rate: Annual risk-free rate.
            trading_days_per_year: Trading days for annualization.
            target_volatility: Optional target annualized volatility. Met by
                holding cash; leverage is never used.
            return_estimator: 'shrunk' or 'historical' expected returns.
            shrink_covariance: Whether to shrink the covariance estimate.
            prior_sharpe: Annual Sharpe ratio assumed by the return prior.
            prior_years: Years of data the return prior is worth.
        """
        super().__init__(
            risk_free_rate,
            trading_days_per_year,
            return_estimator=return_estimator,
            shrink_covariance=shrink_covariance,
            prior_sharpe=prior_sharpe,
            prior_years=prior_years,
        )
        self.target_volatility = target_volatility

    def _risk_contribution(
        self, weights: np.ndarray, cov_matrix: np.ndarray
    ) -> np.ndarray:
        """Calculate risk contribution of each asset.

        Args:
            weights: Portfolio weights.
            cov_matrix: Covariance matrix.

        Returns:
            Array of risk contributions (sum to portfolio volatility).
        """
        port_vol = np.sqrt(weights @ cov_matrix @ weights)
        if port_vol < 1e-10:
            return np.zeros_like(weights)

        return weights * (cov_matrix @ weights) / port_vol

    def _risk_shares(self, weights: np.ndarray, cov_matrix: np.ndarray) -> np.ndarray:
        """Each asset's share of portfolio risk (sums to 1)."""
        rc = self._risk_contribution(weights, cov_matrix)
        total = rc.sum()
        return rc / total if total > 0 else rc

    def _solve(self, problem: OptimizationProblem) -> tuple[np.ndarray | None, str]:
        """Solve the risk parity problem.

        Uses the convex risk budgeting formulation (Spinu, 2013; Richard &
        Roncalli, 2019): minimize 0.5 * y'Σy - Σ b_i log(y_i) over y > 0 and
        normalize y to get weights. Without binding constraints the solution
        has risk shares exactly equal to the budgets b. The weight
        constraints are written in terms of y's total, which keeps them
        linear, so the problem stays convex with a unique solution.

        Args:
            problem: Estimates, bounds and asset class limits.

        Returns:
            Tuple of (weights or None, message).
        """
        cov_matrix = problem.covariance
        n_assets = problem.n_assets

        class_names = sorted(set(problem.ticker_classes))
        groups = [
            np.array([i for i, c in enumerate(problem.ticker_classes) if c == name])
            for name in class_names
        ]

        # Equal risk per class, split equally among the class's ETFs.
        budgets = np.zeros(n_assets)
        for members in groups:
            budgets[members] = 1.0 / (len(groups) * len(members))

        y = cp.Variable(n_assets, pos=True)
        total = cp.sum(y)
        objective = 0.5 * cp.quad_form(y, cp.psd_wrap(cov_matrix)) - budgets @ cp.log(y)

        cvxpy_constraints = [y <= cp.multiply(problem.upper, total)]
        if problem.lower.any():
            cvxpy_constraints.append(y >= cp.multiply(problem.lower, total))
        if problem.asset_classes:
            class_totals = problem.class_matrix @ y
            cvxpy_constraints.append(class_totals >= problem.class_lower * total)
            cvxpy_constraints.append(class_totals <= problem.class_upper * total)

        cvxpy_problem = cp.Problem(cp.Minimize(objective), cvxpy_constraints)
        try:
            cvxpy_problem.solve(solver=cp.CLARABEL)
        except cp.error.SolverError as e:
            return None, f"Risk Parity optimization failed: {e}"
        if cvxpy_problem.status not in ("optimal", "optimal_inaccurate"):
            return None, f"Risk Parity optimization failed: {cvxpy_problem.status}"

        weights = np.array(y.value).flatten()
        weights = weights / weights.sum()

        shares = self._risk_shares(weights, cov_matrix)
        class_shares = ", ".join(
            f"{name} {shares[members].sum():.0%}"
            for name, members in zip(class_names, groups)
        )

        return weights, (
            f"Risk Parity optimization converged. Risk by asset class: {class_shares}"
        )

    def optimize(
        self,
        returns: pd.DataFrame,
        constraints: AllocationConstraints,
        ticker_to_asset_class: dict[str, str],
        frictions: TradingFrictions | None = None,
    ) -> OptimizationResult:
        """Optimize, then scale down to the volatility target if one is set.

        Risk parity targets a risk split and has no return objective to weigh
        trading costs against, so ``frictions`` does not change the weights.

        Args:
            returns: DataFrame of asset returns (dates x tickers).
            constraints: Allocation constraints to satisfy.
            ticker_to_asset_class: Mapping of ticker to asset class.
            frictions: Accepted for a uniform interface; not used.

        Returns:
            OptimizationResult with optimal weights.
        """
        result = super().optimize(
            returns, constraints, ticker_to_asset_class, frictions
        )
        if not result.success or self.target_volatility is None:
            return result

        volatility = result.expected_volatility
        if volatility <= self.target_volatility:
            result.message += (
                f". Target volatility {self.target_volatility:.1%} is above the "
                f"portfolio's {volatility:.1%}; reaching it would need leverage, "
                "so the weights are unchanged"
            )
            return result

        # Hold the risk parity portfolio at a fraction and the rest in cash.
        invested = self.target_volatility / volatility
        result.weights = {t: w * invested for t, w in result.weights.items()}
        result.cash_weight = 1.0 - invested
        result.expected_return = (
            invested * result.expected_return + (1.0 - invested) * self.risk_free_rate
        )
        result.expected_volatility = self.target_volatility
        result.message += (
            f". Scaled to {self.target_volatility:.1%} target volatility: "
            f"{invested:.1%} invested, {1.0 - invested:.1%} cash"
        )
        return result
