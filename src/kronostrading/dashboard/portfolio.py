"""Portfolio logic behind the dashboard: config, snapshots, weights, rules, stress tests.

Pure functions on pandas objects so they can be tested without Streamlit. The personal
configuration and snapshots live in `private/portfolio/` (outside git).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import yaml
from pydantic import BaseModel, Field, model_validator

from kronostrading.policy import metrics as mt
from kronostrading.policy.simulate import Policy, simulate

ProxySpec = str | dict[str, float]


class BlockCfg(BaseModel):
    label: str
    target: float
    band: tuple[float, float] | None = None


class PositionCfg(BaseModel):
    label: str
    block: str
    proxy: ProxySpec
    stress: str
    group: str | None = None
    isin: str | None = None
    yahoo: str | None = None
    yahoo_note: str | None = None
    ter: float | None = None


class PhysicalGoldCfg(BaseModel):
    label: str = "Or físic"
    oz: float
    block: str = "OR"
    proxy: str = "Gold"
    stress: str = "gold"


class RuleCfg(BaseModel):
    type: Literal[
        "group_share_min",
        "group_share_max",
        "position_max",
        "position_share_of_group_max",
        "exposure_max",
    ]
    label: str
    value: float
    group: str | None = None
    block: str | None = None
    position: str | None = None
    exposure: str | None = None


class PositionScenario(BaseModel):
    values: dict[str, float]
    gold: float
    gold_liq: float


class AlternativeCfg(BaseModel):
    label: str
    isin: str | None = None
    yahoo: str | None = None
    ter: float | None = None
    note: str = ""


class ReferenceLeg(BaseModel):
    """One leg of the policy benchmark: a daily series (Yahoo symbol, or 'gold_eur')."""

    label: str
    weight: float
    series: str


class SignalsCfg(BaseModel):
    recession: dict[str, float] = Field(default_factory=dict)
    improvement: dict[str, float] = Field(default_factory=dict)


class DashboardConfig(BaseModel):
    emergency_fund: float = 0.0
    loss_limit: float = -0.15
    design_loss: float = -0.14
    blocks: dict[str, BlockCfg]
    physical_gold: PhysicalGoldCfg | None = None
    positions: dict[str, PositionCfg]
    rules: list[RuleCfg] = Field(default_factory=list)
    exposures: dict[str, dict[str, float]] = Field(default_factory=dict)
    stress: dict[str, dict[str, float]] = Field(default_factory=dict)
    stress_by_position: dict[str, PositionScenario] = Field(default_factory=dict)
    episodes: dict[str, tuple[str, str]] = Field(default_factory=dict)
    signals: SignalsCfg = Field(default_factory=SignalsCfg)
    alternatives: dict[str, list[AlternativeCfg]] = Field(default_factory=dict)
    reference: list[ReferenceLeg] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> DashboardConfig:
        total = sum(b.target for b in self.blocks.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"block targets must sum to 1, got {total}")
        for pid, p in self.positions.items():
            if p.block not in self.blocks:
                raise ValueError(f"position {pid} names unknown block {p.block}")
            if isinstance(p.proxy, dict) and abs(sum(p.proxy.values()) - 1.0) > 1e-6:
                raise ValueError(f"blend proxy of {pid} must sum to 1")
        return self


def load_config(path: Path) -> DashboardConfig:
    return DashboardConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@dataclass
class Snapshot:
    date: pd.Timestamp
    gold_eur_oz: float
    positions: dict[str, float]
    signals: dict[str, float] = field(default_factory=dict)
    flows: float = 0.0


def load_snapshots(folder: Path) -> list[Snapshot]:
    snaps = []
    for p in sorted(folder.glob("*.json")):
        j: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
        snaps.append(
            Snapshot(
                date=pd.Timestamp(j["data"]),
                gold_eur_oz=float(j.get("or_eur_oz", 0.0)),
                positions={k: float(v) for k, v in j["posicions"].items()},
                signals={k: float(v) for k, v in (j.get("senyals") or {}).items()},
                flows=float(j.get("fluxos", 0.0)),
            )
        )
    return sorted(snaps, key=lambda s: s.date)


GOLD_ID = "OrFisic"


def holdings(positions: dict[str, float], gold_eur_oz: float, cfg: DashboardConfig) -> pd.DataFrame:
    """One row per holding with amounts; `invested` excludes the emergency fund from cash."""
    rows = []
    for pid, amount in positions.items():
        if amount == 0:
            continue
        p = cfg.positions.get(pid)
        if p is None:
            raise ValueError(f"snapshot position {pid} is not in the config")
        rows.append(
            {"id": pid, "label": p.label, "block": p.block, "group": p.group, "amount": amount}
        )
    if cfg.physical_gold is not None:
        g = cfg.physical_gold
        rows.append(
            {
                "id": GOLD_ID,
                "label": g.label,
                "block": g.block,
                "group": None,
                "amount": g.oz * gold_eur_oz,
            }
        )
    h = pd.DataFrame(rows).set_index("id")
    h["invested"] = h["amount"]
    if cfg.emergency_fund and "cash" in h.index:
        cash = float(h["amount"].get("cash", 0.0))
        h.loc["cash", "invested"] = max(cash - cfg.emergency_fund, 0.0)
    inv = float(h["invested"].sum())
    h["weight"] = h["invested"] / inv if inv else 0.0
    return h


def block_weights(h: pd.DataFrame, cfg: DashboardConfig) -> pd.DataFrame:
    w = h.groupby("block")["weight"].sum()
    rows = {}
    for bid, b in cfg.blocks.items():
        cur = float(w.get(bid, 0.0))
        lo, hi = b.band if b.band else (float("nan"), float("nan"))
        inside = (lo <= cur <= hi) if b.band else True
        rows[bid] = {
            "label": b.label,
            "weight": cur,
            "target": b.target,
            "lo": lo,
            "hi": hi,
            "inside": inside,
        }
    return pd.DataFrame(rows).T


def exposure_values(h: pd.DataFrame, cfg: DashboardConfig) -> dict[str, float]:
    """Share of the invested portfolio in each theme (estimated weights per position)."""
    return {
        name: float(sum(float(h["weight"].get(k, 0.0)) * w for k, w in m.items()))
        for name, m in cfg.exposures.items()
    }


@dataclass(frozen=True)
class RuleResult:
    label: str
    value: float
    limit: float
    ok: bool
    kind: str  # "min" or "max"


def check_rules(
    h: pd.DataFrame, cfg: DashboardConfig, worst_stress: float | None = None
) -> list[RuleResult]:
    out: list[RuleResult] = []
    bw = block_weights(h, cfg)
    for bid, row in bw.iterrows():
        b = cfg.blocks[str(bid)]
        if b.band:
            v = float(row["weight"])
            ok = b.band[0] <= v <= b.band[1]
            out.append(
                RuleResult(
                    f"{b.label} dins la banda {b.band[0] * 100:.0f}-{b.band[1] * 100:.0f} %",
                    v,
                    b.target,
                    ok,
                    "band",
                )
            )
    expo = exposure_values(h, cfg)
    for r in cfg.rules:
        if r.type in ("group_share_min", "group_share_max"):
            blk = h[h["block"] == r.block]
            tot = float(blk["weight"].sum())
            v = float(blk[blk["group"] == r.group]["weight"].sum()) / tot if tot else 0.0
            ok = v >= r.value if r.type == "group_share_min" else v <= r.value
            out.append(
                RuleResult(r.label, v, r.value, ok, "min" if r.type.endswith("min") else "max")
            )
        elif r.type == "position_max":
            v = float(h["weight"].get(r.position, 0.0)) if r.position else 0.0
            out.append(RuleResult(r.label, v, r.value, v <= r.value, "max"))
        elif r.type == "position_share_of_group_max":
            grp = h[h["group"] == r.group]
            tot = float(grp["weight"].sum())
            v = float(grp["weight"].get(r.position, 0.0)) / tot if tot else 0.0
            out.append(RuleResult(r.label, v, r.value, v <= r.value, "max"))
        elif r.type == "exposure_max" and r.exposure:
            v = expo.get(r.exposure, 0.0)
            out.append(RuleResult(r.label, v, r.value, v <= r.value, "max"))
    if worst_stress is not None:
        out.append(
            RuleResult(
                f"Pitjor prova d'estrès ≥ {cfg.loss_limit * 100:.0f} %",
                worst_stress,
                cfg.loss_limit,
                worst_stress >= cfg.loss_limit,
                "min",
            )
        )
    return out


def assumed_stress(h: pd.DataFrame, cfg: DashboardConfig) -> pd.DataFrame:
    """The fixed-assumption stress tests (cartera.py): loss of the invested portfolio.

    Columns: refuge (gold as a refuge) and forced (gold hit by forced selling).
    """
    inv = float(h["invested"].sum())
    stress_of = {pid: p.stress for pid, p in cfg.positions.items()}
    if cfg.physical_gold is not None:
        stress_of[GOLD_ID] = cfg.physical_gold.stress
    rows = {}
    for name, sc in cfg.stress.items():
        base, gold = 0.0, 0.0
        for pid, row in h.iterrows():
            cls = stress_of[str(pid)]
            amt = float(row["invested"])
            if cls == "gold":
                gold += amt
            else:
                base += amt * sc.get(cls, 0.0) / 100.0
        rows[name] = {
            "refuge": (base + gold * sc.get("gold", 0.0) / 100.0) / inv,
            "forced": (base + gold * sc.get("gold_liq", 0.0) / 100.0) / inv,
        }
    for name, ps in cfg.stress_by_position.items():
        base, gold = 0.0, 0.0
        for pid, row in h.iterrows():
            amt = float(row["invested"])
            if stress_of[str(pid)] == "gold":
                gold += amt
            else:
                base += amt * ps.values.get(str(pid), 0.0) / 100.0
        rows[name] = {
            "refuge": (base + gold * ps.gold / 100.0) / inv,
            "forced": (base + gold * ps.gold_liq / 100.0) / inv,
        }
    return pd.DataFrame(rows).T


def proxy_weights(h: pd.DataFrame, cfg: DashboardConfig) -> dict[str, float]:
    """Weights of the invested portfolio mapped onto standard return series (blends split)."""
    out: dict[str, float] = {}
    for pid, row in h.iterrows():
        if str(pid) == GOLD_ID and cfg.physical_gold is not None:
            spec: ProxySpec = cfg.physical_gold.proxy
        else:
            spec = cfg.positions[str(pid)].proxy
        parts = {spec: 1.0} if isinstance(spec, str) else spec
        for k, w in parts.items():
            out[k] = out.get(k, 0.0) + float(row["weight"]) * w
    return out


def proxy_blocks(h: pd.DataFrame, cfg: DashboardConfig) -> dict[str, list[str]]:
    """Block of each proxy series (a proxy belongs to the block of its first holding)."""
    seen: dict[str, str] = {}
    for pid, row in h.iterrows():
        spec = (
            cfg.physical_gold.proxy
            if str(pid) == GOLD_ID and cfg.physical_gold is not None
            else cfg.positions[str(pid)].proxy
        )
        for k in [spec] if isinstance(spec, str) else list(spec):
            seen.setdefault(k, str(row["block"]))
    blocks: dict[str, list[str]] = {}
    for k, b in seen.items():
        blocks.setdefault(b, []).append(k)
    return blocks


def portfolio_policy(h: pd.DataFrame, cfg: DashboardConfig) -> Policy:
    """Today's portfolio as a policy: today's weights as targets, IPS bands per block."""
    w = proxy_weights(h, cfg)
    total = sum(w.values())
    w = {k: v / total for k, v in w.items()}
    blocks = proxy_blocks(h, cfg)
    bands = {b: cfg.blocks[b].band for b in blocks if cfg.blocks[b].band is not None}
    # Bands are centred on the IPS targets; today's weights may sit anywhere inside them.
    clean = {b: (float(v[0]), float(v[1])) for b, v in bands.items() if v is not None}
    for b, (lo, hi) in list(clean.items()):
        cur = sum(w[k] for k in blocks[b])
        clean[b] = (min(lo, cur), max(hi, cur))
    return Policy(weights=w, blocks=blocks, bands=clean, rebalance="bands" if clean else "monthly")


def episode_table(equity: pd.Series, episodes: dict[str, tuple[str, str]]) -> pd.DataFrame:
    rows = {}
    for name, (a, b) in episodes.items():
        if pd.Timestamp(b) < equity.index[0]:
            continue
        d = mt.max_drawdown(equity, max(pd.Timestamp(a), equity.index[1]), b)
        rows[name] = {
            "depth": d.depth,
            "peak": d.peak,
            "trough": d.trough,
            "months_to_trough": d.months_to_trough,
            "months_to_recover": d.months_to_recover(),
        }
    return pd.DataFrame(rows).T


def historical_stress(
    h: pd.DataFrame, cfg: DashboardConfig, returns: pd.DataFrame
) -> tuple[pd.Series, pd.DataFrame]:
    """Today's portfolio replayed through history with band rebalancing."""
    pol = portfolio_policy(h, cfg)
    eq = simulate(returns, pol).equity
    return eq, episode_table(eq, cfg.episodes)


