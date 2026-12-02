"""What an expert's open views would do to today's portfolio, if they turned out right.

Views are mapped to a few market buckets, then to the proxy series of each holding. The
mapping is deliberately simple and shown to the user: anything the expert does not talk
about stays flat, except equity markets, which follow world equities with their historical
beta. Durations and dollar shares are rough, documented approximations.
"""

from __future__ import annotations

from collections.abc import Mapping

import pandas as pd

from kronostrading.dashboard import portfolio as pf

EQUITY_PROXIES = ("World", "EMU", "Japan", "EM", "Value")
BUCKET_PROXY = {
    "borsa_mundial": "World",
    "borsa_europa": "EMU",
    "borsa_japo": "Japan",
    "emergents": "EM",
}
# Share of each unhedged proxy priced in dollars (a stronger dollar lifts it in euros).
USD_SHARE = {"World": 0.70, "Value": 0.60, "Gold": 1.0}
# Bond return per percentage point of the US 10-year yield: duration x pass-through.
RATE_SENSITIVITY = {"Bond": 2.7 * 0.5, "BondAll": 6.0, "InflShort": 2.0 * 0.5}

ASSUMPTIONS = (
    "La borsa que l'expert no esmenta segueix la borsa mundial amb la seva beta històrica "
    "(dades mensuals en EUR des del 2001). L'or es mou igual en euros que en dòlars, tret que "
    "l'expert parli del dòlar. Un dòlar un 10 % més fort suma un 7 % a la borsa mundial i un "
    "10 % a l'or sense cobertura. Cada punt de pujada del bo americà a 10 anys resta un 6 % al "
    "fons de deute americà i un 1,35 % a la renda fixa curta global. La liquiditat no es mou."
)


def betas_to_world(returns: pd.DataFrame) -> dict[str, float]:
    """Beta of each equity proxy against world equities (monthly returns)."""
    out = {}
    w = returns["World"]
    var = float(w.var())
    for p in EQUITY_PROXIES:
        if p in returns:
            out[p] = float(returns[p].cov(w) / var) if var > 0 else 1.0
    return out


def bucket_shocks(views: pd.DataFrame) -> dict[str, float]:
    """Bucket moves from one set of views: fractions for prices, pp for `tipus`.

    Within a bucket the most recent view wins (views must have `said`, `bucket`, `move`,
    `unit`, `instrument`).
    """
    from kronostrading.experts.claims import INSTRUMENTS

    out: dict[str, float] = {}
    usable = views[views["bucket"].notna() & views["move"].notna()].sort_values("said")
    for _, v in usable.iterrows():
        f = INSTRUMENTS[str(v["instrument"])].factor
        move = float(v["move"]) * f
        out[str(v["bucket"])] = move if v["unit"] == "yield" else move / 100.0
    return out


def consensus_shocks(views: pd.DataFrame) -> dict[str, float]:
    """Median across experts of each expert's bucket move."""
    per = [bucket_shocks(g) for _, g in views.groupby("expert")]
    keys = {k for d in per for k in d}
    return {k: float(pd.Series([d[k] for d in per if k in d]).median()) for k in sorted(keys)}


def proxy_shocks(buckets: Mapping[str, float], betas: Mapping[str, float]) -> dict[str, float]:
    world = buckets.get("borsa_mundial")
    out: dict[str, float] = {}
    for p in EQUITY_PROXIES:
        own = next((b for b, q in BUCKET_PROXY.items() if q == p and b in buckets), None)
        if own is not None:
            out[p] = buckets[own]
        elif world is not None:
            out[p] = betas.get(p, 1.0) * world
        else:
            out[p] = 0.0
    g = buckets.get("or", 0.0)
    out["Gold"] = g
    out["GoldH"] = g
    d = buckets.get("dolar")
    if d is not None:
        for p, share in USD_SHARE.items():
            out[p] = (1 + out.get(p, 0.0)) * (1 + share * d) - 1
    dy = buckets.get("tipus")
    for p, sens in RATE_SENSITIVITY.items():
        out[p] = -sens * dy / 100.0 if dy is not None else 0.0
    out["Cash"] = 0.0
    return out


def scenario_impact(
    h: pd.DataFrame, cfg: pf.DashboardConfig, shocks: Mapping[str, float]
) -> pd.DataFrame:
    """Per holding: invested amount, shock and euro change."""
    rows = []
    for pid, row in h.iterrows():
        if str(pid) == pf.GOLD_ID and cfg.physical_gold is not None:
            spec: pf.ProxySpec = cfg.physical_gold.proxy
        else:
            spec = cfg.positions[str(pid)].proxy
        parts = {spec: 1.0} if isinstance(spec, str) else spec
        shock = sum(w * shocks.get(k, 0.0) for k, w in parts.items())
        inv = float(row["invested"])
        rows.append(
            {
                "id": pid,
                "label": row["label"],
                "block": row["block"],
                "invested": inv,
                "shock": shock,
                "change": inv * shock,
            }
        )
    return pd.DataFrame(rows).set_index("id")


def after_shock(imp: pd.DataFrame, cfg: pf.DashboardConfig) -> pd.DataFrame:
    """Block weights after the shock and what the band rule would then ask for."""
    new = imp["invested"] + imp["change"]
    total = float(new.sum())
    before = imp.groupby("block")["invested"].sum() / float(imp["invested"].sum())
    rows = {}
    for bid, b in cfg.blocks.items():
        cur = float(new[imp["block"] == bid].sum())
        w = cur / total if total else 0.0
        lo, hi = b.band if b.band else (float("nan"), float("nan"))
        outside = b.band is not None and not (lo <= w <= hi)
        rows[bid] = {
            "label": b.label,
            "before": float(before.get(bid, 0.0)),
            "after": w,
            "lo": lo,
            "hi": hi,
            "outside": outside,
            "rebalance_eur": (b.target * total - cur) if outside else 0.0,
        }
    return pd.DataFrame(rows).T
