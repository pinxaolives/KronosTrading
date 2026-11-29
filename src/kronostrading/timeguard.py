"""Point-in-time helpers: the only sanctioned way to hand history to a forecaster."""

from __future__ import annotations

import pandas as pd

from kronostrading.models.base import Forecast, Forecaster


class LookAheadError(AssertionError):
    """Data from after the decision time reached a forecaster."""


def history_until(bars: pd.DataFrame, decision_time: pd.Timestamp) -> pd.DataFrame:
    """Rows with timestamp <= decision_time (the decision is taken at that bar's close)."""
    hist = bars.loc[: pd.Timestamp(decision_time)]
    if len(hist) and hist.index.max() > decision_time:
        raise LookAheadError("history_until returned future rows")
    return hist


def forecast_at(
    forecaster: Forecaster, bars: pd.DataFrame, decision_time: pd.Timestamp, horizon: int
) -> Forecast:
    """Forecast as of `decision_time` using strictly point-in-time data."""
    hist = history_until(bars, decision_time)
    fc = forecaster.predict(hist, horizon)
    if fc.decision_time != hist.index.max():
        raise LookAheadError(
            f"forecast decision_time {fc.decision_time} != last history bar {hist.index.max()}"
        )
    return fc
