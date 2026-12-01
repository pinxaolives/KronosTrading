"""Standard library of monthly EUR return series used by the validation and the dashboard.

Names (columns of `standard_returns`):
- World, EMU, Japan, EM, Value, EqualW, MinVol, ACWI: MSCI net total return indices in EUR.
- Gold: gold in EUR, unhedged (COMEX front month / USD per EUR).
- GoldH: gold hedged into EUR (XAD1 since 2010, synthetic before: USD return + rate gap).
- Cash: euro money market (3m interbank, then ECB deposit rate, minus 0.15 %/yr).
- Bond: euro government 1-3y (IBGS since 2008, synthetic constant-duration bond before).
- BondAll: euro government, all maturities (EUNH, since 2009).
- InflShort: short US TIPS hedged into EUR (STIP since 2010, Bond before).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from kronostrading.policy import proxies as px
from kronostrading.policy.series import fred_series, month_end, msci_monthly, yahoo_close

MSCI_CODES: dict[str, str] = {
    "World": "990100",
    "EMU": "106400",
    "Japan": "939200",
    "EM": "891800",
    "Value": "705130",
    "EqualW": "129857",
    "MinVol": "700491",
    "ACWI": "892400",
}

DESCRIPTIONS: dict[str, str] = {
    "World": "MSCI World (net, EUR)",
    "EMU": "MSCI EMU (net, EUR)",
    "Japan": "MSCI Japan (net, EUR)",
    "EM": "MSCI Emerging Markets (net, EUR)",
    "Value": "MSCI World (Enhanced) Value (net, EUR)",
    "EqualW": "MSCI World Equal Weighted (net, EUR)",
    "MinVol": "MSCI World Minimum Volatility (net, EUR)",
    "ACWI": "MSCI ACWI (net, EUR)",
    "Gold": "Or en EUR, sense cobrir",
    "GoldH": "Or cobert a EUR",
    "Cash": "Monetari EUR",
    "Bond": "Bons de govern EUR 1-3 anys",
    "BondAll": "Bons de govern EUR, tots els venciments",
    "InflShort": "Bons lligats a la inflació curts, coberts a EUR",
}


@dataclass
class MarketData:
    returns: pd.DataFrame  # monthly simple returns, month-end index
    levels: dict[str, pd.Series]  # month-end levels for the MSCI indices and gold in EUR
    eur_rate: pd.Series  # % per year, month end
    gold_eur_daily: pd.Series


def _fred_m(sid: str, cache: Path, how: str, max_age: float | None) -> pd.Series:
    s = fred_series(sid, cache, max_age_hours=max_age)
    g = s.resample("ME")
    out = g.mean() if how == "mean" else g.last()
    return out.dropna()


def gold_eur_daily(cache: Path, max_age_hours: float | None = None) -> pd.Series:
    gold = yahoo_close("GC=F", cache, max_age_hours=max_age_hours)
    fx = yahoo_close("EURUSD=X", cache, max_age_hours=max_age_hours)
    df = pd.concat([gold, fx], axis=1, keys=["g", "fx"]).dropna()
    return (df["g"] / df["fx"]).rename("value")


def standard_returns(
    cache: Path,
    end: pd.Timestamp | None = None,
    max_age_hours: float | None = None,
    fred_max_age_hours: float | None = None,
) -> MarketData:
    """Build every standard series. `max_age_hours` controls how often Yahoo/MSCI are re-read."""
    levels = {k: msci_monthly(c, cache, max_age_hours=max_age_hours) for k, c in MSCI_CODES.items()}
    rets: dict[str, pd.Series] = {k: px.returns(v) for k, v in levels.items()}

    usd_per_eur = _fred_m("DEXUSEU", cache, "last", fred_max_age_hours)
    gold_usd = month_end(yahoo_close("GC=F", cache, max_age_hours=max_age_hours))
    gold_eur = px.in_currency(gold_usd, usd_per_eur)
    # Months after the last FRED FX value: use Yahoo EURUSD.
    fx_y = month_end(yahoo_close("EURUSD=X", cache, max_age_hours=max_age_hours))
    extra = px.in_currency(gold_usd, fx_y)
    gold_eur = pd.concat([gold_eur, extra[extra.index > gold_eur.index[-1]]]).sort_index()
    levels["Gold"] = gold_eur
    rets["Gold"] = px.returns(gold_eur)

    eur3m = _fred_m("IR3TIB01EZM156N", cache, "last", fred_max_age_hours)
    dfr = _fred_m("ECBDFR", cache, "mean", fred_max_age_hours)
    eur_rate = pd.concat([eur3m, dfr[dfr.index > eur3m.index[-1]]]).sort_index()
    usd_rate = _fred_m("TB3MS", cache, "last", fred_max_age_hours)
    rets["Cash"] = px.cash_return(eur_rate, fee_pct=0.15)

    xad1 = px.returns(month_end(yahoo_close("XAD1.DE", cache, max_age_hours=max_age_hours)))
    rets["GoldH"] = px.splice(xad1, px.hedged_return(px.returns(gold_usd), eur_rate, usd_rate))

    de10 = _fred_m("IRLTLT01DEM156N", cache, "last", fred_max_age_hours)
    bond_syn = px.synthetic_bond_return(px.interpolate_yield(eur3m, de10, 0.30), duration=2.0)
    ibgs = px.returns(month_end(yahoo_close("IBGS.AS", cache, max_age_hours=max_age_hours)))
    rets["Bond"] = px.splice(ibgs, bond_syn)
    rets["BondAll"] = px.returns(
        month_end(yahoo_close("EUNH.DE", cache, max_age_hours=max_age_hours))
    )
    stip = px.returns(month_end(yahoo_close("STIP", cache, max_age_hours=max_age_hours)))
    rets["InflShort"] = px.splice(px.hedged_return(stip, eur_rate, usd_rate), rets["Bond"])

    ret = pd.DataFrame(rets).sort_index()
    if end is not None:
        ret = ret.loc[:end]
    # The current month is incomplete for monthly sources: keep complete months only.
    last_full = pd.Timestamp.today().normalize() - pd.offsets.MonthEnd(1)
    ret = ret.loc[:last_full]
    return MarketData(
        returns=ret,
        levels=levels,
        eur_rate=eur_rate,
        gold_eur_daily=gold_eur_daily(cache, max_age_hours),
    )
