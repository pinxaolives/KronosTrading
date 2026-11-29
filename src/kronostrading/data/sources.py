"""Concrete daily data sources: Yahoo Finance (yfinance) and Stooq."""

from __future__ import annotations

import io
from datetime import date, timedelta

import httpx
import pandas as pd

from kronostrading.data.base import DataSource, DataSourceError, to_standard_frame


class YFinanceSource:
    """Yahoo Finance via yfinance (unofficial API; fine for research, may block server IPs).

    Prices are split/dividend adjusted (auto_adjust=True), which is what a backtest needs.
    Adjusted history can change retroactively; the cache detects that and refetches.
    """

    name = "yfinance"

    def fetch_daily(self, symbol: str, start: date, end: date | None = None) -> pd.DataFrame:
        import yfinance as yf

        # yfinance treats `end` as exclusive.
        end_excl = (end + timedelta(days=1)).isoformat() if end else None
        try:
            raw = yf.Ticker(symbol).history(
                start=start.isoformat(),
                end=end_excl,
                interval="1d",
                auto_adjust=True,
                actions=False,
                raise_errors=True,
            )
        except Exception as exc:
            raise DataSourceError(f"yfinance failed for {symbol}: {exc}") from exc
        if raw is None or raw.empty:
            raise DataSourceError(f"yfinance returned no data for {symbol}")
        return to_standard_frame(raw)


class StooqSource:
    """Stooq daily CSV download. Symbols use Stooq's own convention (e.g. 'spy.us')."""

    name = "stooq"
    url = "https://stooq.com/q/d/l/"

    def __init__(self, timeout: float = 30.0) -> None:
        self._timeout = timeout

    def fetch_daily(self, symbol: str, start: date, end: date | None = None) -> pd.DataFrame:
        params = {"s": symbol.lower(), "i": "d", "d1": start.strftime("%Y%m%d")}
        if end is not None:
            params["d2"] = end.strftime("%Y%m%d")
        try:
            resp = httpx.get(self.url, params=params, timeout=self._timeout)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise DataSourceError(f"stooq request failed for {symbol}: {exc}") from exc
        text = resp.text.strip()
        if not text or not text.lower().startswith("date"):
            raise DataSourceError(f"stooq returned no CSV for {symbol}: {text[:80]!r}")
        raw = pd.read_csv(io.StringIO(text), parse_dates=["Date"], index_col="Date")
        if raw.empty:
            raise DataSourceError(f"stooq returned an empty file for {symbol}")
        return to_standard_frame(raw)


def build_source(name: str) -> DataSource:
    if name == "yfinance":
        return YFinanceSource()
    if name == "stooq":
        return StooqSource()
    raise DataSourceError(f"data source '{name}' is not implemented")
