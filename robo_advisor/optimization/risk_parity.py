"""Risk Parity portfolio optimization."""

import numpy as np
from scipy.optimize import minimize

from robo_advisor.optimization.base import BaseOptimizer, OptimizationProblem


class RiskParityOptimizer(BaseOptimizer):
    """Risk Parity portfolio optimizer.

    Allocates weights such that each asset contributes equally to
    portfolio risk (volatility).

    The marginal risk contribution of asset i is:
        MRC_i = (Σw)_i / σ_p

    The risk contribution is:
        RC_i = w_i * MRC_i

    Risk parity sets RC_i = RC_j for all i, j.

    Attributes:
        target_volatility: Optional target portfolio volatility for scaling.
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
            target_volatility: Optional target annualized volatility.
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

        # Marginal risk contribution
        mrc = cov_matrix @ weights / port_vol

        # Risk contribution
        rc = weights * mrc

        return rc

    def _risk_parity_objective(
        self, weights: np.ndarray, cov_matrix: np.ndarray
    ) -> float:
        """Objective function for risk parity.

        Minimizes the sum of squared differences between risk contributions.

        Args:
            weights: Portfolio weights.
            cov_matrix: Covariance matrix.

        Returns:
            Objective value (0 when perfect risk parity).
        """
        rc = self._risk_contribution(weights, cov_matrix)
        n = len(weights)

        # Target: equal risk contribution
        target_rc = rc.sum() / n

        # Sum of squared deviations from target
        return np.sum((rc - target_rc) ** 2)

    def _solve(self, problem: OptimizationProblem) -> tuple[np.ndarray | None, str]:
        """Solve the risk parity problem.

        Args:
            problem: Estimates, bounds and asset class limits.

        Returns:
            Tuple of (weights or None, message).
        """
        cov_matrix = problem.covariance
        n_assets = problem.n_assets

        # Initial weights (equal weight)
        x0 = np.ones(n_assets) / n_assets

        # Weights sum to 1
        scipy_constraints = [{"type": "eq", "fun": lambda w: np.sum(w) - 1.0}]

        # Asset class constraints
        for i in range(len(problem.asset_classes)):
            row = problem.class_matrix[i]
            scipy_constraints.append(
                {
                    "type": "ineq",
                    "fun": lambda w, row=row, lb=problem.class_lower[i]: row @ w - lb,
                }
            )
            scipy_constraints.append(
                {
                    "type": "ineq",
                    "fun": lambda w, row=row, ub=problem.class_upper[i]: ub - row @ w,
                }
            )

        # For risk parity, we typically want positive weights
        bounds = [(max(lb, 0.001), ub) for lb, ub in zip(problem.lower, problem.upper)]

        def objective(w: np.ndarray) -> float:
            return self._risk_parity_objective(w, cov_matrix)

        result = minimize(
            objective,
            x0,
            method="SLSQP",
            bounds=bounds,
            constraints=scipy_constraints,
            options={"maxiter": 1000, "ftol": 1e-12},
        )

        if not result.success:
            return None, f"Optimization failed: {result.message}"

        weights = result.x
        rc = self._risk_contribution(weights, cov_matrix)
        rc_pct = rc / rc.sum() if rc.sum() > 0 else rc

        return weights, (
            f"Risk Parity optimization converged. "
            f"Risk contribution range: {rc_pct.min():.2%} - {rc_pct.max():.2%}"
        )
