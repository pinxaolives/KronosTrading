from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from kronostrading.data.calendar import SessionCalendar


def make_bars(n: int = 600, seed: int = 0, start: str = "2022-01-03") -> pd.DataFrame:
    """Synthetic but internally consistent daily OHLCV bars on XETR sessions."""
    cal = SessionCalendar("XETR")
    idx = cal.sessions_in_range(pd.Timestamp(start), pd.Timestamp(start) + pd.Timedelta(days=n * 2))
    idx = idx[:n]
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n)))
    open_ = np.r_[close[0], close[:-1]] * np.exp(rng.normal(0, 0.003, n))
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.01, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.01, n))
    vol = rng.integers(1_000, 50_000, n).astype(float)
    df = pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol}, index=idx
    )
    df.index.name = "timestamp"
    return df


@pytest.fixture
def bars() -> pd.DataFrame:
    return make_bars()


@pytest.fixture
def xetr() -> SessionCalendar:
    return SessionCalendar("XETR")
