"""Free monthly/daily data sources with a local CSV cache: MSCI index levels, FRED, Yahoo.

Every loader reads the cache first. It goes to the network when the cache is missing, when
`refresh=True`, or when the cache is older than `max_age_hours`. If the network fails and a
cache exists, the cache is returned (stale data beats no data; callers can show its date).
FRED does not answer from every network (it times out from some home connections): its cache
can be filled elsewhere (e.g. on the server) and copied in.
"""

from __future__ import annotations

import io
import re
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pandas as pd

from kronostrading.logs import get_logger

log = get_logger("policy.series")

MSCI_URL = "https://app2.msci.com/products/service/index/indexmaster/getLevelDataForGraph"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
_UA = {"User-Agent": "Mozilla/5.0 (research script)"}


class SeriesError(RuntimeError):
    pass


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


def _read_cache(path: Path) -> pd.Series | None:
    if not path.exists():
        return None
    df = pd.read_csv(path, index_col=0, parse_dates=True)
    s = df.iloc[:, 0].astype(float)
    s.index = pd.DatetimeIndex(s.index)
    return s.dropna()


def _write_cache(path: Path, s: pd.Series) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    s.rename("value").to_frame().to_csv(tmp)
    tmp.replace(path)


def cache_age_hours(path: Path) -> float | None:
    return (time.time() - path.stat().st_mtime) / 3600.0 if path.exists() else None


def _cached(
    path: Path,
    fetch: Callable[[], pd.Series],
    refresh: bool,
    max_age_hours: float | None,
    what: str,
) -> pd.Series:
    cached = _read_cache(path)
    age = cache_age_hours(path)
    fresh = age is not None and (max_age_hours is None or age <= max_age_hours)
    if cached is not None and fresh and not refresh:
        return cached
    try:
        s = fetch()
    except SeriesError as exc:
        if cached is not None:
            log.warning(
                "using_stale_cache", what=what, age_hours=round(age or 0.0, 1), error=str(exc)
            )
            return cached
        raise
    _write_cache(path, s)
    return s


def month_end(s: pd.Series) -> pd.Series:
    """Last observation of each calendar month, indexed at the month end."""
    out = s.dropna().resample("ME").last().dropna()
    out.index = pd.DatetimeIndex(out.index)
    return out


def parse_msci(payload: dict[str, object]) -> pd.Series:
    indexes = payload.get("indexes")
    if not isinstance(indexes, dict) or not indexes.get("INDEX_LEVELS"):
        raise SeriesError(f"MSCI returned no levels: {str(payload)[:200]}")
    rows = indexes["INDEX_LEVELS"]
    s = pd.Series(
        {pd.Timestamp(str(r["calc_date"])): float(r["level_eod"]) for r in rows},
        name="value",
    ).sort_index()
    s.index = pd.DatetimeIndex(s.index) + pd.offsets.MonthEnd(0)
    return s


def msci_path(code: str, cache_dir: Path, currency: str = "EUR", variant: str = "NETR") -> Path:
    return cache_dir / "msci" / f"{_safe(code)}_{currency}_{variant}.csv"


def msci_monthly(
    code: str,
    cache_dir: Path,
    currency: str = "EUR",
    variant: str = "NETR",
    refresh: bool = False,
    max_age_hours: float | None = None,
) -> pd.Series:
    """MSCI end-of-month index levels (e.g. 990100 World, NETR = net total return)."""

    def fetch() -> pd.Series:
        params = {
            "currency_symbol": currency,
            "index_variant": variant,
            "start_date": "19991231",
            "end_date": pd.Timestamp.today().strftime("%Y%m%d"),
            "data_frequency": "END_OF_MONTH",
            "index_codes": code,
        }
        try:
            resp = httpx.get(MSCI_URL, params=params, headers=_UA, timeout=30)
            resp.raise_for_status()
            s = parse_msci(resp.json())
        except (httpx.HTTPError, ValueError) as exc:
            raise SeriesError(f"MSCI request failed for {code}: {exc}") from exc
        log.info("msci_fetched", code=code, rows=len(s), first=str(s.index[0].date()))
        return s

    return _cached(
        msci_path(code, cache_dir, currency, variant), fetch, refresh, max_age_hours, code
    )


def parse_fred_csv(text: str) -> pd.Series:
    df = pd.read_csv(io.StringIO(text), index_col=0, parse_dates=True, na_values=["."])
    if df.empty:
        raise SeriesError("FRED returned an empty file")
    s = pd.to_numeric(df.iloc[:, 0], errors="coerce").dropna()
    s.index = pd.DatetimeIndex(s.index)
    return s.rename("value")


def fred_path(series_id: str, cache_dir: Path) -> Path:
    return cache_dir / "fred" / f"{_safe(series_id)}.csv"


def fred_series(
    series_id: str,
    cache_dir: Path,
    refresh: bool = False,
    max_age_hours: float | None = None,
) -> pd.Series:
    path = fred_path(series_id, cache_dir)

    def fetch() -> pd.Series:
        try:
            resp = httpx.get(FRED_URL, params={"id": series_id}, timeout=20)
            resp.raise_for_status()
            return parse_fred_csv(resp.text)
        except (httpx.HTTPError, ValueError) as exc:
            raise SeriesError(
                f"FRED request failed for {series_id} ({exc}); fill {path} from a machine that "
                "can reach FRED"
            ) from exc

    return _cached(path, fetch, refresh, max_age_hours, series_id)


def yahoo_path(symbol: str, cache_dir: Path) -> Path:
    return cache_dir / "yahoo" / f"{_safe(symbol)}.csv"


def yahoo_close(
    symbol: str,
    cache_dir: Path,
    refresh: bool = False,
    max_age_hours: float | None = None,
) -> pd.Series:
    """Daily adjusted close from Yahoo (funds by Morningstar-style id, ETFs, indices, FX)."""

    def fetch() -> pd.Series:
        import yfinance as yf

        try:
            raw = yf.Ticker(symbol).history(period="max", auto_adjust=True, actions=False)
        except Exception as exc:  # yfinance raises many exception types
            raise SeriesError(f"Yahoo request failed for {symbol}: {exc}") from exc
        if raw is None or raw.empty:
            raise SeriesError(f"Yahoo returned no data for {symbol}")
        s: pd.Series = raw["Close"].astype(float)
        idx = pd.DatetimeIndex(s.index)
        s.index = idx.tz_localize(None) if idx.tz is not None else idx
        return s.rename("value")

    return _cached(yahoo_path(symbol, cache_dir), fetch, refresh, max_age_hours, symbol)
