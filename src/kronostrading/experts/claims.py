"""Expert claims: storage, resolution against prices, base rates and per-expert scorecards.

A claim is one verifiable statement from a video ("gold above 5,000 $ by the end of 2027").
Statements that cannot be checked are kept as kind `vague`, so the share of checkable
content per expert is itself measured. Conventions are documented in docs/EXPERTS.md.

Everything is computed without look-ahead: the base rate of a claim only uses prices from
before the day it was said.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
import yaml
from pydantic import BaseModel, Field, model_validator

Kind = Literal["direction", "level", "touch", "event", "vague"]
Bucket = Literal["borsa_mundial", "borsa_europa", "borsa_japo", "emergents", "or", "dolar", "tipus"]


@dataclass(frozen=True)
class Instrument:
    label: str
    yahoo: str
    unit: Literal["price", "yield"]
    bucket: Bucket | None = None
    # Rough move of the bucket per unit move of the instrument (documented approximations).
    factor: float = 1.0


INSTRUMENTS: dict[str, Instrument] = {
    "msci_world": Instrument("MSCI World (EUR)", "EUNL.DE", "price", "borsa_mundial", 1.0),
    "sp500": Instrument("S&P 500", "^GSPC", "price", "borsa_mundial", 0.9),
    "nasdaq100": Instrument("Nasdaq 100", "^NDX", "price", "borsa_mundial", 0.7),
    "eurostoxx50": Instrument("Euro Stoxx 50", "^STOXX50E", "price", "borsa_europa", 1.0),
    "dax": Instrument("DAX", "^GDAXI", "price", "borsa_europa", 0.9),
    "ibex35": Instrument("IBEX 35", "^IBEX", "price", "borsa_europa", 0.8),
    "nikkei": Instrument("Nikkei 225", "^N225", "price", "borsa_japo", 1.0),
    "emergents": Instrument("Emergents (EEM)", "EEM", "price", "emergents", 1.0),
    "or": Instrument("Or (USD/unça)", "GC=F", "price", "or", 1.0),
    "plata": Instrument("Plata (USD/unça)", "SI=F", "price"),
    "brent": Instrument("Petroli Brent (USD)", "BZ=F", "price"),
    "bitcoin": Instrument("Bitcoin (USD)", "BTC-USD", "price"),
    # A stronger dollar is a positive `dolar` move; EUR/USD moves the other way.
    "dxy": Instrument("Índex del dòlar (DXY)", "DX-Y.NYB", "price", "dolar", 1.0),
    "eurusd": Instrument("EUR/USD", "EURUSD=X", "price", "dolar", -1.0),
    # Yields: thresholds in percent, magnitudes in percentage points.
    "us10y": Instrument("Bo dels EUA a 10 anys (rendiment, %)", "^TNX", "yield", "tipus", 1.0),
}

# Default horizon for "in the coming months" and similar wording (docs/EXPERTS.md).
VAGUE_HORIZON_DAYS = 182


class Claim(BaseModel):
    id: str
    expert: str
    video: str = ""
    said: date
    kind: Kind
    text: str = Field(description="Short paraphrase in Catalan, never a long quote")
    instrument: str | None = None
    direction: Literal["up", "down"] | None = None
    threshold: float | None = None
    magnitude: float | None = None  # expected move: % for prices, pp for yields; signed
    horizon: date | None = None
    probability: float | None = Field(default=None, ge=0.0, le=1.0)
    conviction: Literal["alta", "mitjana", "baixa"] | None = None
    condition: str = ""
    minute: str = ""
    outcome: bool | None = None  # manual resolution (events, or an override)
    note: str = ""

    @model_validator(mode="after")
    def _check(self) -> Claim:
        if self.kind == "vague":
            return self
        if self.horizon is None:
            raise ValueError(f"{self.id}: a verifiable claim needs a horizon")
        if self.horizon <= self.said:
            raise ValueError(f"{self.id}: horizon must be after the date said")
        if self.kind == "event":
            return self
        if self.instrument not in INSTRUMENTS:
            raise ValueError(f"{self.id}: unknown instrument {self.instrument!r}")
        if self.direction is None:
            raise ValueError(f"{self.id}: {self.kind} claims need a direction")
        if self.kind in ("level", "touch") and self.threshold is None:
            raise ValueError(f"{self.id}: {self.kind} claims need a threshold")
        return self


class VideoRecord(BaseModel):
    id: str
    expert: str
    title: str
    published: date
    processed: date | None = None
    summary: str = ""
    skipped: bool = False  # the user chose not to evaluate it

    @property
    def pending(self) -> bool:
        return self.processed is None and not self.skipped


class ExpertCfg(BaseModel):
    id: str
    name: str
    channel: str
    channel_id: str | None = None
    languages: list[str] = Field(default_factory=lambda: ["es", "ca", "en"])
    incentives: str = ""
    active: bool = True


class ExpertsFile(BaseModel):
    experts: list[ExpertCfg] = Field(default_factory=list)


class ClaimsFile(BaseModel):
    videos: list[VideoRecord] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> ClaimsFile:
        ids = [c.id for c in self.claims]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ValueError(f"duplicate claim ids: {sorted(dup)}")
        return self


def _load_yaml(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a mapping")
    return data


def load_experts(path: Path) -> ExpertsFile:
    return ExpertsFile.model_validate(_load_yaml(path))


def save_experts(ef: ExpertsFile, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(ef.model_dump(mode="json"), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def load_claims(path: Path) -> ClaimsFile:
    return ClaimsFile.model_validate(_load_yaml(path))


def save_claims(cf: ClaimsFile, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = cf.model_dump(mode="json", exclude_defaults=False)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100), encoding="utf-8"
    )


def next_claim_id(cf: ClaimsFile, expert: str, said: date) -> str:
    stem = f"{expert}-{said:%Y%m%d}"
    n = sum(1 for c in cf.claims if c.id.startswith(stem))
    return f"{stem}-{n + 1}"


# ----------------------------------------------------------------------------- resolution
def _daily(s: pd.Series) -> pd.Series:
    """Calendar-daily series (forward-filled) so horizons can be counted in days."""
    s = s.dropna().sort_index()
    s.index = pd.DatetimeIndex(s.index).normalize()
    s = s[~s.index.duplicated(keep="last")]
    return s.asfreq("D").ffill()


def _at(s: pd.Series, d: date) -> float:
    sub = s.loc[: pd.Timestamp(d)]
    return float(sub.iloc[-1]) if len(sub) else float("nan")


def _up(direction: str | None) -> bool:
    return direction == "up"


@dataclass(frozen=True)
class Resolution:
    status: Literal["open", "hit", "miss", "vague", "no_data"]
    start: float = float("nan")  # instrument value on the day said
    end: float = float("nan")  # value at resolution (or latest, if open)
    resolved_on: date | None = None


def resolve(c: Claim, prices: pd.Series | None, today: date) -> Resolution:
    """Resolve a claim with prices up to `today`; manual outcomes take precedence."""
    if c.kind == "vague":
        return Resolution("vague")
    if c.outcome is not None:
        return Resolution("hit" if c.outcome else "miss", resolved_on=c.horizon)
    if c.kind == "event":
        return Resolution("open")
    if prices is None or prices.empty:
        return Resolution("no_data")
    s = _daily(prices)
    assert c.horizon is not None
    p0 = _at(s, c.said)
    last_day = min(today, s.index[-1].date())
    if not math.isfinite(p0):
        return Resolution("no_data")
    up = _up(c.direction)
    if c.kind == "touch":
        assert c.threshold is not None
        window = s.loc[pd.Timestamp(c.said + timedelta(days=1)) : pd.Timestamp(c.horizon)]
        window = window.loc[: pd.Timestamp(last_day)]
        crossed = window[window >= c.threshold] if up else window[window <= c.threshold]
        if len(crossed):
            d = crossed.index[0].date()
            return Resolution("hit", p0, float(crossed.iloc[0]), d)
        if last_day >= c.horizon:
            return Resolution("miss", p0, _at(s, c.horizon), c.horizon)
        return Resolution("open", p0, _at(s, last_day))
    if last_day < c.horizon:
        return Resolution("open", p0, _at(s, last_day))
    p1 = _at(s, c.horizon)
    if c.kind == "direction":
        ok = p1 > p0 if up else p1 < p0
    else:
        assert c.threshold is not None
        ok = p1 > c.threshold if up else p1 < c.threshold
    return Resolution("hit" if ok else "miss", p0, p1, c.horizon)


def base_rate(c: Claim, prices: pd.Series | None, years: int = 20) -> float:
    """How often the claim would have come true by chance, from history before it was said.

    Direction: share of past windows of the same length that moved that way. Level: share
    where the same relative move from the starting value ends beyond the threshold. Touch:
    share where the running max (min) within the window reaches it.
    """
    if c.kind in ("vague", "event") or prices is None or prices.empty or c.horizon is None:
        return float("nan")
    s = _daily(prices)
    hist = s.loc[pd.Timestamp(c.said) - pd.DateOffset(years=years) : pd.Timestamp(c.said)]
    h = (c.horizon - c.said).days
    if len(hist) < h + 250:
        return float("nan")
    p0 = float(hist.iloc[-1])
    up = _up(c.direction)
    vals = hist.to_numpy(dtype=float)
    unit = INSTRUMENTS[str(c.instrument)].unit
    if c.kind == "direction":
        d = vals[h:] - vals[:-h]
        return float(np.mean(d > 0) if up else np.mean(d < 0))
    assert c.threshold is not None
    if unit == "yield":  # additive moves for yields
        need = c.threshold - p0
        moves = vals[h:] - vals[:-h]
        run = _running(vals, h, up) - vals[: len(vals) - h]
    else:
        need = c.threshold / p0 - 1.0
        moves = vals[h:] / vals[:-h] - 1.0
        run = _running(vals, h, up) / vals[: len(vals) - h] - 1.0
    if c.kind == "level":
        return float(np.mean(moves > need) if up else np.mean(moves < need))
    return float(np.mean(run >= need) if up else np.mean(run <= need))


def _running(vals: np.ndarray, h: int, up: bool) -> np.ndarray:
    """Max (or min) over the next h days for each starting day."""
    w = np.lib.stride_tricks.sliding_window_view(vals[1:], h)
    return w.max(axis=1) if up else w.min(axis=1)


def evaluate(claims: list[Claim], prices: dict[str, pd.Series], today: date) -> pd.DataFrame:
    """One row per claim with status, base rate and the move so far."""
    rows = []
    for c in claims:
        ps = prices.get(INSTRUMENTS[c.instrument].yahoo) if c.instrument in INSTRUMENTS else None
        r = resolve(c, ps, today)
        rows.append(
            {
                "id": c.id,
                "expert": c.expert,
                "said": c.said,
                "kind": c.kind,
                "instrument": c.instrument,
                "text": c.text,
                "horizon": c.horizon,
                "probability": c.probability,
                "conditional": bool(c.condition),
                "status": r.status,
                "start": r.start,
                "end": r.end,
                "resolved_on": r.resolved_on,
                "base_rate": base_rate(c, ps),
            }
        )
    return pd.DataFrame(rows)


def scorecard(ev: pd.DataFrame, min_resolved: int = 20) -> pd.DataFrame:
    """Per expert: how much is checkable, hit rate against the base rate, Brier if any."""
    out = []
    for name, g in ev.groupby("expert"):
        res = g[g["status"].isin(["hit", "miss"])]
        hits = (res["status"] == "hit").astype(float)
        br = res["base_rate"]
        with_p = res[res["probability"].notna()]
        y = (with_p["status"] == "hit").astype(float)
        out.append(
            {
                "expert": name,
                "claims": len(g),
                "vague_share": float((g["status"] == "vague").mean()) if len(g) else math.nan,
                "open": int((g["status"] == "open").sum()),
                "resolved": len(res),
                "hit_rate": float(hits.mean()) if len(res) else math.nan,
                "base_rate": float(br.mean()) if br.notna().any() else math.nan,
                "edge": float(hits.mean() - br.mean()) if br.notna().any() else math.nan,
                "brier": float(((with_p["probability"] - y) ** 2).mean())
                if len(with_p)
                else math.nan,
                "n_brier": len(with_p),
                "enough": len(res) >= min_resolved,
            }
        )
    return pd.DataFrame(out).set_index("expert") if out else pd.DataFrame()


# ----------------------------------------------------------------------------- views
def implied_move(c: Claim, latest: float) -> float | None:
    """The move the claim implies from today's value: % for prices, pp for yields."""
    if c.kind == "direction":
        return c.magnitude
    if c.kind in ("level", "touch") and c.threshold is not None and math.isfinite(latest):
        unit = INSTRUMENTS[str(c.instrument)].unit
        if unit == "yield":
            return c.threshold - latest
        return (c.threshold / latest - 1.0) * 100.0
    return None


