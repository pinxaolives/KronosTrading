from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from kronostrading.config import load_config
from kronostrading.data.calendar import SessionCalendar
from kronostrading.models import BootstrapForecaster, Forecast, NaiveForecaster
from kronostrading.models.kronos_forecaster import KronosForecaster
from kronostrading.reports.plots import plot_forecast

DEFAULT = Path(__file__).resolve().parents[1] / "config" / "default.yaml"


class FakeKronosPredictor:
    """Mimics KronosPredictor.predict_batch. Output depends only on the inputs it receives
    (window mean, last close, row number, call count), so leaks are detectable."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def predict_batch(self, **kw: Any) -> list[pd.DataFrame]:
        self.calls.append(kw)
        out = []
        for i, (df, y_ts) in enumerate(zip(kw["df_list"], kw["y_timestamp_list"], strict=True)):
            base = float(df["close"].iloc[-1])
            drift = float(df["close"].mean()) / base - 1.0
            steps = np.arange(1, kw["pred_len"] + 1)
            close = base * (1 + drift * 0.01 * steps + 0.001 * (i - 2))
            frame = pd.DataFrame(
                {
                    "open": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "close": close,
                    "volume": 1.0,
                    "amount": 1.0,
                },
                index=y_ts,
            )
            out.append(frame)
        return out


def _kronos_cfg(**update: Any) -> Any:
    return load_config(DEFAULT).kronos.model_copy(update=update)


def test_forecast_rejects_index_not_after_decision() -> None:
    idx = pd.DatetimeIndex(["2025-01-02"])
    with pytest.raises(ValueError, match="after decision_time"):
        Forecast("x", pd.Timestamp("2025-01-02"), 1.0, idx, np.ones((1, 1, 4)))


def test_naive(bars: pd.DataFrame, xetr: SessionCalendar) -> None:
    fc = NaiveForecaster(xetr).predict(bars, 5)
    assert fc.n_paths == 1 and fc.horizon == 5
    assert fc.expected_return() == 0.0
    assert fc.index[0] > bars.index[-1]


def test_bootstrap_shape_determinism_and_bar_consistency(
    bars: pd.DataFrame, xetr: SessionCalendar
) -> None:
    f = BootstrapForecaster(xetr, lookback=100, n_paths=30, seed=1)
    a, b = f.predict(bars, 10), f.predict(bars, 10)
    assert a.paths.shape == (30, 10, 4)
    np.testing.assert_array_equal(a.paths, b.paths)
    o, h, lo, c = (a.paths[..., k] for k in range(4))
    assert (h >= np.maximum(o, c) - 1e-9).all() and (lo <= np.minimum(o, c) + 1e-9).all()
    assert 0.0 <= a.prob_up() <= 1.0
    q = a.close_quantiles()
    assert (q["q10"] <= q["q90"]).all()


def test_kronos_wrapper_batches_repeated_window(bars: pd.DataFrame, xetr: SessionCalendar) -> None:
    pred = FakeKronosPredictor()
    cfg = _kronos_cfg(n_paths=7, batch_size=3, lookback=64)
    fc = KronosForecaster(cfg, xetr, predictor=pred).predict(bars, 6)

    assert fc.paths.shape == (7, 6, 4)
    assert [len(c["df_list"]) for c in pred.calls] == [3, 3, 1]
    call = pred.calls[0]
    assert call["sample_count"] == 1 and call["pred_len"] == 6
    x = call["df_list"][0]
    assert list(x.columns) == ["open", "high", "low", "close", "volume"]
    assert len(x) == 64  # truncated to lookback
    np.testing.assert_allclose(x["close"].to_numpy(), bars["close"].iloc[-64:].to_numpy())
    assert list(call["x_timestamp_list"][0]) == list(bars.index[-64:])
    assert list(call["y_timestamp_list"][0]) == list(xetr.next_sessions(bars.index[-1], 6))
    assert fc.decision_time == bars.index[-1]
    assert fc.last_close == pytest.approx(bars["close"].iloc[-1])


def test_plot_forecast_writes_png(
    bars: pd.DataFrame, xetr: SessionCalendar, tmp_path: Path
) -> None:
    hist, actual = bars.iloc[:-10], bars.iloc[-10:]
    fc = BootstrapForecaster(xetr, n_paths=20).predict(hist, 10)
    out = plot_forecast(hist, fc, tmp_path / "f.png", actual=actual, title="test")
    assert out.exists() and out.stat().st_size > 10_000
