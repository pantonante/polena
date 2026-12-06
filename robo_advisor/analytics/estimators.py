"""Estimators for expected returns and covariance.

Sample means and sample covariances are noisy, and an optimizer amplifies
that noise: it concentrates in whatever happened to do best in the sample.
The estimators here pull the sample values towards a structured prior, by an
amount that grows as the sample gets shorter or noisier.
"""

import numpy as np
import pandas as pd


def ledoit_wolf_shrinkage(centered: np.ndarray) -> float:
    """Ledoit-Wolf shrinkage intensity towards a scaled identity matrix.

    Ledoit & Wolf (2004), "A well-conditioned estimator for large-dimensional
    covariance matrices".

    Args:
        centered: Observations with the column means removed (T x N).

    Returns:
        Shrinkage intensity between 0 (keep the sample) and 1 (use the target).
    """
    n_samples, n_features = centered.shape
    if n_samples < 2 or n_features < 2:
        return 0.0

    squared = centered**2
    variances = squared.sum(axis=0) / n_samples
    mu = variances.sum() / n_features

    beta_ = (squared.T @ squared).sum()
    delta_ = ((centered.T @ centered) ** 2).sum() / n_samples**2
    beta = (beta_ / n_samples - delta_) / (n_features * n_samples)
    delta = (delta_ - 2.0 * mu * variances.sum() + n_features * mu**2) / n_features

    if delta <= 0:
        return 0.0
    beta = min(max(beta, 0.0), delta)
    return float(beta / delta)


def shrunk_covariance(returns: pd.DataFrame) -> tuple[pd.DataFrame, float]:
    """Covariance with the correlation matrix shrunk towards the identity.

    Shrinking correlations rather than covariances leaves each asset's own
    volatility untouched, which matters when the universe mixes bonds with
    much more volatile assets.

    Args:
        returns: Returns (dates x tickers), same period as the result.

    Returns:
        Tuple of (covariance matrix, shrinkage intensity used).
    """
    values = returns.to_numpy(dtype=float)
    centered = values - values.mean(axis=0)
    std = centered.std(axis=0, ddof=1)
    safe_std = np.where(std > 0, std, 1.0)

    standardized = centered / safe_std
    intensity = ledoit_wolf_shrinkage(standardized)

    n_samples, n_assets = values.shape
    correlation = standardized.T @ standardized / max(n_samples - 1, 1)
    shrunk = (1.0 - intensity) * correlation + intensity * np.eye(n_assets)
    np.fill_diagonal(shrunk, 1.0)

    covariance = shrunk * np.outer(std, std)
    return (
        pd.DataFrame(covariance, index=returns.columns, columns=returns.columns),
        intensity,
    )


def shrunk_expected_returns(
    returns: pd.DataFrame,
    covariance: pd.DataFrame,
    risk_free_rate: float = 0.0,
    prior_sharpe: float = 0.3,
    prior_years: float = 10.0,
    periods_per_year: int = 252,
) -> tuple[pd.Series, float]:
    """Expected returns shrunk towards a risk-proportional prior.

    The prior gives every asset the same Sharpe ratio, so an asset is expected
    to earn more only if it is riskier. The sample mean is then blended with
    it as a Bayesian update in which the prior counts as ``prior_years`` of
    data: the weight on the prior is prior_years / (prior_years + sample
    years). A few months of history barely moves the estimate, and even
    several years leave most of the weight on the prior, because mean returns
    are estimated far less precisely than risk.

    Args:
        returns: Per-period returns (dates x tickers).
        covariance: Per-period covariance matrix for the same tickers.
        risk_free_rate: Risk-free rate per period.
        prior_sharpe: Annualized Sharpe ratio assumed for every asset.
        prior_years: Years of data the prior is worth.
        periods_per_year: Number of periods in a year.

    Returns:
        Tuple of (per-period expected returns, weight placed on the prior).
    """
    sample_mean = returns.mean().to_numpy(dtype=float)
    vol = np.sqrt(np.diag(covariance.to_numpy(dtype=float)))
    prior = risk_free_rate + prior_sharpe / np.sqrt(periods_per_year) * vol

    sample_years = len(returns) / periods_per_year
    total_years = prior_years + sample_years
    intensity = prior_years / total_years if total_years > 0 else 1.0

    blended = (1.0 - intensity) * sample_mean + intensity * prior
    return pd.Series(blended, index=returns.columns), float(intensity)
