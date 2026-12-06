"""Detection of ETFs that are near-duplicates of each other."""

import pandas as pd


def find_redundant_tickers(
    returns: pd.DataFrame,
    max_correlation: float = 0.95,
    priority: list[str] | None = None,
    protected: set[str] | None = None,
) -> dict[str, tuple[str, float]]:
    """Find tickers that duplicate one that is already kept.

    Funds tracking almost the same exposure (for example two large-cap
    growth ETFs) make the covariance matrix close to singular, and the
    optimizer's choice between them is then arbitrary. Tickers are visited in
    priority order and one is kept only if its correlation with every ticker
    kept so far is at most ``max_correlation``.

    Args:
        returns: Daily returns with no missing values (dates x tickers).
        max_correlation: Highest correlation allowed between two kept tickers.
        priority: Tickers in order of preference; earlier ones are kept over
            later ones. Tickers not listed come last, in column order.
        protected: Tickers that are never reported as redundant.

    Returns:
        Mapping of each redundant ticker to (the ticker kept instead, their
        correlation).
    """
    if max_correlation >= 1.0 or returns.shape[1] < 2:
        return {}

    ordered = [t for t in (priority or []) if t in returns.columns]
    ordered += [t for t in returns.columns if t not in ordered]

    correlation = returns.corr()
    kept: list[str] = []
    redundant: dict[str, tuple[str, float]] = {}

    protected = protected or set()
    for ticker in ordered:
        if kept and ticker not in protected:
            with_kept = correlation.loc[ticker, kept]
            closest = with_kept.idxmax()
            if with_kept[closest] > max_correlation:
                redundant[ticker] = (closest, float(with_kept[closest]))
                continue
        kept.append(ticker)

    return redundant
