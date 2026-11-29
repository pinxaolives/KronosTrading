"""Reference forecasters that Kronos must beat."""

from __future__ import annotations

import numpy as np
import pandas as pd

from kronostrading.data.base import OHLC_COLUMNS
from kronostrading.data.calendar import SessionCalendar
from kronostrading.models.base import Forecast, validate_history


class NaiveForecaster:
    """No-change forecast: every future bar equals the last close (single path)."""

    def __init__(self, calendar: SessionCalendar) -> None:
        self.calendar = calendar

    @property
    def name(self) -> str:
        return "naive"

    def predict(self, history: pd.DataFrame, horizon: int) -> Forecast:
        validate_history(history, min_rows=1)
        last_ts = pd.Timestamp(history.index[-1])
        last = float(history["close"].iloc[-1])
        paths = np.full((1, horizon, len(OHLC_COLUMNS)), last)
        return Forecast(
            self.name, last_ts, last, self.calendar.next_sessions(last_ts, horizon), paths
        )


class BootstrapForecaster:
    """Random walk built by resampling whole historical bars (i.i.d. bootstrap).

    Each sampled day contributes its open/high/low/close relative to the previous close, so
    paths keep realistic intraday ranges and the window's drift. It is the probabilistic
    baseline for calibration: Kronos must be better calibrated than this to add value.
    """

    def __init__(
        self, calendar: SessionCalendar, lookback: int = 250, n_paths: int = 50, seed: int = 42
    ) -> None:
        self.calendar = calendar
        self.lookback = lookback
        self.n_paths = n_paths
        self.seed = seed

    @property
    def name(self) -> str:
        return f"bootstrap{self.lookback}"

    def predict(self, history: pd.DataFrame, horizon: int) -> Forecast:
        validate_history(history, min_rows=3)
        window = history.iloc[-(self.lookback + 1) :]
        prev_close = window["close"].to_numpy()[:-1]
        bars = window[list(OHLC_COLUMNS)].to_numpy()[1:]
        rel = bars / prev_close[:, None]  # (days, 4) relative to previous close
        # Fixed seed per call: identical input -> identical output (needed by look-ahead tests).
        rng = np.random.default_rng(self.seed)
        picks = rng.integers(0, len(rel), size=(self.n_paths, horizon))
        sampled = rel[picks]  # (n, h, 4)
        close_growth = np.cumprod(sampled[:, :, 3], axis=1)
        last = float(window["close"].iloc[-1])
        prev = last * np.concatenate([np.ones((self.n_paths, 1)), close_growth[:, :-1]], axis=1)
        paths = sampled * prev[:, :, None]
        last_ts = pd.Timestamp(window.index[-1])
        return Forecast(
            self.name, last_ts, last, self.calendar.next_sessions(last_ts, horizon), paths
        )
