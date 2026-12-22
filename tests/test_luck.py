"""How sure a backtest's lead is."""

import numpy as np
import pytest

from robo_advisor.analytics.luck import best_of, edge, luck


def _naive(days=756, seed=1):
    return np.random.default_rng(seed).normal(0.0004, 0.01, days)


def test_a_steady_lead_is_told_from_noise():
    naive = _naive()
    noise = np.random.default_rng(2).normal(0, 0.002, len(naive))
    noise -= noise.mean()
    same = edge(naive + noise, naive)
    better = edge(naive + noise + 0.0006, naive)
    assert same["sharpe_low"] < 0 < same["sharpe_high"]
    assert better["sharpe_low"] > 0 and better["chance_ahead"] > 0.99
    assert edge(naive + noise, naive) == same  # the same backtest always reads the same


def test_more_tries_make_the_same_lead_less_convincing():
    naive = _naive()
    found = edge(naive + np.random.default_rng(2).normal(0.0002, 0.002, len(naive)), naive)
    chances = [luck(found, n)["chance_real"] for n in (1, 2, 10, 40)]
    assert chances == sorted(chances, reverse=True) and chances[0] - chances[-1] > 0.1
    assert best_of(1) == 0


def test_best_of_matches_simulation():
    draws = np.random.default_rng(0).normal(size=(20_000, 20)).max(axis=1).mean()
    assert best_of(20) == pytest.approx(draws, abs=0.05)


def test_nothing_is_claimed_without_enough_days_or_difference():
    naive = _naive()
    assert edge(naive[:40], naive[:40] + 0.001) is None
    assert edge(naive, naive) is None
    assert luck(None, 5) is None
