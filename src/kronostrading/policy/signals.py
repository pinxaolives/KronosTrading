"""Historical tests of macro signals and conditional forward returns (monthly data)."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from kronostrading.backtest.stats import normal_sf


def forward_return(levels: pd.Series, months: int) -> pd.Series:
    """Return from month end t to month end t+months, indexed at t (NaN at the end)."""
    return (levels.shift(-months) / levels - 1.0).rename(f"fwd{months}")


@dataclass(frozen=True)
class HacSlope:
    beta: float  # mean difference: condition true minus false
    se: float
    t: float
    p_two_sided: float
    n: int
    n_true: int
    mean_true: float
    mean_false: float


def conditional_difference(y: pd.Series, cond: pd.Series, lag: int) -> HacSlope:
    """OLS of y on [1, cond] with Newey-West (Bartlett) standard errors.

    beta is mean(y | cond) - mean(y | not cond). Overlapping forward returns need
    lag >= horizon - 1.
    """
    df = pd.concat([y, cond.astype(float)], axis=1, keys=["y", "c"]).dropna()
    n = len(df)
    n_true = int(df["c"].sum())
    if n < 10 or n_true < 2 or n_true > n - 2:
        nan = float("nan")
        return HacSlope(nan, nan, nan, nan, n, n_true, nan, nan)
    x = np.column_stack([np.ones(n), df["c"].to_numpy()])
    yy = df["y"].to_numpy()
    xtx_inv = np.linalg.inv(x.T @ x)
    b = xtx_inv @ x.T @ yy
    u = yy - x @ b
    xu = x * u[:, None]
    s = xu.T @ xu
    for k in range(1, min(lag, n - 1) + 1):
        w = 1.0 - k / (lag + 1)
        g = xu[k:].T @ xu[:-k]
        s += w * (g + g.T)
    cov = xtx_inv @ s @ xtx_inv
    se = math.sqrt(max(float(cov[1, 1]), 0.0))
    t = float(b[1]) / se if se > 0 else float("nan")
    p = 2.0 * normal_sf(abs(t)) if math.isfinite(t) else float("nan")
    return HacSlope(
        beta=float(b[1]),
        se=se,
        t=t,
        p_two_sided=p,
        n=n,
        n_true=n_true,
        mean_true=float(df.loc[df["c"] == 1, "y"].mean()),
        mean_false=float(df.loc[df["c"] == 0, "y"].mean()),
    )


def runs(cond: pd.Series) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Contiguous periods where a boolean series is True: (first, last) dates."""
    c = cond.fillna(False).astype(bool)
    out: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    start: pd.Timestamp | None = None
    prev: pd.Timestamp | None = None
    for t, v in c.items():
        ts = pd.Timestamp(t)  # type: ignore[arg-type]
        if v and start is None:
            start = ts
        if not v and start is not None and prev is not None:
            out.append((start, prev))
            start = None
        prev = ts
    if start is not None and prev is not None:
        out.append((start, prev))
    return out


def consecutive(cond: pd.Series, n: int) -> pd.Series:
    """True from the n-th consecutive True onwards (e.g. 'two months in a row')."""
    c = cond.fillna(False).astype(int)
    return (c.rolling(n).sum() >= n).fillna(False).astype(bool)


def drawdown_from_high(levels: pd.Series) -> pd.Series:
    return levels / levels.cummax() - 1.0
