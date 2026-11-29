"""Local Parquet cache of daily bars, one file per (source, symbol)."""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from kronostrading.data.base import INDEX_NAME


class ParquetCache:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path(self, source: str, symbol: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", symbol)
        return self.root / source / f"{safe}.parquet"

    def load(self, source: str, symbol: str) -> pd.DataFrame | None:
        p = self.path(source, symbol)
        if not p.exists():
            return None
        df = pd.read_parquet(p)
        df.index = pd.DatetimeIndex(df.index)
        df.index.name = INDEX_NAME
        return df

    def save(self, source: str, symbol: str, df: pd.DataFrame) -> Path:
        p = self.path(source, symbol)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".parquet.tmp")
        df.to_parquet(tmp)
        tmp.replace(p)  # atomic on POSIX
        return p


def overlap_matches(old: pd.DataFrame, new: pd.DataFrame, rel_tol: float = 1e-6) -> bool:
    """True if closes on overlapping dates agree (adjusted history has not been revised)."""
    common = old.index.intersection(new.index)
    if len(common) == 0:
        return False
    a = old.loc[common, "close"].to_numpy()
    b = new.loc[common, "close"].to_numpy()
    return bool((abs(a - b) <= rel_tol * abs(b)).all())


def merge_bars(old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Append new bars; on overlapping dates the new values win."""
    merged = pd.concat([old[~old.index.isin(new.index)], new]).sort_index()
    merged.index.name = INDEX_NAME
    return merged
