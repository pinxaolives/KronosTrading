"""MarketData: fetch with fallback sources, clean, cache incrementally."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from kronostrading.config.settings import AppConfig, Instrument
from kronostrading.data.base import DataSource, DataSourceError
from kronostrading.data.cache import ParquetCache, merge_bars, overlap_matches
from kronostrading.data.calendar import SessionCalendar
from kronostrading.data.cleaning import CleaningReport, clean_ohlcv
from kronostrading.data.sources import build_source
from kronostrading.logs import get_logger

log = get_logger("data")

# Refetch this many calendar days before the last cached bar to verify the overlap.
_OVERLAP_DAYS = 14


@dataclass(frozen=True)
class FetchResult:
    instrument_id: str
    source: str
    symbol: str
    bars: pd.DataFrame
    report: CleaningReport | None
    missing_sessions: int
    full_refetch: bool


class MarketData:
    def __init__(
        self,
        cfg: AppConfig,
        sources: dict[str, DataSource] | None = None,
        cache: ParquetCache | None = None,
    ) -> None:
        self.cfg = cfg
        self.cache = cache or ParquetCache(cfg.data.cache_dir)
        self._sources = sources or {}

    def _source(self, name: str) -> DataSource:
        if name not in self._sources:
            self._sources[name] = build_source(name)
        return self._sources[name]

    def _candidates(self, inst: Instrument) -> list[tuple[str, str]]:
        """(source, symbol) pairs to try in order."""
        order = [self.cfg.data.primary_source, *self.cfg.data.fallback_sources]
        out: list[tuple[str, str]] = []
        for name in dict.fromkeys(order):
            if name == "stooq":
                if inst.stooq_symbol:
                    out.append((name, inst.stooq_symbol))
            else:
                out.append((name, inst.data_symbol))
        return out

    def cached(self, inst: Instrument) -> pd.DataFrame | None:
        for name, symbol in self._candidates(inst):
            df = self.cache.load(name, symbol)
            if df is not None and not df.empty:
                return df
        return None

    def update(self, inst: Instrument, end: date | None = None) -> FetchResult:
        """Bring the cache up to date for one instrument, trying sources in order."""
        errors: list[str] = []
        for name, symbol in self._candidates(inst):
            try:
                return self._update_from(inst, name, symbol, end)
            except DataSourceError as exc:
                log.warning("source_failed", instrument=inst.id, source=name, error=str(exc))
                errors.append(f"{name}: {exc}")
        raise DataSourceError(f"all sources failed for {inst.id}: {'; '.join(errors)}")

    def _update_from(
        self, inst: Instrument, name: str, symbol: str, end: date | None
    ) -> FetchResult:
        src = self._source(name)
        old = self.cache.load(name, symbol)
        full = old is None or old.empty
        report: CleaningReport | None = None
        if not full:
            assert old is not None
            since = (old.index.max() - timedelta(days=_OVERLAP_DAYS)).date()
            fresh, report = clean_ohlcv(src.fetch_daily(symbol, since, end))
            if overlap_matches(old, fresh):
                bars = merge_bars(old, fresh)
            else:
                log.info("adjusted_history_revised", instrument=inst.id, source=name)
                full = True
        if full:
            bars, report = clean_ohlcv(src.fetch_daily(symbol, self.cfg.data.history_start, end))
        self.cache.save(name, symbol, bars)
        missing = SessionCalendar(inst.calendar).missing_sessions(pd.DatetimeIndex(bars.index))
        log.info(
            "bars_updated",
            instrument=inst.id,
            source=name,
            symbol=symbol,
            rows=len(bars),
            first=str(bars.index.min().date()),
            last=str(bars.index.max().date()),
            dropped=report.dropped if report else 0,
            missing_sessions=len(missing),
            full_refetch=full,
        )
        return FetchResult(inst.id, name, symbol, bars, report, len(missing), full)
