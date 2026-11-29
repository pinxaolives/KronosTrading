from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from kronostrading.config import load_config
from kronostrading.data.base import DataSourceError, to_standard_frame
from kronostrading.data.cache import ParquetCache, merge_bars, overlap_matches
from kronostrading.data.cleaning import clean_ohlcv
from kronostrading.data.service import MarketData

DEFAULT = Path(__file__).resolve().parents[1] / "config" / "default.yaml"


class FakeSource:
    """Serves slices of a fixed frame; can be told to fail or to 'revise' history."""

    def __init__(self, name: str, frame: pd.DataFrame, fail: bool = False) -> None:
        self.name = name
        self.frame = frame
        self.fail = fail
        self.calls: list[tuple[date, date | None]] = []

    def fetch_daily(self, symbol: str, start: date, end: date | None = None) -> pd.DataFrame:
        self.calls.append((start, end))
        if self.fail:
            raise DataSourceError("boom")
        df = self.frame.loc[pd.Timestamp(start) :]
        if end is not None:
            df = df.loc[: pd.Timestamp(end)]
        return df.copy()


def test_to_standard_frame_handles_yahoo_style_tz_index() -> None:
    idx = pd.DatetimeIndex(["2025-01-02", "2025-01-03"]).tz_localize("Europe/Berlin")
    raw = pd.DataFrame(
        {"Open": [1.0, 2.0], "High": [1.0, 2.0], "Low": [1.0, 2.0], "Close": [1.0, 2.0]}, index=idx
    )
    out = to_standard_frame(raw)
    assert list(out.columns) == ["open", "high", "low", "close", "volume"]
    assert out.index.tz is None
    assert str(out.index[0].date()) == "2025-01-02"  # local session date kept


def test_clean_drops_and_counts_bad_bars(bars: pd.DataFrame) -> None:
    dirty = bars.copy()
    dirty.iloc[5, dirty.columns.get_loc("close")] = np.nan
    dirty.iloc[6, dirty.columns.get_loc("low")] = -1.0
    dirty.iloc[7, dirty.columns.get_loc("high")] = dirty.iloc[7]["low"] * 0.5  # high < low
    dirty = pd.concat([dirty, dirty.iloc[[10]]])  # duplicate date
    out, rep = clean_ohlcv(dirty)
    assert rep.missing_prices == 1
    assert rep.non_positive == 1
    assert rep.inconsistent == 1
    assert rep.duplicates == 1
    assert len(out) == len(bars) - 3
    assert out.index.is_monotonic_increasing and not out.index.has_duplicates


def test_cache_roundtrip_and_merge(tmp_path: Path, bars: pd.DataFrame) -> None:
    cache = ParquetCache(tmp_path)
    cache.save("yfinance", "4GLD.DE", bars.iloc[:100])
    loaded = cache.load("yfinance", "4GLD.DE")
    assert loaded is not None
    pd.testing.assert_frame_equal(loaded, bars.iloc[:100], check_freq=False)
    merged = merge_bars(loaded, bars.iloc[90:150])
    assert len(merged) == 150
    assert overlap_matches(loaded, bars.iloc[90:150])
    revised = bars.iloc[90:150].copy()
    revised["close"] *= 1.01
    assert not overlap_matches(loaded, revised)


def _cfg(tmp_path: Path) -> object:
    cfg = load_config(DEFAULT)
    data = cfg.data.model_copy(update={"cache_dir": tmp_path})
    return cfg.model_copy(update={"data": data})


def test_market_data_incremental_update(tmp_path: Path, bars: pd.DataFrame) -> None:
    cfg = _cfg(tmp_path)
    inst = cfg.instruments[0]  # type: ignore[attr-defined]
    src = FakeSource("yfinance", bars.iloc[:300])
    md = MarketData(cfg, sources={"yfinance": src})  # type: ignore[arg-type]
    first = md.update(inst)
    assert first.full_refetch and len(first.bars) == 300

    src.frame = bars  # new bars available
    second = md.update(inst)
    assert not second.full_refetch
    assert len(second.bars) == len(bars)
    assert second.missing_sessions == 0
    # The incremental call only asked for a recent window.
    assert pd.Timestamp(src.calls[-1][0]) > bars.index[250]


def test_market_data_refetches_when_adjusted_history_changes(
    tmp_path: Path, bars: pd.DataFrame
) -> None:
    cfg = _cfg(tmp_path)
    inst = cfg.instruments[0]  # type: ignore[attr-defined]
    src = FakeSource("yfinance", bars.iloc[:300])
    md = MarketData(cfg, sources={"yfinance": src})  # type: ignore[arg-type]
    md.update(inst)
    revised = bars.copy()
    revised[["open", "high", "low", "close"]] *= 0.98  # e.g. a dividend adjustment
    src.frame = revised
    res = md.update(inst)
    assert res.full_refetch
    assert res.bars["close"].iloc[0] == pytest.approx(revised["close"].iloc[0])


def test_market_data_falls_back_and_skips_stooq_without_symbol(
    tmp_path: Path, bars: pd.DataFrame
) -> None:
    cfg = _cfg(tmp_path)
    inst = cfg.instruments[0]  # type: ignore[attr-defined]
    assert inst.stooq_symbol is None
    yf = FakeSource("yfinance", bars, fail=True)
    stooq = FakeSource("stooq", bars)
    md = MarketData(cfg, sources={"yfinance": yf, "stooq": stooq})  # type: ignore[arg-type]
    with pytest.raises(DataSourceError, match="all sources failed"):
        md.update(inst)
    assert stooq.calls == []  # no stooq symbol configured -> not tried

    inst2 = inst.model_copy(update={"stooq_symbol": "4gld.de"})
    res = md.update(inst2)
    assert res.source == "stooq"
