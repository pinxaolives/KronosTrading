"""Monthly simulation of a strategic policy portfolio with band, calendar or no rebalancing."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd

Rebalance = Literal["bands", "monthly", "annual", "never"]


@dataclass(frozen=True)
class Policy:
    """Target weights per sleeve, sleeves grouped into blocks, and tolerance bands per block.

    With `rebalance="bands"`, the portfolio goes back to the targets at the end of any month
    in which some block's weight is outside its band (all sleeves are reset).
    """

    weights: Mapping[str, float]
    blocks: Mapping[str, Sequence[str]] = field(default_factory=dict)
    bands: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    rebalance: Rebalance = "bands"

    def __post_init__(self) -> None:
        total = sum(self.weights.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"weights must sum to 1, got {total:.6f}")
        for block, sleeves in self.blocks.items():
            missing = [s for s in sleeves if s not in self.weights]
            if missing:
                raise ValueError(f"block {block} names unknown sleeves {missing}")
        for block in self.bands:
            if block not in self.blocks:
                raise ValueError(f"band given for unknown block {block}")
        if self.rebalance == "bands" and not self.bands:
            raise ValueError("rebalance='bands' needs at least one band")

    def block_weight(self, w: Mapping[str, float], block: str) -> float:
        return float(sum(w[s] for s in self.blocks[block]))


@dataclass
class SimResult:
    equity: pd.Series  # portfolio value at month ends, starting at 1.0 before the first month
    weights: pd.DataFrame  # sleeve weights at month ends, before any rebalance
    rebalances: list[pd.Timestamp]

    @property
    def returns(self) -> pd.Series:
        return self.equity.pct_change().dropna()


def _needs_rebalance(policy: Policy, w: Mapping[str, float], t: pd.Timestamp) -> bool:
    if policy.rebalance == "monthly":
        return True
    if policy.rebalance == "annual":
        return t.month == 12
    if policy.rebalance == "never":
        return False
    for block, (lo, hi) in policy.bands.items():
        bw = policy.block_weight(w, block)
        if bw < lo - 1e-12 or bw > hi + 1e-12:
            return True
    return False


def simulate(
    returns: pd.DataFrame, policy: Policy, targets: pd.DataFrame | None = None
) -> SimResult:
    """Apply monthly sleeve returns to the policy. Rows with any missing sleeve are dropped.

    The first month starts at the target weights. A rebalance decided at the end of month t
    applies from month t+1 (no look-ahead).

    `targets` (optional) gives time-varying target weights: row t is the target decided at
    the end of month t, using only information available then. Whenever it differs from the
    previous row the portfolio is rebalanced to it; months it does not cover use
    `policy.weights`.
    """
    sleeves = list(policy.weights)
    missing = [s for s in sleeves if s not in returns.columns]
    if missing:
        raise ValueError(f"returns lack sleeves {missing}")
    r = returns[sleeves].dropna()
    if r.empty:
        raise ValueError("no month has returns for every sleeve")
    base = np.array([policy.weights[s] for s in sleeves], dtype=float)
    tg: pd.DataFrame | None = None
    if targets is not None:
        tg = targets.reindex(columns=sleeves).fillna(0.0)
        sums = tg.sum(axis=1)
        if ((sums - 1.0).abs() > 1e-6).any():
            raise ValueError("every row of targets must sum to 1")
    target = base.copy()
    hold = target.copy()
    values = [1.0]
    dates = [r.index[0] - pd.offsets.MonthEnd(1)]
    w_rows: list[np.ndarray] = []
    rebal: list[pd.Timestamp] = []
    for t, row in zip(r.index, r.to_numpy(dtype=float), strict=True):
        hold = hold * (1.0 + row)
        total = float(hold.sum())
        w = hold / total
        values.append(total)
        dates.append(t)
        w_rows.append(w)
        new_target = target
        if tg is not None:
            new_target = tg.loc[t].to_numpy(dtype=float) if t in tg.index else base
        changed = not np.allclose(new_target, target)
        target = new_target
        if changed or _needs_rebalance(policy, dict(zip(sleeves, w, strict=True)), pd.Timestamp(t)):
            hold = target * total
            rebal.append(pd.Timestamp(t))
    equity = pd.Series(values, index=pd.DatetimeIndex(dates), name="equity")
    weights = pd.DataFrame(w_rows, index=r.index, columns=sleeves)
    return SimResult(equity=equity, weights=weights, rebalances=rebal)