def open_views(claims: list[Claim], prices: dict[str, pd.Series], today: date) -> pd.DataFrame:
    """Latest open claim per (expert, instrument), with the move it implies from today."""
    rows = []
    for c in claims:
        if c.kind in ("vague", "event") or c.horizon is None or c.horizon < today:
            continue
        if c.outcome is not None:
            continue
        inst = INSTRUMENTS[str(c.instrument)]
        s = prices.get(inst.yahoo)
        latest = float(s.dropna().iloc[-1]) if s is not None and len(s.dropna()) else math.nan
        r = resolve(c, s, today)
        if r.status in ("hit", "miss"):  # a touch claim may resolve early
            continue
        rows.append(
            {
                "id": c.id,
                "expert": c.expert,
                "said": c.said,
                "instrument": c.instrument,
                "bucket": inst.bucket,
                "direction": c.direction,
                "move": implied_move(c, latest),
                "unit": inst.unit,
                "horizon": c.horizon,
                "conditional": bool(c.condition),
                "text": c.text,
            }
        )
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df.sort_values("said").groupby(["expert", "instrument"], as_index=False).last()
    return df.reset_index(drop=True)


def days_to(d: date, today: date) -> int:
    return (d - today).days


def default_horizon(said: date) -> date:
    return said + timedelta(days=VAGUE_HORIZON_DAYS)
