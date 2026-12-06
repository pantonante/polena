"""Mean-Variance (Markowitz) portfolio optimization."""

import numpy as np
from scipy.optimize import minimize

from robo_advisor.optimization.base import BaseOptimizer, OptimizationProblem


class MeanVarianceOptimizer(BaseOptimizer):
    """Mean-Variance (Markowitz) portfolio optimizer.

    Supports two modes:
    1. Maximum Sharpe Ratio: Find portfolio with highest risk-adjusted return.
    2. Risk Aversion: Maximize utility = E[R] - 0.5 * λ * σ²

    Attributes:
        risk_aversion: Risk aversion coefficient λ for utility optimization.
        mode: 'max_sharpe' or 'risk_aversion'.
    """

    def __init__(
        self,
        risk_free_rate: float = 0.05,
        trading_days_per_year: int = 252,
        risk_aversion: float = 1.0,
        mode: str = "max_sharpe",
        return_estimator: str = "shrunk",
        shrink_covariance: bool = True,
        prior_sharpe: float = 0.3,
        prior_years: float = 10.0,
    ) -> None:
        """Initialize Mean-Variance optimizer.

        Args:
            risk_free_rate: Annual risk-free rate.
            trading_days_per_year: Trading days for annualization.
            risk_aversion: Risk aversion coefficient (higher = more conservative).
            mode: 'max_sharpe' or 'risk_aversion'.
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
        self.risk_aversion = risk_aversion
        self.mode = mode

    def _solve(self, problem: OptimizationProblem) -> tuple[np.ndarray | None, str]:
        """Solve the Mean-Variance problem.

        Args:
            problem: Estimates, bounds and asset class limits.

        Returns:
            Tuple of (weights or None, message).
        """
        exp_returns = problem.expected_returns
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

        bounds = list(zip(problem.lower, problem.upper))

        # Objective function
        if self.mode == "max_sharpe":

            def objective(w: np.ndarray) -> float:
                port_return = w @ exp_returns
                port_vol = np.sqrt(w @ cov_matrix @ w)
                if port_vol < 1e-10:
                    return 0.0
                # Negative because we minimize
                return -(port_return - self.risk_free_rate) / port_vol

        else:  # risk_aversion mode

            def objective(w: np.ndarray) -> float:
                port_return = w @ exp_returns
                port_var = w @ cov_matrix @ w
                # Maximize utility, so negate for minimization
                utility = port_return - 0.5 * self.risk_aversion * port_var
                return -utility

        result = minimize(
            objective,
            x0,
            method="SLSQP",
            bounds=bounds,
            constraints=scipy_constraints,
            options={"maxiter": 1000, "ftol": 1e-9},
        )

        if not result.success:
            return None, f"Optimization failed: {result.message}"

        return result.x, f"Mean-Variance optimization ({self.mode}) converged"
