"""Precompute point-in-time forecasts on a fixed grid of decision dates (resumable)."""

from __future__ import annotations

import time

import pandas as pd

from kronostrading.backtest.forecast_store import ForecastStore
from kronostrading.data.calendar import SessionCalendar
from kronostrading.logs import get_logger
from kronostrading.models.base import Forecast, Forecaster
from kronostrading.timeguard import forecast_at

log = get_logger("precompute")


def decision_grid(
    calendar: SessionCalendar, start: pd.Timestamp, end: pd.Timestamp, every: int
) -> pd.DatetimeIndex:
    """Every `every`-th exchange session from `start` to `end` (shared by all instruments)."""
    if every < 1:
        raise ValueError("every must be >= 1")
    sessions = calendar.sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))
    return pd.DatetimeIndex(sessions[::every])


def precompute_instrument(
    forecaster: Forecaster,
    store: ForecastStore,
    model_key: str,
    instrument_id: str,
    bars: pd.DataFrame,
    dates: pd.DatetimeIndex,
    horizon: int,
    min_history: int,
    flush_every: int = 10,
) -> int:
    """Forecast every grid date not yet in the store. Returns the number of new forecasts.

    A date is skipped if the instrument has no bar that day (holiday/gap in the data) or if
    fewer than `min_history` bars precede it. Results are flushed every `flush_every`
    forecasts so an interrupted run loses at most that many.
    """
    done = store.decision_times(model_key, instrument_id)
    available = set(pd.DatetimeIndex(bars.index))
    todo = [
        t
        for t in dates
        if t not in done
        and t in available
        and int(bars.index.searchsorted(t, "right")) >= min_history
    ]
    log.info(
        "precompute_start",
        model=model_key,
        instrument=instrument_id,
        todo=len(todo),
        already=len(done),
    )
    buffer: list[Forecast] = []
    written = 0
    t0 = time.perf_counter()
    for i, t in enumerate(todo, 1):
        buffer.append(forecast_at(forecaster, bars, t, horizon))
        if len(buffer) >= flush_every or i == len(todo):
            written += store.append(model_key, instrument_id, buffer)
            buffer = []
            elapsed = time.perf_counter() - t0
            log.info(
                "precompute_progress",
                model=model_key,
                instrument=instrument_id,
                done=i,
                total=len(todo),
                sec_per_forecast=round(elapsed / i, 2),
                eta_min=round(elapsed / i * (len(todo) - i) / 60, 1),
            )
    return written
