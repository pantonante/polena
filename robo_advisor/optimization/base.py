"""Base optimizer class for portfolio optimization."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np
import pandas as pd

from robo_advisor.analytics.estimators import (
    shrunk_covariance,
    shrunk_expected_returns,
)
from robo_advisor.models.constraints import AllocationConstraints

RETURN_ESTIMATORS = ("shrunk", "historical")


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
    """

    weights: dict[str, float]
    expected_return: float
    expected_volatility: float
    sharpe_ratio: float
    success: bool = True
    message: str = ""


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

    @abstractmethod
    def optimize(
        self,
        returns: pd.DataFrame,
        constraints: AllocationConstraints,
        ticker_to_asset_class: dict[str, str],
    ) -> OptimizationResult:
        """Optimize portfolio weights.

        Args:
            returns: DataFrame of asset returns (dates x tickers).
            constraints: Allocation constraints to satisfy.
            ticker_to_asset_class: Mapping of ticker to asset class.

        Returns:
            OptimizationResult with optimal weights.
        """
        pass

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



