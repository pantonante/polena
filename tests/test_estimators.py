"""Tests for the shrinkage estimators."""

import numpy as np
import pandas as pd

from robo_advisor.analytics.estimators import (
    shrunk_covariance,
    shrunk_expected_returns,
)
from robo_advisor.optimization.mean_variance import MeanVarianceOptimizer

from conftest import ASSET_CLASSES, make_returns


def _assets(n_days: int) -> pd.DataFrame:
    return make_returns(n_days=n_days)[list(ASSET_CLASSES)]


def test_covariance_shrinkage_keeps_variances_and_improves_conditioning():
    returns = _assets(60)

    covariance, intensity = shrunk_covariance(returns)
    sample = returns.cov()

    assert 0.0 < intensity <= 1.0
    np.testing.assert_allclose(np.diag(covariance), np.diag(sample))
    assert np.linalg.eigvalsh(covariance).min() > 0
    assert np.linalg.cond(covariance) < np.linalg.cond(sample)


def test_covariance_shrinks_less_with_more_data():
    _, short = shrunk_covariance(_assets(60))
    _, long = shrunk_covariance(_assets(756))

    assert long < short


def test_expected_returns_lie_between_sample_mean_and_prior():
    returns = _assets(250)
    covariance, _ = shrunk_covariance(returns)
    rf = 0.04 / 252

    blended, intensity = shrunk_expected_returns(
        returns, covariance, risk_free_rate=rf, prior_sharpe=0.3, prior_years=10
    )

    sample = returns.mean()
    prior = rf + 0.3 / np.sqrt(252) * np.sqrt(np.diag(covariance))
    assert intensity == 10 / (10 + 250 / 252)
    low = np.minimum(sample, prior) - 1e-12
    high = np.maximum(sample, prior) + 1e-12
    assert ((blended >= low) & (blended <= high)).all()


def test_expected_returns_trust_the_prior_more_on_a_short_sample():
    def intensity(n_days: int) -> float:
        returns = _assets(n_days)
        covariance, _ = shrunk_covariance(returns)
        return shrunk_expected_returns(returns, covariance)[1]

    assert intensity(60) > intensity(756)


def test_shrunk_estimates_reduce_the_spread_of_expected_returns():
    returns = _assets(250)

    shrunk = MeanVarianceOptimizer()._expected_returns(returns)
    historical = MeanVarianceOptimizer(
        return_estimator="historical"
    )._expected_returns(returns)

    assert shrunk.std() < historical.std()
