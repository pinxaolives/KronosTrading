"""Monthly return proxies for assets with short or no public history.

All functions take and return monthly series indexed at month ends. Rates are in percent
per year (as FRED publishes them); returns are simple monthly returns.
"""

from __future__ import annotations

import pandas as pd


def returns(levels: pd.Series) -> pd.Series:
    """Simple period returns of a level series (first period dropped)."""
    return levels.pct_change().dropna()


def cash_return(rate_pct: pd.Series, fee_pct: float = 0.0) -> pd.Series:
    """Money-market-like return earned over month t at the rate observed at the end of t-1."""
    r = (rate_pct.shift(1) - fee_pct) / 1200.0
    return r.dropna()


def synthetic_bond_return(yield_pct: pd.Series, duration: float) -> pd.Series:
    """Constant-duration bond: carry at last month's yield minus duration x yield change.

    A first-order approximation (no convexity, no roll-down); fine for short duration.
    """
    y = yield_pct / 100.0
    r = y.shift(1) / 12.0 - duration * (y - y.shift(1))
    return r.dropna()


def interpolate_yield(short_pct: pd.Series, long_pct: pd.Series, weight_long: float) -> pd.Series:
    """Rough yield for an intermediate maturity: short + w x (long - short)."""
    df = pd.concat([short_pct, long_pct], axis=1).dropna()
    return (df.iloc[:, 0] + weight_long * (df.iloc[:, 1] - df.iloc[:, 0])).rename("value")


def hedged_return(
    foreign_ret: pd.Series, dom_rate_pct: pd.Series, for_rate_pct: pd.Series
) -> pd.Series:
    """Return of a foreign-currency asset hedged into the domestic currency with 1-month
    forwards: local return plus the short-rate differential (covered interest parity)."""
    # Rates may be published a month later than the asset: carry the last known rate forward.
    idx = foreign_ret.index.union(dom_rate_pct.index).union(for_rate_pct.index)
    dom = dom_rate_pct.reindex(idx).ffill()
    fgn = for_rate_pct.reindex(idx).ffill()
    diff = ((dom.shift(1) - fgn.shift(1)) / 1200.0).reindex(foreign_ret.index)
    df = pd.concat([foreign_ret, diff], axis=1).dropna()
    return (df.iloc[:, 0] + df.iloc[:, 1]).rename("value")


def in_currency(levels_foreign: pd.Series, fx_foreign_per_dom: pd.Series) -> pd.Series:
    """Convert a level series priced in a foreign currency into the domestic one.

    fx_foreign_per_dom: units of foreign currency per one domestic unit (e.g. USD per EUR).
    """
    df = pd.concat([levels_foreign, fx_foreign_per_dom], axis=1).dropna()
    return (df.iloc[:, 0] / df.iloc[:, 1]).rename("value")


def splice(primary: pd.Series, fallback: pd.Series) -> pd.Series:
    """Use `primary` returns where they exist and `fallback` returns before them."""
    if primary.empty:
        return fallback.copy()
    start = primary.index[0]
    head = fallback[fallback.index < start]
    out: pd.Series = pd.concat([head, primary]).sort_index().rename("value")
    return out


def blend(parts: dict[str, tuple[float, pd.Series]]) -> pd.Series:
    """Fixed-weight monthly blend of return series (rebalanced every month)."""
    df = pd.concat({k: s for k, (_, s) in parts.items()}, axis=1).dropna()
    w = pd.Series({k: w for k, (w, _) in parts.items()})
    return (df * w).sum(axis=1).rename("value")
