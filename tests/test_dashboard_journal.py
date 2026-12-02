"""Evolution and journal logic on synthetic (non-personal) data."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from kronostrading.dashboard import journal as jn
from kronostrading.dashboard.portfolio import DashboardConfig, Snapshot

CFG = DashboardConfig.model_validate(
    {
        "blocks": {"RV": {"label": "E", "target": 0.5}, "RF": {"label": "B", "target": 0.5}},
        "physical_gold": {"oz": 1, "block": "RV"},
        "positions": {
            "A": {"label": "A", "block": "RV", "proxy": "World", "stress": "DM"},
            "B": {"label": "B", "block": "RF", "proxy": "Bond", "stress": "Bond"},
        },
    }
)


def _snaps() -> list[Snapshot]:
    return [
        Snapshot(pd.Timestamp("2026-01-01"), 100.0, {"A": 500.0, "B": 400.0}),
        Snapshot(pd.Timestamp("2026-02-01"), 110.0, {"A": 550.0, "B": 400.0}),
        Snapshot(pd.Timestamp("2026-03-01"), 110.0, {"A": 550.0, "B": 600.0}, flows=200.0),
    ]


def test_period_table_and_twr() -> None:
    p = jn.period_table(_snaps(), CFG)
    assert p["value_start"].tolist() == [1000.0, 1060.0]
    assert p["ret"].iloc[0] == pytest.approx(0.06)
    assert p["result"].iloc[1] == pytest.approx(0.0)  # +200 came from outside
    t = jn.twr(p)
    assert t.iloc[0] == 0.0
    assert t.iloc[-1] == pytest.approx(0.06)


def test_contributions() -> None:
    s = _snaps()
    c = jn.contributions(s[0], s[1], CFG)
    assert c["A"] == 50 and c["OrFisic"] == 10 and c["B"] == 0


def test_reference_return() -> None:
    idx = pd.to_datetime(["2026-01-01", "2026-01-15", "2026-02-01"])
    ser = {
        "x": pd.Series([100.0, 105.0, 110.0], index=idx),
        "y": pd.Series([10.0, 10.0, 10.0], index=idx),
    }
    r = jn.reference_return(ser, {"x": 0.5, "y": 0.5}, idx[0], idx[2])
    assert r == pytest.approx(0.05)


def test_journal_roundtrip_and_brier(tmp_path: Path) -> None:
    j = jn.Journal(
        forecasts=[
            jn.Forecast("a", "rain", 0.8, date(2026, 1, 1), date(2026, 2, 1), outcome=True),
            jn.Forecast("b", "snow", 0.3, date(2026, 1, 1), date(2026, 2, 1), outcome=False),
            jn.Forecast("c", "sun", 0.5, date(2026, 1, 1), date(2027, 2, 1)),
        ],
        decisions=[jn.Decision(date(2026, 1, 5), "Switch X", amount=1000, review=date(2026, 6, 1))],
    )
    p = tmp_path / "journal.local.yaml"
    jn.save_journal(j, p)
    back = jn.load_journal(p)
    assert back == j
    score, n = jn.brier(back.forecasts)
    assert n == 2
    assert score == pytest.approx(((0.8 - 1) ** 2 + 0.3**2) / 2)


def test_bad_probability_rejected(tmp_path: Path) -> None:
    p = tmp_path / "j.yaml"
    p.write_text(
        "forecasts:\n"
        "  - {id: x, text: t, probability: 1.5, created: 2026-01-01, resolves: 2026-02-01}\n"
    )
    with pytest.raises(ValueError):
        jn.load_journal(p)
