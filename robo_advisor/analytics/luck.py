"""How much of a backtest's lead could be luck.

Two questions about a strategy's lead over the naive mix, both on the
out-of-sample returns of one backtest:

- ``edge``: how far could the lead move had history dealt its months in
  another order? A paired bootstrap of the Sharpe ratio difference, in blocks
  of days so that volatile stretches stay together.
- ``luck``: a build tries many setups and keeps one. How likely is it that
  the lead beats what the best of that many worthless setups would show? This
  is the deflated Sharpe ratio (Bailey and Lopez de Prado, 2014) of the daily
  lead. The idea of applying it here, and the per-day convention, come from
  HKUDS/Vibe-Trading (MIT).

Every setup counts as an independent try. Setups resemble each other, so the
correction leans towards caution.
"""

import math
from typing import Any

import numpy as np
from scipy.stats import kurtosis, norm, skew

BLOCK_DAYS = 21
RESAMPLES = 1000
MIN_DAYS = 63
EULER = 0.5772156649015329


def _sharpe(returns: np.ndarray, daily_rf: float, periods: int) -> np.ndarray:
    """Annualized Sharpe ratio along the last axis; 0 where nothing moves."""
    std = returns.std(axis=-1, ddof=1)
    excess = returns.mean(axis=-1) - daily_rf
    return np.divide(excess, std, out=np.zeros_like(excess), where=std > 1e-12) * math.sqrt(periods)


def edge(
    strategy: np.ndarray, naive: np.ndarray, daily_rf: float = 0.0, periods: int = 252, seed: int = 0
) -> dict[str, Any] | None:
    """The strategy's lead over the naive mix, and how sure it is.

    Args:
        strategy: Daily out-of-sample returns of the strategy.
        naive: The naive mix's returns on the same days.
        daily_rf: Daily risk-free return.
        periods: Trading days a year.
        seed: Fixed, so the same backtest always reads the same.

    Returns:
        ``sharpe_low`` and ``sharpe_high`` (95% range of the difference in
        annual Sharpe ratio), ``chance_ahead``, and the daily lead's ``ir``,
        ``skew``, ``kurtosis`` and ``days`` for ``luck``. None when there are
        too few days or the two never differ.
    """
    strategy, naive = np.asarray(strategy, dtype=float), np.asarray(naive, dtype=float)
    days = len(strategy)
    lead = strategy - naive
    if days < MIN_DAYS or not np.isfinite(lead).all() or lead.std(ddof=1) < 1e-9:
        return None
    rng = np.random.default_rng(seed)
    blocks = math.ceil(days / BLOCK_DAYS)
    starts = rng.integers(0, days, size=(RESAMPLES, blocks, 1))
    # Blocks wrap around the end, so every day is as likely to be drawn.
    rows = ((starts + np.arange(BLOCK_DAYS)) % days).reshape(RESAMPLES, -1)[:, :days]
    gaps = _sharpe(strategy[rows], daily_rf, periods) - _sharpe(naive[rows], daily_rf, periods)
    low, high = np.percentile(gaps, [2.5, 97.5])
    return {
        "sharpe_low": float(low),
        "sharpe_high": float(high),
        "chance_ahead": float((gaps > 0).mean()),
        "ir": float(lead.mean() / lead.std(ddof=1)),
        "skew": float(skew(lead)),
        "kurtosis": float(kurtosis(lead, fisher=False)),
        "days": days,
    }


def best_of(tries: int) -> float:
    """Expected best of ``tries`` standard normal draws: the lead luck alone gives."""
    if tries < 2:
        return 0.0
    return float((1 - EULER) * norm.ppf(1 - 1 / tries) + EULER * norm.ppf(1 - 1 / (tries * math.e)))


def luck(found: dict[str, Any] | None, tries: int) -> dict[str, Any] | None:
    """The chance that a lead is more than the best of ``tries`` lucky setups.

    Args:
        found: From ``edge``.
        tries: Different setups tried before settling on this one.

    Returns:
        ``tries`` and ``chance_real`` in [0, 1]; 0.95 is the usual bar.
        None without an edge to judge.
    """
    if not found:
        return None
    ir = found["ir"]  # per day, never annualized: it is paired with a count of days
    variance = 1 - found["skew"] * ir + (found["kurtosis"] - 1) / 4 * ir**2
    if not math.isfinite(variance) or variance <= 0:
        return None
    # Without any edge, a setup's daily ratio scatters by 1/sqrt(days - 1).
    statistic = (ir * math.sqrt(found["days"] - 1) - best_of(tries)) / math.sqrt(variance)
    return {"tries": tries, "chance_real": float(norm.cdf(statistic))}
