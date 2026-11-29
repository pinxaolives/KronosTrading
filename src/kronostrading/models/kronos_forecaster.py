"""Kronos wrapper exposing the common Forecaster interface with multiple sampled paths.

Kronos' own `sample_count` averages the sampled paths internally (see
third_party/Kronos/model/kronos.py, auto_regressive_inference), so it cannot give a
distribution. Instead we call the public `predict_batch` with the same window repeated
n times: each batch row is sampled independently, yielding n distinct paths.
"""

from __future__ import annotations

import importlib
import random
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from kronostrading.config.settings import KronosConfig
from kronostrading.data.base import OHLC_COLUMNS, OHLCV_COLUMNS
from kronostrading.data.calendar import SessionCalendar
from kronostrading.logs import get_logger
from kronostrading.models.base import Forecast, validate_history

log = get_logger("kronos")

KRONOS_ROOT = Path(__file__).resolve().parents[3] / "third_party" / "Kronos"


def _seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    try:
        import torch

        torch.manual_seed(seed)
    except ImportError:  # predictor injected in tests, torch not installed
        pass


def load_kronos_predictor(cfg: KronosConfig, kronos_root: Path = KRONOS_ROOT) -> Any:
    """Load tokenizer + model from Hugging Face (pinned revisions) and build a KronosPredictor."""
    if not (kronos_root / "model" / "kronos.py").exists():
        raise FileNotFoundError(
            f"Kronos sources not found at {kronos_root}; run `git submodule update --init`"
        )
    root = str(kronos_root)
    if root not in sys.path:
        sys.path.insert(0, root)
    module = importlib.import_module("model")
    # Kronos' package is called `model`, a generic name: make sure we got the right one.
    if not str(Path(module.__file__ or "").resolve()).startswith(str(kronos_root.resolve())):
        raise ImportError(f"'model' resolved to {module.__file__}, not the Kronos submodule")

    tokenizer = module.KronosTokenizer.from_pretrained(
        cfg.tokenizer_id, revision=cfg.tokenizer_revision
    )
    model = module.Kronos.from_pretrained(cfg.model_id, revision=cfg.model_revision)
    tokenizer.eval()
    model.eval()
    device = None if cfg.device == "auto" else cfg.device
    predictor = module.KronosPredictor(model, tokenizer, device=device, max_context=cfg.max_context)
    log.info("kronos_loaded", model=cfg.model_id, device=predictor.device)
    return predictor


class KronosForecaster:
    def __init__(
        self, cfg: KronosConfig, calendar: SessionCalendar, predictor: Any | None = None
    ) -> None:
        self.cfg = cfg
        self.calendar = calendar
        self._predictor = predictor

    @property
    def name(self) -> str:
        return f"kronos:{self.cfg.model_id.split('/')[-1]}"

    @property
    def predictor(self) -> Any:
        if self._predictor is None:
            self._predictor = load_kronos_predictor(self.cfg)
        return self._predictor

    def predict(self, history: pd.DataFrame, horizon: int) -> Forecast:
        validate_history(history, min_rows=2)
        window = history.iloc[-self.cfg.lookback :]
        last_ts = pd.Timestamp(window.index[-1])
        future = self.calendar.next_sessions(last_ts, horizon)

        x_df = window[list(OHLCV_COLUMNS)].reset_index(drop=True)
        x_ts = pd.Series(window.index, name="timestamps")
        y_ts = pd.Series(future, name="timestamps")

        # Re-seed on every call so identical input gives identical output.
        _seed_everything(self.cfg.seed)
        paths: list[np.ndarray] = []
        remaining = self.cfg.n_paths
        while remaining > 0:
            b = min(remaining, self.cfg.batch_size)
            preds = self.predictor.predict_batch(
                df_list=[x_df] * b,
                x_timestamp_list=[x_ts] * b,
                y_timestamp_list=[y_ts] * b,
                pred_len=horizon,
                T=self.cfg.temperature,
                top_p=self.cfg.top_p,
                sample_count=1,
                verbose=False,
            )
            paths.extend(p[list(OHLC_COLUMNS)].to_numpy(dtype="float64") for p in preds)
            remaining -= b

        return Forecast(
            model=self.name,
            decision_time=last_ts,
            last_close=float(window["close"].iloc[-1]),
            index=future,
            paths=np.stack(paths),
        )
