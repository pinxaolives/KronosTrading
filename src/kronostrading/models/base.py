"""Forecast container and the common Forecaster interface."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np
import pandas as pd

from kronostrading.data.base import OHLC_COLUMNS, OHLCV_COLUMNS

_CLOSE = OHLC_COLUMNS.index("close")


@dataclass(frozen=True)
class Forecast:
    """A set of sampled future OHLC paths produced at `decision_time`.

    paths has shape (n_paths, horizon, 4) with fields ordered as OHLC_COLUMNS.
    """

    model: str
    decision_time: pd.Timestamp
    last_close: float
    index: pd.DatetimeIndex
    paths: np.ndarray

    def __post_init__(self) -> None:
        if self.paths.ndim != 3 or self.paths.shape[2] != len(OHLC_COLUMNS):
            raise ValueError(f"paths must be (n, horizon, 4), got {self.paths.shape}")
        if self.paths.shape[1] != len(self.index):
            raise ValueError("paths horizon does not match index length")
        if len(self.index) and self.index[0] <= self.decision_time:
            raise ValueError("forecast index must start after decision_time")

    @property
    def n_paths(self) -> int:
        return int(self.paths.shape[0])

    @property
    def horizon(self) -> int:
        return int(self.paths.shape[1])

    def close_paths(self) -> np.ndarray:
        return self.paths[:, :, _CLOSE]

    def mean_path(self) -> pd.DataFrame:
        return pd.DataFrame(self.paths.mean(axis=0), index=self.index, columns=list(OHLC_COLUMNS))

    def close_quantiles(self, qs: Sequence[float] = (0.1, 0.25, 0.5, 0.75, 0.9)) -> pd.DataFrame:
        q = np.quantile(self.close_paths(), qs, axis=0).T
        return pd.DataFrame(q, index=self.index, columns=[f"q{int(x * 100):02d}" for x in qs])

    def returns_at(self, step: int = -1) -> np.ndarray:
        """Simple return of each path's close at `step` relative to the last observed close."""
        return np.asarray(self.close_paths()[:, step] / self.last_close - 1.0)

    def expected_return(self, step: int = -1) -> float:
        return float(self.returns_at(step).mean())

    def prob_up(self, step: int = -1) -> float:
        return float((self.returns_at(step) > 0).mean())


class Forecaster(Protocol):
    """predict(history, horizon) -> Forecast, using only rows of `history`."""

    @property
    def name(self) -> str: ...

    def predict(self, history: pd.DataFrame, horizon: int) -> Forecast: ...


def validate_history(history: pd.DataFrame, min_rows: int = 2) -> None:
    if not isinstance(history.index, pd.DatetimeIndex):
        raise TypeError("history must have a DatetimeIndex")
    if not history.index.is_monotonic_increasing or history.index.has_duplicates:
        raise ValueError("history index must be strictly increasing")
    missing = [c for c in OHLCV_COLUMNS if c not in history.columns]
    if missing:
        raise ValueError(f"history is missing columns {missing}")
    if history[list(OHLCV_COLUMNS)].isna().to_numpy().any():
        raise ValueError("history contains NaN values")
    if len(history) < min_rows:
        raise ValueError(f"history needs at least {min_rows} rows, got {len(history)}")
