"""Small, dependency-free statistics for forecast evaluation (numpy only)."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class MeanTest:
    """Mean of a (possibly autocorrelated) series with a Newey-West (HAC) standard error."""

    mean: float
    se: float
    t: float
    p_one_sided: float  # H1: mean > 0
    n: int


def newey_west_test(x: np.ndarray | pd.Series, lag: int) -> MeanTest:
    """HAC t-test of mean(x) > 0 with Bartlett weights up to `lag`.

    Overlapping forecast horizons (e.g. 15-day returns sampled every 5 days) make consecutive
    observations correlated; lag = ceil(horizon / step) - 1 or more accounts for that.
    """
    arr = np.asarray(x, dtype=float)
    arr = arr[np.isfinite(arr)]
    n = len(arr)
    if n < 3:
        return MeanTest(float("nan"), float("nan"), float("nan"), float("nan"), n)
    mu = float(arr.mean())
    e = arr - mu
    var = float(e @ e) / n
    for k in range(1, min(lag, n - 1) + 1):
        w = 1.0 - k / (lag + 1)
        var += 2.0 * w * float(e[k:] @ e[:-k]) / n
    se = math.sqrt(max(var, 0.0) / n)
    t = mu / se if se > 0.0 else math.copysign(math.inf, mu) if mu != 0 else 0.0
    return MeanTest(mu, se, t, normal_sf(t), n)


def normal_sf(z: float) -> float:
    """P(Z > z) for a standard normal."""
    if math.isinf(z):
        return 0.0 if z > 0 else 1.0
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def hac_lag(horizon: int, step: int) -> int:
    return max(math.ceil(horizon / step) - 1, 0) + 1  # one extra lag as a safety margin


def crps_ensemble(samples: np.ndarray, y: np.ndarray) -> np.ndarray:
    """CRPS of ensemble forecasts. samples: (m, n) members per case, y: (m,) outcomes.

    CRPS = E|X - y| - 0.5 E|X - X'|, with the pairwise term computed exactly from the
    sorted members. A single member reduces to the absolute error.
    """
    s = np.sort(np.asarray(samples, dtype=float), axis=1)
    obs = np.asarray(y, dtype=float)
    n = s.shape[1]
    term1 = np.abs(s - obs[:, None]).mean(axis=1)
    i = np.arange(1, n + 1)
    term2 = (2.0 * ((2 * i - n - 1) * s).sum(axis=1)) / (n * n)
    return np.asarray(term1 - 0.5 * term2)


def pit(samples: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Probability integral transform: share of members below the outcome (ties count half)."""
    s = np.asarray(samples, dtype=float)
    obs = np.asarray(y, dtype=float)[:, None]
    return np.asarray(((s < obs).sum(axis=1) + 0.5 * (s == obs).sum(axis=1)) / s.shape[1])


def rank_ic(scores: pd.Series, realised: pd.Series, min_assets: int = 5) -> float:
    """Spearman correlation across assets for one date (NaN if too few assets)."""
    df = pd.concat([scores, realised], axis=1).dropna()
    if len(df) < min_assets or df.iloc[:, 0].nunique() < 2 or df.iloc[:, 1].nunique() < 2:
        return float("nan")
    return float(df.iloc[:, 0].rank().corr(df.iloc[:, 1].rank()))


def holm(pvalues: dict[str, float]) -> dict[str, float]:
    """Holm-Bonferroni adjusted p-values (controls family-wise error)."""
    items = sorted(((p, k) for k, p in pvalues.items() if math.isfinite(p)))
    m = len(items)
    adjusted: dict[str, float] = {k: float("nan") for k in pvalues}
    running = 0.0
    for rank, (p, k) in enumerate(items):
        running = max(running, min(1.0, (m - rank) * p))
        adjusted[k] = running
    return adjusted
