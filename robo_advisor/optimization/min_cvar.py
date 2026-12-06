"""Minimum CVaR (Conditional Value at Risk) portfolio optimization."""

import numpy as np

from robo_advisor.optimization.base import BaseOptimizer, OptimizationProblem

try:
    import cvxpy as cp

    CVXPY_AVAILABLE = True
except ImportError:
    CVXPY_AVAILABLE = False


class MinCVaROptimizer(BaseOptimizer):
    """Minimum CVaR (Conditional Value at Risk) portfolio optimizer.

    Minimizes the expected loss in the worst (1-α)% of cases.
    CVaR is also known as Expected Shortfall (ES).

    Uses the Rockafellar-Uryasev formulation for CVaR optimization:
        CVaR_α = min_{ζ} { ζ + (1/(1-α)) * E[max(-r - ζ, 0)] }

    Attributes:
        confidence_level: Confidence level for CVaR (e.g., 0.95).
        min_expected_return: Minimum expected return constraint.
        min_tail_observations: Minimum tail scenarios required to optimize.
    """

    def __init__(
        self,
        risk_free_rate: float = 0.05,
        trading_days_per_year: int = 252,
        confidence_level: float = 0.95,
        min_expected_return: float = 0.0,
        min_tail_observations: int = 20,
        return_estimator: str = "shrunk",
        shrink_covariance: bool = True,
        prior_sharpe: float = 0.3,
        prior_years: float = 10.0,
    ) -> None:
        """Initialize MinCVaR optimizer.

        Args:
            risk_free_rate: Annual risk-free rate.
            trading_days_per_year: Trading days for annualization.
            confidence_level: CVaR confidence level (e.g., 0.95 for 95% CVaR).
            min_expected_return: Minimum expected annual return constraint.
            min_tail_observations: Minimum number of scenarios that must fall
                in the tail for the CVaR estimate to be trusted.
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
        self.confidence_level = confidence_level
        self.min_expected_return = min_expected_return
        self.min_tail_observations = min_tail_observations

        if not CVXPY_AVAILABLE:
            raise ImportError(
                "cvxpy is required for MinCVaR optimization. "
                "Install it with: pip install cvxpy"
            )

    @property
    def min_training_days(self) -> int:
        """Days of history needed to populate the CVaR tail."""
        return int(
            np.ceil(self.min_tail_observations / (1.0 - self.confidence_level) - 1e-9)
        )

    def _solve(self, problem: OptimizationProblem) -> tuple[np.ndarray | None, str]:
        """Solve the minimum CVaR problem.

        Args:
            problem: Estimates, bounds and asset class limits.

        Returns:
            Tuple of (weights or None, message).
        """
        n_assets = problem.n_assets

        # Return scenarios (each row is a scenario)
        return_matrix = problem.returns.to_numpy()  # T x n_assets
        n_scenarios = return_matrix.shape[0]

        # CVaR is the average of the worst (1 - confidence) share of the
        # scenarios. With too few of them the optimizer fits a handful of
        # specific bad days rather than the tail of the distribution.
        tail_observations = int(
            np.floor((1.0 - self.confidence_level) * n_scenarios + 1e-9)
        )
        if tail_observations < self.min_tail_observations:
            needed_days = self.min_training_days
            return None, (
                f"Too little data for CVaR at {self.confidence_level:.0%}: "
                f"{n_scenarios} days leave {tail_observations} tail "
                f"observations, {self.min_tail_observations} required. "
                f"Use at least {needed_days} days of history (raise "
                f"--lookback-years or --min-history-days) or lower "
                f"--cvar-confidence."
            )

        # CVaR parameter
        alpha = self.confidence_level
        beta = 1.0 / (1.0 - alpha)

        # Decision variables
        w = cp.Variable(n_assets)  # Portfolio weights
        zeta = cp.Variable()  # VaR auxiliary variable
        u = cp.Variable(n_scenarios)  # Auxiliary for CVaR linearization

        # Portfolio returns for each scenario
        portfolio_returns = return_matrix @ w

        # Objective: minimize CVaR
        # CVaR = zeta + (1/(1-alpha)) * mean(max(-r - zeta, 0))
        cvar = zeta + (beta / n_scenarios) * cp.sum(u)

        # Trading cost, per year. In the objective it is put on the same
        # footing as daily CVaR with the square-root-of-time rule, the one
        # used to annualize volatility: a trade must cut annualized tail risk
        # by more than it costs.
        trading_cost = self._trading_cost(problem, w)

        cvxpy_constraints = [
            # CVaR linearization: u >= -portfolio_return - zeta
            u >= -portfolio_returns - zeta,
            u >= 0,
            cp.sum(w) == 1,
            w >= problem.lower,
            w <= problem.upper,
        ]

        # Minimum expected return constraint (annualized)
        if self.min_expected_return > 0:
            cvxpy_constraints.append(
                w @ problem.expected_returns - trading_cost
                >= self.min_expected_return
            )

        # Asset class constraints
        if problem.asset_classes:
            class_weights = problem.class_matrix @ w
            cvxpy_constraints.append(class_weights >= problem.class_lower)
            cvxpy_constraints.append(class_weights <= problem.class_upper)

        objective = cvar + trading_cost / np.sqrt(self.trading_days_per_year)
        cvxpy_problem = cp.Problem(cp.Minimize(objective), cvxpy_constraints)

        solver_errors = []
        for solver, solver_opts in [
            (cp.CLARABEL, {"verbose": False}),
            (cp.SCS, {"verbose": False, "max_iters": 10000, "eps": 1e-6}),
        ]:
            try:
                cvxpy_problem.solve(solver=solver, **solver_opts)
            except Exception as e:
                solver_errors.append(f"{solver}: {e}")
                continue
            if cvxpy_problem.status in ("optimal", "optimal_inaccurate"):
                break
            solver_errors.append(f"{solver}: {cvxpy_problem.status}")
        else:
            return None, (
                "CVaR optimization found no solution "
                f"({'; '.join(solver_errors)}). Check --min-expected-return "
                "and the allocation constraints."
            )

        weights = np.array(w.value).flatten()
        return weights, (
            f"MinCVaR optimization converged. "
            f"Daily CVaR({self.confidence_level:.0%}): {-float(cvar.value):.4%} "
            f"from {tail_observations} tail observations"
        )