def price_at(series: pd.Series, t: pd.Timestamp) -> float:
    s = series.loc[:t]
    return float(s.iloc[-1]) if len(s) else float("nan")


def mark_to_market(
    snap: Snapshot,
    cfg: DashboardConfig,
    prices: dict[str, pd.Series],
    gold_eur_daily: pd.Series | None,
) -> pd.DataFrame:
    """Estimate today's amounts: each holding moves with its price since the snapshot date.

    Holdings without a price series (cash, unlisted products) stay at the snapshot amount.
    """
    rows = []
    for pid, amount in snap.positions.items():
        p = cfg.positions[pid]
        s = prices.get(p.yahoo or "")
        est, last_date, moved = amount, snap.date, False
        if s is not None and len(s):
            p0, p1 = price_at(s, snap.date), float(s.iloc[-1])
            if math.isfinite(p0) and p0 > 0:
                est = amount * p1 / p0
                last_date = pd.Timestamp(s.index[-1])
                moved = True
        rows.append(
            {
                "id": pid,
                "label": p.label,
                "snapshot": amount,
                "estimate": est,
                "price_date": last_date,
                "priced": moved,
            }
        )
    if cfg.physical_gold is not None:
        g = cfg.physical_gold
        amt = g.oz * snap.gold_eur_oz
        est, last_date, moved = amt, snap.date, False
        if gold_eur_daily is not None and len(gold_eur_daily):
            est = g.oz * float(gold_eur_daily.iloc[-1])
            last_date = pd.Timestamp(gold_eur_daily.index[-1])
            moved = True
        rows.append(
            {
                "id": GOLD_ID,
                "label": g.label,
                "snapshot": amt,
                "estimate": est,
                "price_date": last_date,
                "priced": moved,
            }
        )
    out = pd.DataFrame(rows).set_index("id")
    out["change"] = out["estimate"] / out["snapshot"] - 1.0
    return out


def band_room(h: pd.DataFrame, cfg: DashboardConfig, block: str = "RV") -> dict[str, float]:
    """How far the block is from its band and target (cartera.py's 'bandes' section)."""
    b = cfg.blocks[block]
    inv = float(h["invested"].sum())
    cur = float(h[h["block"] == block]["invested"].sum())
    out = {"to_target_eur": b.target * inv - cur}
    if b.band and cur > 0:
        m = b.band[0]
        out["fall_to_lower_band"] = (cur - m * inv) / (cur * (1 - m))
    return out
