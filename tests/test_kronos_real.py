"""Tests against the real Kronos model. Run on the server: `make test-kronos`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from kronostrading.config import load_config
from kronostrading.data.calendar import SessionCalendar
from kronostrading.data.sources import YFinanceSource
from kronostrading.timeguard import forecast_at
from tests.test_lookahead import poison_after

DEFAULT = Path(__file__).resolve().parents[1] / "config" / "default.yaml"

pytestmark = [pytest.mark.kronos, pytest.mark.network]


@pytest.fixture(scope="module")
def forecaster():  # type: ignore[no-untyped-def]
    pytest.importorskip("torch")
    from kronostrading.models.kronos_forecaster import KronosForecaster

    cfg = load_config(DEFAULT).kronos.model_copy(update={"n_paths": 8, "lookback": 256})
    return KronosForecaster(cfg, SessionCalendar("XETR"))


def test_real_kronos_paths_shape_and_spread(forecaster, bars: pd.DataFrame) -> None:  # type: ignore[no-untyped-def]
    fc = forecaster.predict(bars, 5)
    assert fc.paths.shape == (8, 5, 4)
    assert np.isfinite(fc.paths).all()
    # Independent sampling must give distinct paths (not the averaged sample_count output).
    assert np.ptp(fc.close_paths()[:, -1]) > 0


def test_real_kronos_is_deterministic_and_point_in_time(forecaster, bars: pd.DataFrame) -> None:  # type: ignore[no-untyped-def]
    t = bars.index[400]
    a = forecast_at(forecaster, bars, t, 5)
    b = forecast_at(forecaster, poison_after(bars, t), t, 5)
    np.testing.assert_allclose(a.paths, b.paths, rtol=1e-6)


@pytest.mark.network
def test_yahoo_reachable_for_configured_gold() -> None:
    inst = load_config(DEFAULT).instruments[0]
    df = YFinanceSource().fetch_daily(
        inst.data_symbol, datetime.now(UTC).date() - timedelta(days=30)
    )
    assert len(df) > 5
