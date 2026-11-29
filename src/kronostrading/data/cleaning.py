"""OHLCV validation and cleaning. Bad bars are dropped and counted, never silently repaired."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from kronostrading.data.base import OHLC_COLUMNS, to_standard_frame


@dataclass(frozen=True)
class CleaningReport:
    rows_in: int
    rows_out: int
    duplicates: int
    missing_prices: int
    non_positive: int
    inconsistent: int

    @property
    def dropped(self) -> int:
        return self.rows_in - self.rows_out


def clean_ohlcv(df: pd.DataFrame, rel_tol: float = 1e-6) -> tuple[pd.DataFrame, CleaningReport]:
    """Return a clean frame plus a report of what was removed.

    A bar is inconsistent if high < max(open, close) or low > min(open, close), beyond a small
    relative tolerance (adjusted prices carry rounding noise).
    """
    out = to_standard_frame(df)
    rows_in = len(out)

    dup_mask = out.index.duplicated(keep="last")
    duplicates = int(dup_mask.sum())
    out = out[~dup_mask]

    nan_mask = out[list(OHLC_COLUMNS)].isna().any(axis=1)
    missing_prices = int(nan_mask.sum())
    out = out[~nan_mask]

    nonpos_mask = (out[list(OHLC_COLUMNS)] <= 0).any(axis=1)
    non_positive = int(nonpos_mask.sum())
    out = out[~nonpos_mask]

    body_hi = np.maximum(out["open"].to_numpy(), out["close"].to_numpy())
    body_lo = np.minimum(out["open"].to_numpy(), out["close"].to_numpy())
    high = out["high"].to_numpy()
    low = out["low"].to_numpy()
    bad = (high < body_hi * (1 - rel_tol)) | (low > body_lo * (1 + rel_tol)) | (high < low)
    inconsistent = int(bad.sum())
    out = out[~bad].copy()

    out["volume"] = out["volume"].fillna(0.0).clip(lower=0.0)
    report = CleaningReport(
        rows_in=rows_in,
        rows_out=len(out),
        duplicates=duplicates,
        missing_prices=missing_prices,
        non_positive=non_positive,
        inconsistent=inconsistent,
    )
    return out, report
