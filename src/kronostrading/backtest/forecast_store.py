"""Parquet store of precomputed forecasts: compute once (CPU server or rented GPU), reuse.

One file per (model key, instrument). Each row is one forecast: decision time, last close,
the future session index and the sampled OHLC paths flattened to float32.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from kronostrading.data.base import OHLC_COLUMNS
from kronostrading.models.base import Forecast

_SCHEMA = pa.schema(
    [
        ("decision_time", pa.timestamp("ns")),
        ("last_close", pa.float64()),
        ("n_paths", pa.int32()),
        ("horizon", pa.int32()),
        ("index", pa.list_(pa.timestamp("ns"))),
        ("paths", pa.list_(pa.float32())),
    ]
)


class ForecastStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def path(self, model_key: str, instrument_id: str) -> Path:
        safe = model_key.replace("/", "_").replace(":", "_")
        return self.root / safe / f"{instrument_id}.parquet"

    def _read_table(self, model_key: str, instrument_id: str) -> pa.Table | None:
        p = self.path(model_key, instrument_id)
        return pq.read_table(p, schema=_SCHEMA) if p.exists() else None

    def decision_times(self, model_key: str, instrument_id: str) -> set[pd.Timestamp]:
        table = self._read_table(model_key, instrument_id)
        if table is None:
            return set()
        return {pd.Timestamp(t) for t in table.column("decision_time").to_pylist()}

    def append(self, model_key: str, instrument_id: str, forecasts: Iterable[Forecast]) -> int:
        """Add forecasts, replacing any existing row with the same decision time."""
        rows = list(forecasts)
        if not rows:
            return 0
        new = pa.Table.from_pydict(
            {
                "decision_time": [f.decision_time.to_datetime64() for f in rows],
                "last_close": [f.last_close for f in rows],
                "n_paths": [f.n_paths for f in rows],
                "horizon": [f.horizon for f in rows],
                "index": [list(f.index.to_numpy()) for f in rows],
                "paths": [f.paths.astype(np.float32).ravel() for f in rows],
            },
            schema=_SCHEMA,
        )
        old = self._read_table(model_key, instrument_id)
        if old is not None:
            replaced = pa.array([f.decision_time.to_datetime64() for f in rows])
            keep = pc.invert(pc.is_in(old.column("decision_time"), value_set=replaced))
            new = pa.concat_tables([old.filter(keep), new])
        new = new.sort_by("decision_time")
        p = self.path(model_key, instrument_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        pq.write_table(new, tmp)
        tmp.replace(p)  # atomic: an interrupted run never leaves a half-written file
        return len(rows)

    def load(self, model_key: str, instrument_id: str, model_name: str = "") -> list[Forecast]:
        table = self._read_table(model_key, instrument_id)
        if table is None:
            return []
        out: list[Forecast] = []
        for rec in table.to_pylist():
            n, h = int(rec["n_paths"]), int(rec["horizon"])
            paths = np.asarray(rec["paths"], dtype=np.float64).reshape(n, h, len(OHLC_COLUMNS))
            out.append(
                Forecast(
                    model=model_name or model_key,
                    decision_time=pd.Timestamp(rec["decision_time"]),
                    last_close=float(rec["last_close"]),
                    index=pd.DatetimeIndex(rec["index"]),
                    paths=paths,
                )
            )
        return out
