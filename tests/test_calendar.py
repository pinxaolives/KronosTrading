from __future__ import annotations

import pandas as pd

from kronostrading.data.calendar import SessionCalendar


def test_next_sessions_skip_weekend(xetr: SessionCalendar) -> None:
    fri = pd.Timestamp("2025-06-13")
    nxt = xetr.next_sessions(fri, 3)
    assert list(nxt.strftime("%Y-%m-%d")) == ["2025-06-16", "2025-06-17", "2025-06-18"]
    assert nxt.tz is None


def test_next_sessions_strictly_after_and_from_non_session(xetr: SessionCalendar) -> None:
    sat = pd.Timestamp("2025-06-14")
    assert xetr.next_sessions(sat, 1)[0] == pd.Timestamp("2025-06-16")
    mon = pd.Timestamp("2025-06-16")
    assert xetr.next_sessions(mon, 1)[0] == pd.Timestamp("2025-06-17")


def test_christmas_is_not_a_session(xetr: SessionCalendar) -> None:
    nxt = xetr.next_sessions(pd.Timestamp("2025-12-19"), 10)
    assert pd.Timestamp("2025-12-25") not in nxt
    assert pd.Timestamp("2025-12-27") not in nxt  # Saturday


def test_missing_sessions(xetr: SessionCalendar) -> None:
    idx = xetr.sessions_in_range(pd.Timestamp("2025-03-03"), pd.Timestamp("2025-03-14"))
    gappy = idx.delete(4)
    assert list(xetr.missing_sessions(gappy)) == [idx[4]]
