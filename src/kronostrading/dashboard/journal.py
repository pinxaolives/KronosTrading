"""Performance between portfolio reviews, forecasts with probabilities, and a decision journal.

Pure functions; files live in `private/portfolio/` (outside git).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from kronostrading.dashboard.portfolio import DashboardConfig, Snapshot


def snapshot_total(s: Snapshot, cfg: DashboardConfig) -> float:
    gold = cfg.physical_gold.oz * s.gold_eur_oz if cfg.physical_gold else 0.0
    return float(sum(s.positions.values()) + gold)


def snapshot_amounts(s: Snapshot, cfg: DashboardConfig) -> dict[str, float]:
    out = dict(s.positions)
    if cfg.physical_gold:
        out["OrFisic"] = cfg.physical_gold.oz * s.gold_eur_oz
    return out


def period_table(snaps: list[Snapshot], cfg: DashboardConfig) -> pd.DataFrame:
    """One row per period between consecutive reviews: start/end value, flows, result, return.

    Return = (end - start - flows) / start (flows recorded on the later snapshot).
    """
    rows = []
    for a, b in pairwise(snaps):
        v0, v1 = snapshot_total(a, cfg), snapshot_total(b, cfg)
        res = v1 - v0 - b.flows
        rows.append(
            {
                "start": a.date,
                "end": b.date,
                "value_start": v0,
                "value_end": v1,
                "flows": b.flows,
                "result": res,
                "ret": res / v0 if v0 else float("nan"),
            }
        )
    return pd.DataFrame(rows)


def twr(periods: pd.DataFrame) -> pd.Series:
    """Cumulative time-weighted return indexed at each review date (starts at 0)."""
    if periods.empty:
        return pd.Series(dtype=float)
    growth = (1.0 + periods["ret"]).cumprod() - 1.0
    first = pd.Series([0.0], index=[periods["start"].iloc[0]])
    out: pd.Series = pd.concat([first, pd.Series(growth.to_numpy(), index=periods["end"])])
    return out.rename("twr")


def contributions(a: Snapshot, b: Snapshot, cfg: DashboardConfig) -> pd.Series:
    """Change in euros of each holding between two reviews (switches between funds show up
    as a fall in one and a rise in another: interpret them by hand)."""
    x, y = snapshot_amounts(a, cfg), snapshot_amounts(b, cfg)
    keys = sorted(set(x) | set(y))
    return pd.Series({k: y.get(k, 0.0) - x.get(k, 0.0) for k in keys}).sort_values()


def reference_return(
    series: dict[str, pd.Series], weights: dict[str, float], start: pd.Timestamp, end: pd.Timestamp
) -> float:
    """Return of a fixed-weight reference (no rebalancing inside the period) between two dates,
    using the last price on or before each date."""
    total = 0.0
    for k, w in weights.items():
        s = series[k].dropna()
        a, b = s.loc[:start], s.loc[:end]
        if a.empty or b.empty:
            return float("nan")
        total += w * (float(b.iloc[-1]) / float(a.iloc[-1]) - 1.0)
    return total


# ----------------------------------------------------------------------------- forecasts
@dataclass
class Forecast:
    id: str
    text: str
    probability: float
    created: dt.date
    resolves: dt.date
    outcome: bool | None = None
    source: str = ""
    note: str = ""


@dataclass
class Decision:
    date: dt.date
    title: str
    amount: float | None = None
    hypothesis: str = ""
    refutation: str = ""
    review: dt.date | None = None
    status: str = ""
    note: str = ""


@dataclass
class Journal:
    forecasts: list[Forecast] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)


def _d(v: Any) -> dt.date | None:
    if v is None or v == "":
        return None
    if isinstance(v, dt.date):
        return v
    return pd.Timestamp(str(v)).date()


def load_journal(path: Path) -> Journal:
    if not path.exists():
        return Journal()
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    fc = []
    for f in raw.get("forecasts", []) or []:
        created, resolves = _d(f["created"]), _d(f["resolves"])
        if created is None or resolves is None:
            raise ValueError(f"forecast {f.get('id')} needs created and resolves dates")
        p = float(f["probability"])
        if not 0.0 <= p <= 1.0:
            raise ValueError(f"forecast {f.get('id')}: probability must be in [0, 1]")
        fc.append(
            Forecast(
                id=str(f["id"]),
                text=str(f["text"]),
                probability=p,
                created=created,
                resolves=resolves,
                outcome=f.get("outcome"),
                source=str(f.get("source", "")),
                note=str(f.get("note", "")),
            )
        )
    dc = []
    for d in raw.get("decisions", []) or []:
        when = _d(d["date"])
        if when is None:
            raise ValueError("decision without date")
        dc.append(
            Decision(
                date=when,
                title=str(d["title"]),
                amount=float(d["amount"]) if d.get("amount") is not None else None,
                hypothesis=str(d.get("hypothesis", "")),
                refutation=str(d.get("refutation", "")),
                review=_d(d.get("review")),
                status=str(d.get("status", "")),
                note=str(d.get("note", "")),
            )
        )
    return Journal(fc, dc)


def save_journal(j: Journal, path: Path) -> None:
    def clean(obj: Any) -> dict[str, Any]:
        d = asdict(obj)
        return {k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in d.items()}

    data = {
        "forecasts": [clean(f) for f in j.forecasts],
        "decisions": [clean(d) for d in j.decisions],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    tmp.replace(path)


def brier(forecasts: list[Forecast]) -> tuple[float, int]:
    """Mean squared error of resolved probability forecasts (0.25 = coin flip, lower is better)."""
    res = [f for f in forecasts if f.outcome is not None]
    if not res:
        return float("nan"), 0
    return sum((f.probability - float(bool(f.outcome))) ** 2 for f in res) / len(res), len(res)


def calibration(forecasts: list[Forecast], bins: int = 5) -> pd.DataFrame:
    """Share of forecasts that came true per probability bucket (needs many to mean anything)."""
    res = [f for f in forecasts if f.outcome is not None]
    if not res:
        return pd.DataFrame(columns=["bucket", "n", "mean_p", "hit_rate"])
    df = pd.DataFrame(
        {"p": [f.probability for f in res], "o": [float(bool(f.outcome)) for f in res]}
    )
    df["bucket"] = pd.cut(df["p"], bins=[i / bins for i in range(bins + 1)], include_lowest=True)
    g = df.groupby("bucket", observed=True)
    return pd.DataFrame(
        {"n": g.size(), "mean_p": g["p"].mean(), "hit_rate": g["o"].mean()}
    ).reset_index()
