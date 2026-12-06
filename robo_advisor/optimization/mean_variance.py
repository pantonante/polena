"""Mean-Variance (Markowitz) portfolio optimization."""

import cvxpy as cp
import numpy as np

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
        """Solve the Mean-Variance problem as a convex program.

        Args:
            problem: Estimates, bounds and asset class limits.

        Returns:
            Tuple of (weights or None, message).
        """
        if self.mode == "max_sharpe":
            weights = self._solve_max_sharpe(problem)
            if weights is not None:
                return weights, "Mean-Variance optimization (max_sharpe) converged"

            # The Sharpe problem has no solution when no allowed portfolio is
            # expected to beat the risk-free rate. The lowest-risk portfolio
            # is the sensible answer then.
            weights = self._solve_utility(problem, return_weight=0.0)
            if weights is None:
                return None, "Mean-Variance optimization failed: no feasible portfolio"
            return weights, (
                "No allowed portfolio has an expected return above the "
                f"risk-free rate ({self.risk_free_rate:.1%}); returning the "
                "minimum-variance portfolio instead of the maximum Sharpe one"
            )

        weights = self._solve_utility(problem, return_weight=1.0)
        if weights is None:
            return None, "Mean-Variance optimization failed: no feasible portfolio"
        return weights, "Mean-Variance optimization (risk_aversion) converged"

    def _solve_max_sharpe(self, problem: OptimizationProblem) -> np.ndarray | None:
        """Maximize the Sharpe ratio.

        The ratio itself is not convex, but it does not change when the
        weights are scaled. Writing y = kappa * w and fixing the excess return
        of y at 1 turns the problem into minimizing the variance of y, a
        convex quadratic program with a single global optimum. Every weight
        constraint is multiplied by kappa, which keeps it linear.

        Returns:
            Optimal weights, or None if no allowed portfolio has a positive
            expected excess return.
        """
        excess_returns = problem.expected_returns - self.risk_free_rate

        y = cp.Variable(problem.n_assets, nonneg=True)
        kappa = cp.Variable(nonneg=True)

        # Excess return net of the cost of trading into the portfolio. The
        # cost scales with y like everything else; "at least 1" is tight at
        # the optimum and keeps the constraint convex.
        net_excess_return = excess_returns @ y - self._trading_cost(problem, y, kappa)

        constraints = [
            net_excess_return >= 1,
            cp.sum(y) == kappa,
            y >= problem.lower * kappa,
            y <= problem.upper * kappa,
        ]
        if problem.asset_classes:
            class_totals = problem.class_matrix @ y
            constraints.append(class_totals >= problem.class_lower * kappa)
            constraints.append(class_totals <= problem.class_upper * kappa)

        variance = cp.quad_form(y, cp.psd_wrap(problem.covariance))
        if not self._run(cp.Problem(cp.Minimize(variance), constraints)):
            return None
        if kappa.value is None or kappa.value <= 1e-10:
            return None
        return np.array(y.value).flatten() / float(kappa.value)

    def _solve_utility(
        self, problem: OptimizationProblem, return_weight: float
    ) -> np.ndarray | None:
        """Maximize return_weight * E[R] - cost - 0.5 * risk_aversion * variance.

        With return_weight 0 this is the minimum-variance portfolio, whatever
        the risk aversion.
        """
        risk_aversion = self.risk_aversion if return_weight > 0 else 1.0
        w = cp.Variable(problem.n_assets)

        constraints = [cp.sum(w) == 1, w >= problem.lower, w <= problem.upper]
        if problem.asset_classes:
            class_totals = problem.class_matrix @ w
            constraints.append(class_totals >= problem.class_lower)
            constraints.append(class_totals <= problem.class_upper)

        variance = cp.quad_form(w, cp.psd_wrap(problem.covariance))
        utility = (
            return_weight * (problem.expected_returns @ w)
            - self._trading_cost(problem, w)
            - 0.5 * risk_aversion * variance
        )
        if not self._run(cp.Problem(cp.Maximize(utility), constraints)):
            return None
        return np.array(w.value).flatten()

    @staticmethod
    def _run(cvxpy_problem: cp.Problem) -> bool:
        """Solve a problem and report whether an optimum was found."""
        try:
            cvxpy_problem.solve(solver=cp.CLARABEL)
        except cp.error.SolverError:
            return False
        return cvxpy_problem.status in ("optimal", "optimal_inaccurate")
