"""Exchange trading calendars, used to build Kronos' future timestamps and to find data gaps."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import pandas as pd


@lru_cache(maxsize=16)
def _get_calendar(code: str) -> Any:
    import exchange_calendars as xcals

    return xcals.get_calendar(code, start="2000-01-01")


class SessionCalendar:
    """Thin wrapper around exchange_calendars returning tz-naive session dates."""

    def __init__(self, code: str) -> None:
        self.code = code
        self._cal = _get_calendar(code)

    def is_session(self, day: pd.Timestamp) -> bool:
        return bool(self._cal.is_session(pd.Timestamp(day).normalize()))

    def next_sessions(self, after: pd.Timestamp, n: int) -> pd.DatetimeIndex:
        """The `n` sessions strictly after `after` (a date, session or not)."""
        if n < 1:
            raise ValueError("n must be >= 1")
        day = pd.Timestamp(after).normalize()
        first = self._cal.date_to_session(day, direction="next")
        if first == day:
            first = self._cal.next_session(day)
        sessions = self._cal.sessions_window(first, n)
        return pd.DatetimeIndex(sessions).tz_localize(None) if sessions.tz else sessions

    def sessions_in_range(self, start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
        sessions = self._cal.sessions_in_range(
            pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
        )
        return pd.DatetimeIndex(sessions).tz_localize(None) if sessions.tz else sessions

    def missing_sessions(self, index: pd.DatetimeIndex) -> pd.DatetimeIndex:
        """Sessions between the first and last date of `index` that have no bar."""
        if len(index) == 0:
            return pd.DatetimeIndex([])
        expected = self.sessions_in_range(index.min(), index.max())
        return expected.difference(index)
