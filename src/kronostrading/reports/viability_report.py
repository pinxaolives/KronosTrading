"""Phase 1b report: Markdown summary, CSV tables and a few plots."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from kronostrading.backtest.viability import ic_series

if TYPE_CHECKING:
    from kronostrading.backtest.runner import ViabilityResult


def _md(df: pd.DataFrame, floatfmt: str = "{:.4f}") -> str:
    """Minimal Markdown table (avoids the optional `tabulate` dependency)."""
    if df.empty:
        return "_(buit)_\n"
    cols = list(df.columns)
    lines = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for _, row in df.iterrows():
        cells = []
        for c in cols:
            v = row[c]
            if isinstance(v, float | np.floating):
                cells.append("" if not np.isfinite(v) else floatfmt.format(v))
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def _x(t: pd.Timestamp) -> float:
    return float(mdates.date2num(t.to_pydatetime()))  # type: ignore[no-untyped-call]


def _plot_equity(res: ViabilityResult, prefix: str, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(11, 5))
    for name, r in res.strategy_returns.items():
        if not name.startswith(prefix):
            continue
        eq = (1.0 + r.returns.dropna()).cumprod()
        lw = 2.2 if name.endswith(":kronos") else 1.0
        ax.plot(eq.index, eq.to_numpy(), label=name, linewidth=lw)
    ax.axvline(_x(res.spec.holdout_start), color="#9e9e9e", linestyle="--", linewidth=0.8)
    ax.set_yscale("log")
    ax.set_title(f"Corbes de capital (net de costos) {prefix}")
    ax.legend(fontsize=8, ncol=2)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _plot_pit(res: ViabilityResult, path: Path) -> None:
    h = res.spec.primary_horizon
    fig, axes = plt.subplots(1, 2, figsize=(11, 4), sharey=True)
    for ax, model in zip(axes, ("kronos", "bootstrap"), strict=True):
        p = res.frame[(res.frame["model"] == model) & (res.frame["h"] == h)]["pit"].dropna()
        ax.hist(p, bins=10, range=(0, 1), color="#5c6bc0", alpha=0.8)
        if len(p):
            ax.axhline(len(p) / 10, color="#ef5350", linestyle="--", linewidth=1)
        ax.set_title(f"PIT {model} (h={h}); pla = ben calibrat")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _plot_ic(res: ViabilityResult, path: Path) -> None:
    h = res.spec.primary_horizon
    rot = res.frame[res.frame["set"] == "rotation"]
    fig, ax = plt.subplots(figsize=(11, 4.5))
    for model in sorted(set(res.ranks["model"])):
        s = ic_series(rot, model, h)
        if len(s):
            lw = 2.2 if model == "kronos" else 1.0
            ax.plot(s.index, s.cumsum().to_numpy(), label=model, linewidth=lw)
    ax.axvline(_x(res.spec.holdout_start), color="#9e9e9e", linestyle="--", linewidth=0.8)
    ax.axhline(0, color="#000", linewidth=0.5)
    ax.set_title(f"RankIC acumulat, univers de rotació (h={h})")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


_VERDICT_TEXT = {
    "VIABLE": (
        "Kronos aporta valor estadístic **i** econòmic en algun mode. "
        "Es pot construir la fase 2 al seu voltant."
    ),
    "FILTER_ONLY": (
        "Kronos és millor en alguna mètrica estadística però no guanya després de costos. "
        "Com a molt, filtre secundari."
    ),
    "NOT_VIABLE": (
        "Kronos no supera els baselines. "
        "Segons el criteri fixat, el sistema passa a ser tècnic i de momentum."
    ),
    "INSUFFICIENT_DATA": "No hi ha prou dates per decidir. Cal completar el precàlcul.",
}


def write_report(res: ViabilityResult, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, df in {
        "coverage": res.coverage,
        "direction": res.direction,
        "calibration": res.calibration,
        "rank_ic": res.ranks,
        "strategies": res.strategies,
        "tests": res.verdict.tests,
        "diagnostics": res.diagnostics,
    }.items():
        df.to_csv(out_dir / f"{name}.csv", index=False)
    _plot_equity(res, "A:", out_dir / "equity_A_timing.png")
    _plot_equity(res, "B:", out_dir / "equity_B_rotation.png")
    _plot_pit(res, out_dir / "pit.png")
    _plot_ic(res, out_dir / "rank_ic.png")

    h = res.spec.primary_horizon
    s = res.spec
    v = res.verdict
    lines = [
        "# Fase 1b: informe de viabilitat de Kronos",
        "",
        f"**Veredicte: {v.label}.** {_VERDICT_TEXT[v.label]}",
        "",
        *[f"- {n}" for n in v.notes],
        "",
        f"Horitzó principal h={h} sessions; decisions cada {s.every} sessions; "
        f"tram reservat des de {s.holdout_start.date()}. Costos per costat: "
        f"mode A {s.timing_cost_bps:.1f} bps, mode B {s.rotation_cost_bps:.1f} bps "
        "(perfils de broker **no verificats**).",
        "",
        "> El període `pre` pot estar contaminat: no se sap fins a quina data "
        "es va entrenar Kronos. Només el `holdout` és net del tot, però és curt.",
        "",
        "## Tests preregistrats (docs/PHASE1B.md)",
        "",
        _md(v.tests),
        "## Diagnòstics",
        "",
        _md(res.diagnostics),
        "## Estratègies (net de costos)",
        "",
        _md(res.strategies[res.strategies["period"] != "all"]),
        "![A](equity_A_timing.png)",
        "",
        "![B](equity_B_rotation.png)",
        "",
        "## Rànquing (RankIC, univers de rotació)",
        "",
        _md(res.ranks[res.ranks["h"] == h]),
        "![IC](rank_ic.png)",
        "",
        "## Calibració",
        "",
        _md(res.calibration[res.calibration["h"] == h]),
        "![PIT](pit.png)",
        "",
        "## Encert direccional",
        "",
        _md(res.direction[res.direction["h"] == h]),
        "## Cobertura de dades",
        "",
        _md(res.coverage),
    ]
    path = out_dir / "REPORT.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
