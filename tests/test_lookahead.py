"""Mandatory point-in-time tests.

Look-ahead: a forecast at t must not change if every bar after t is replaced by garbage.
Recursive: a forecast at t must not change with the amount of history loaded before the
model's window (inspired by freqtrade's lookahead-analysis / recursive-analysis).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from kronostrading.config import load_config
from kronostrading.data.calendar import SessionCalendar
from kronostrading.models import BootstrapForecaster, Forecaster, NaiveForecaster
from kronostrading.models.kronos_forecaster import KronosForecaster
from kronostrading.timeguard import LookAheadError, forecast_at, history_until
from tests.test_models import FakeKronosPredictor

DEFAULT = Path(__file__).resolve().parents[1] / "config" / "default.yaml"
LOOKBACK = 120

FACTORIES: dict[str, Callable[[SessionCalendar], Forecaster]] = {
    "naive": lambda cal: NaiveForecaster(cal),
    "bootstrap": lambda cal: BootstrapForecaster(cal, lookback=LOOKBACK, n_paths=25),
    "kronos_fake": lambda cal: KronosForecaster(
        load_config(DEFAULT).kronos.model_copy(update={"lookback": LOOKBACK, "n_paths": 5}),
        cal,
        predictor=FakeKronosPredictor(),
    ),
}


def poison_after(bars: pd.DataFrame, t: pd.Timestamp) -> pd.DataFrame:
    out = bars.copy()
    future = out.index > t
    rng = np.random.default_rng(99)
    out.loc[future, ["open", "high", "low", "close"]] = rng.uniform(1e3, 1e4, (future.sum(), 4))
    out.loc[future, "volume"] = 1e9
    return out


@pytest.mark.parametrize("name", list(FACTORIES))
@pytest.mark.parametrize("pos", [200, 350, 500])
def test_no_lookahead(name: str, pos: int, bars: pd.DataFrame, xetr: SessionCalendar) -> None:
    t = bars.index[pos]
    clean = forecast_at(FACTORIES[name](xetr), bars, t, 10)
    poisoned = forecast_at(FACTORIES[name](xetr), poison_after(bars, t), t, 10)
    np.testing.assert_array_equal(clean.paths, poisoned.paths)
    assert clean.decision_time == t


@pytest.mark.parametrize("name", list(FACTORIES))
def test_recursive_history_length_invariance(
    name: str, bars: pd.DataFrame, xetr: SessionCalendar
) -> None:
    t = bars.index[450]
    full = forecast_at(FACTORIES[name](xetr), bars, t, 10)
    # Only the window (plus one bar for returns) is kept before t.
    trimmed = bars.loc[:t].iloc[-(LOOKBACK + 1) :]
    short = forecast_at(FACTORIES[name](xetr), trimmed, t, 10)
    np.testing.assert_array_equal(full.paths, short.paths)


def test_history_until_excludes_future(bars: pd.DataFrame) -> None:
    t = bars.index[100]
    h = history_until(bars, t)
    assert h.index.max() == t and len(h) == 101


def test_forecast_at_rejects_leaky_forecaster(bars: pd.DataFrame, xetr: SessionCalendar) -> None:
    class Leaky:
        name = "leaky"

        def predict(self, history: pd.DataFrame, horizon: int):  # type: ignore[no-untyped-def]
            fc = NaiveForecaster(xetr).predict(history, horizon)
            return fc.__class__(
                fc.model,
                fc.decision_time + pd.Timedelta(days=1),
                fc.last_close,
                fc.index + pd.Timedelta(days=1),
                fc.paths,
            )

    with pytest.raises(LookAheadError):
        forecast_at(Leaky(), bars, bars.index[100], 5)
