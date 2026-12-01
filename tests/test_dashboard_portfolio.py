"""Dashboard portfolio logic on a synthetic (non-personal) configuration."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from kronostrading.dashboard import portfolio as pf

CFG = {
    "emergency_fund": 1000,
    "loss_limit": -0.15,
    "blocks": {
        "RV": {"label": "Equity", "target": 0.4, "band": [0.35, 0.45]},
        "OR": {"label": "Gold", "target": 0.1, "band": [0.08, 0.12]},
        "RF": {"label": "Bonds", "target": 0.5},
    },
    "physical_gold": {
        "label": "Gold coins",
        "oz": 2,
        "block": "OR",
        "proxy": "Gold",
        "stress": "gold",
    },
    "positions": {
        "IDX": {
            "label": "Index",
            "block": "RV",
            "group": "index",
            "proxy": "World",
            "stress": "DM",
            "yahoo": "IDX.X",
        },
        "ACT": {
            "label": "Active",
            "block": "RV",
            "group": "active",
            "proxy": "Value",
            "stress": "DM",
        },
        "BND": {"label": "Bond", "block": "RF", "proxy": "Bond", "stress": "Bond"},
        "MIX": {
            "label": "Mix",
            "block": "RF",
            "proxy": {"Cash": 0.5, "Bond": 0.5},
            "stress": "CAh",
        },
        "cash": {"label": "Cash", "block": "RF", "proxy": "Cash", "stress": "cash"},
    },
    "rules": [
        {
            "type": "group_share_min",
            "group": "index",
            "block": "RV",
            "value": 0.5,
            "label": "index >= 50%",
        },
        {"type": "position_max", "position": "BND", "value": 0.3, "label": "bond <= 30%"},
    ],
    "exposures": {"tech": {"IDX": 0.5, "ACT": 0.1}},
    "stress": {"crash": {"DM": -50, "Bond": 5, "CAh": 1, "cash": 0, "gold": 10, "gold_liq": -10}},
    "episodes": {"dip": ["2020-02-29", "2020-06-30"]},
}


@pytest.fixture()
def cfg() -> pf.DashboardConfig:
    return pf.DashboardConfig.model_validate(CFG)


def _positions() -> dict[str, float]:
    # Invested: equity 2500 + 1500, gold 2 x 500, bonds 2000 + 1500 + (2500 - 1000) cash.
    return {"IDX": 2500, "ACT": 1500, "BND": 2000, "MIX": 1500, "cash": 2500}


def test_config_validation() -> None:
    bad = json.loads(json.dumps(CFG))
    bad["blocks"]["RF"]["target"] = 0.6
    with pytest.raises(ValueError):
        pf.DashboardConfig.model_validate(bad)


def test_holdings_exclude_emergency_fund(cfg: pf.DashboardConfig) -> None:
    h = pf.holdings(_positions(), 500.0, cfg)
    assert h.loc["cash", "invested"] == 1500
    assert h.loc[pf.GOLD_ID, "amount"] == 1000
    assert h["invested"].sum() == pytest.approx(10000)
    bw = pf.block_weights(h, cfg)
    assert bw.loc["RV", "weight"] == pytest.approx(0.40)
    assert bw.loc["OR", "weight"] == pytest.approx(0.10)
    assert bool(bw.loc["RV", "inside"])


def test_rules_and_exposures(cfg: pf.DashboardConfig) -> None:
    h = pf.holdings(_positions(), 500.0, cfg)
    res = {r.label: r for r in pf.check_rules(h, cfg, worst_stress=-0.16)}
    assert res["index >= 50%"].value == pytest.approx(2500 / 4000)
    assert res["index >= 50%"].ok
    assert res["bond <= 30%"].ok  # 20 %
    assert not res["Pitjor prova d'estrès ≥ -15 %"].ok
    assert pf.exposure_values(h, cfg)["tech"] == pytest.approx((2500 * 0.5 + 1500 * 0.1) / 10000)


def test_assumed_stress_matches_hand_calculation(cfg: pf.DashboardConfig) -> None:
    h = pf.holdings(_positions(), 500.0, cfg)
    st = pf.assumed_stress(h, cfg)
    base = 4000 * -0.5 + 2000 * 0.05 + 1500 * 0.01 + 1500 * 0.0
    assert st.loc["crash", "refuge"] == pytest.approx((base + 1000 * 0.10) / 10000)
    assert st.loc["crash", "forced"] == pytest.approx((base - 1000 * 0.10) / 10000)


def test_proxy_weights_split_blends(cfg: pf.DashboardConfig) -> None:
    h = pf.holdings(_positions(), 500.0, cfg)
    w = pf.proxy_weights(h, cfg)
    assert w["Cash"] == pytest.approx((1500 + 750) / 10000)
    assert w["Bond"] == pytest.approx((2000 + 750) / 10000)
    assert sum(w.values()) == pytest.approx(1.0)
    blocks = pf.proxy_blocks(h, cfg)
    assert set(blocks["RV"]) == {"World", "Value"}


def test_historical_stress_runs(cfg: pf.DashboardConfig) -> None:
    idx = pd.date_range("2019-01-31", periods=24, freq="ME")
    rng = np.random.default_rng(0)
    r = pd.DataFrame(
        {k: rng.normal(0.005, 0.03, 24) for k in ("World", "Value", "Gold", "Bond", "Cash")},
        index=idx,
    )
    r.loc["2020-03-31", ["World", "Value"]] = -0.30
    h = pf.holdings(_positions(), 500.0, cfg)
    eq, epi = pf.historical_stress(h, cfg, r)
    assert len(eq) == 25
    assert epi.loc["dip", "depth"] < -0.1


def test_mark_to_market(cfg: pf.DashboardConfig) -> None:
    snap = pf.Snapshot(date=pd.Timestamp("2026-01-10"), gold_eur_oz=500.0, positions=_positions())
    prices = {
        "IDX.X": pd.Series([100.0, 110.0], index=pd.to_datetime(["2026-01-09", "2026-01-20"]))
    }
    gold = pd.Series([550.0], index=pd.to_datetime(["2026-01-20"]))
    m = pf.mark_to_market(snap, cfg, prices, gold)
    assert m.loc["IDX", "estimate"] == pytest.approx(2750)
    assert m.loc["ACT", "estimate"] == 1500 and not m.loc["ACT", "priced"]
    assert m.loc[pf.GOLD_ID, "estimate"] == pytest.approx(1100)


def test_band_room(cfg: pf.DashboardConfig) -> None:
    h = pf.holdings(_positions(), 500.0, cfg)
    room = pf.band_room(h, cfg, "RV")
    assert room["to_target_eur"] == pytest.approx(0.0)
    # Equity must fall x so that 4000(1-x) / (10000 - 4000x) = 0.35.
    x = room["fall_to_lower_band"]
    assert 4000 * (1 - x) / (10000 - 4000 * x) == pytest.approx(0.35)


def test_load_snapshots(tmp_path: Path) -> None:
    (tmp_path / "2026-01-02.json").write_text(
        json.dumps(
            {"data": "2026-01-02", "or_eur_oz": 1.0, "posicions": {"cash": 5}, "senyals": {"x": 1}}
        )
    )
    (tmp_path / "2025-12-01.json").write_text(
        json.dumps({"data": "2025-12-01", "posicions": {"cash": 4}})
    )
    s = pf.load_snapshots(tmp_path)
    assert [x.date.year for x in s] == [2025, 2026]
    assert s[-1].signals == {"x": 1.0}
