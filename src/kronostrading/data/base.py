"""Common OHLCV schema and the DataSource protocol."""

from __future__ import annotations

from datetime import date
from typing import Protocol

import pandas as pd

OHLC_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close")
OHLCV_COLUMNS: tuple[str, ...] = (*OHLC_COLUMNS, "volume")
INDEX_NAME = "timestamp"


class DataSourceError(RuntimeError):
    """A source could not deliver data for a symbol."""


class DataSource(Protocol):
    """Daily OHLCV provider.

    Implementations must return a DataFrame with columns OHLCV_COLUMNS and a tz-naive
    DatetimeIndex named INDEX_NAME holding the session date (midnight), sorted ascending.
    """

    name: str

    def fetch_daily(self, symbol: str, start: date, end: date | None = None) -> pd.DataFrame: ...


def to_standard_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Normalise column names and index to the common schema (no cleaning)."""
    out = df.rename(columns={c: str(c).strip().lower() for c in df.columns})
    missing = [c for c in OHLC_COLUMNS if c not in out.columns]
    if missing:
        raise DataSourceError(f"missing columns {missing}; got {list(out.columns)}")
    if "volume" not in out.columns:
        out["volume"] = 0.0
    out = out.loc[:, list(OHLCV_COLUMNS)].astype("float64")
    idx = pd.DatetimeIndex(pd.to_datetime(out.index))
    if idx.tz is not None:
        # Keep the exchange-local session date, then drop the timezone.
        idx = idx.tz_localize(None)
    out.index = idx.normalize()
    out.index.name = INDEX_NAME
    return out.sort_index()
