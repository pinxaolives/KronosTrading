"""Risk and return metrics on monthly equity curves."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd


def drawdown(equity: pd.Series) -> pd.Series:
    return equity / equity.cummax() - 1.0


@dataclass(frozen=True)
class Drawdown:
    depth: float  # negative fraction, e.g. -0.14
    peak: pd.Timestamp
    trough: pd.Timestamp
    recovered: pd.Timestamp | None  # first date back at the peak level, None if never

    @property
    def months_to_trough(self) -> int:
        return (self.trough.year - self.peak.year) * 12 + self.trough.month - self.peak.month

    def months_to_recover(self) -> int | None:
        if self.recovered is None:
            return None
        return (
            (self.recovered.year - self.trough.year) * 12 + self.recovered.month - self.trough.month
        )


def max_drawdown(
    equity: pd.Series,
    start: pd.Timestamp | str | None = None,
    end: pd.Timestamp | str | None = None,
) -> Drawdown:
    """Deepest peak-to-trough fall whose trough lies in [start, end].

    The peak is searched over the whole history up to the trough, so a window placed around
    a crisis still measures the fall from the true prior high.
    """
    eq = equity.dropna()
    dd = drawdown(eq)
    window = dd.loc[start:end] if (start is not None or end is not None) else dd
    if window.empty:
        raise ValueError("empty window")
    trough = pd.Timestamp(str(window.idxmin()))
    peak = pd.Timestamp(str(eq.loc[:trough].idxmax()))
    after = eq.loc[trough:]
    back = after[after >= eq.loc[peak]]
    recovered = pd.Timestamp(back.index[0]) if len(back) else None
    return Drawdown(float(window.min()), peak, trough, recovered)


def cagr(equity: pd.Series) -> float:
    eq = equity.dropna()
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    return float((eq.iloc[-1] / eq.iloc[0]) ** (1.0 / years) - 1.0) if years > 0 else float("nan")


def ann_vol(monthly_returns: pd.Series) -> float:
    return float(monthly_returns.std(ddof=1) * math.sqrt(12.0))


def calendar_year_returns(equity: pd.Series) -> pd.Series:
    """Returns per complete calendar year (needs the previous December's value)."""
    idx = pd.DatetimeIndex(equity.index)
    ye = equity.resample("YE").last()
    out = ye.pct_change().dropna()
    years = pd.DatetimeIndex(out.index).year
    first_full = int(idx[0].year) + (0 if idx[0].month == 12 else 1)
    keep = years >= first_full
    if idx[-1].month != 12:
        keep &= years < int(idx[-1].year)
    return pd.Series(out.to_numpy()[keep], index=years[keep], name="year_return")


def worst_rolling(equity: pd.Series, months: int) -> float:
    r = equity / equity.shift(months) - 1.0
    return float(r.min())


def period_return(levels: pd.Series, start: pd.Timestamp, end: pd.Timestamp) -> float:
    """Return of a level series between two month ends (nearest available on or before)."""
    a = levels.loc[:start]
    b = levels.loc[:end]
    if a.empty or b.empty:
        return float("nan")
    return float(b.iloc[-1] / a.iloc[-1] - 1.0)


def summary(equity: pd.Series) -> dict[str, float]:
    r = equity.pct_change().dropna()
    years = calendar_year_returns(equity)
    mdd = max_drawdown(equity)
    return {
        "cagr": cagr(equity),
        "vol": ann_vol(r),
        "max_dd": mdd.depth,
        "worst_12m": worst_rolling(equity, 12),
        "worst_year": float(years.min()) if len(years) else float("nan"),
        "neg_years": float((years < 0).sum()),
        "n_years": float(len(years)),
        "share_neg_years": float((years < 0).mean()) if len(years) else float("nan"),
    }


def levels_from_returns(r: pd.Series) -> pd.Series:
    """Cumulative level (starting at 1 one period before the first return)."""
    lv = (1.0 + r).cumprod()
    start = pd.Series([1.0], index=[r.index[0] - pd.offsets.MonthEnd(1)])
    out: pd.Series = pd.concat([start, lv]).rename("value")
    return out


def tracking(proxy_r: pd.Series, actual_r: pd.Series) -> dict[str, float]:
    """How well a proxy reproduces an actual fund over their common months."""
    df = pd.concat([proxy_r, actual_r], axis=1, keys=["proxy", "actual"]).dropna()
    if len(df) < 6:
        return {
            "n": float(len(df)),
            "corr": float("nan"),
            "diff_ann": float("nan"),
            "te": float("nan"),
        }
    d = df["actual"] - df["proxy"]
    return {
        "n": float(len(df)),
        "corr": float(df["proxy"].corr(df["actual"])),
        "diff_ann": float(d.mean() * 12.0),
        "te": float(d.std(ddof=1) * np.sqrt(12.0)),
    }
