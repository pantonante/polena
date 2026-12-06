"""Tests for estimation window selection."""

import numpy as np
import pandas as pd

from robo_advisor.data.history import select_estimation_window


def _returns(n_days: int = 750) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    index = pd.bdate_range("2023-01-02", periods=n_days)
    data = rng.normal(0.0004, 0.01, size=(n_days, 4))
    return pd.DataFrame(data, index=index, columns=["OLD1", "OLD2", "YOUNG", "SPY"])


def test_young_ticker_is_excluded_instead_of_truncating_history():
    returns = _returns()
    returns.loc[returns.index[:-70], "YOUNG"] = np.nan

    window = select_estimation_window(returns, min_history_days=252)

    assert "YOUNG" in window.excluded
    assert "YOUNG" not in window.returns.columns
    assert window.n_days == 750


def test_ticker_with_enough_history_sets_the_common_window():
    returns = _returns()
    returns.loc[returns.index[:300], "YOUNG"] = np.nan

    window = select_estimation_window(returns, min_history_days=252)

    assert window.excluded == {}
    assert window.n_days == 450
    assert not window.returns.isna().any().any()


def test_ticker_without_data_is_excluded_even_if_always_kept():
    returns = _returns()
    returns["SPY"] = np.nan

    window = select_estimation_window(returns, always_keep=["SPY"])

    assert window.excluded == {"SPY": "no price data"}
    assert window.n_days == 750


def test_short_lookback_does_not_exclude_everything():
    returns = _returns(n_days=200)

    window = select_estimation_window(returns, min_history_days=252)

    assert window.excluded == {}
    assert window.n_days == 200
