"""KronosTrading — local portfolio dashboard.

Run:  make dashboard   (or: streamlit run src/kronostrading/dashboard/app.py)
Reads the personal configuration and snapshots from private/portfolio/ (outside git).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from kronostrading.dashboard import portfolio as pf
from kronostrading.policy import metrics as mt
from kronostrading.policy.library import DESCRIPTIONS, MarketData, standard_returns
from kronostrading.policy.series import fred_path, fred_series, yahoo_close
from kronostrading.policy.simulate import Policy, simulate

ROOT = Path(__file__).resolve().parents[3]
PRIVATE = Path(os.environ.get("KT_PRIVATE_DIR", ROOT / "private"))
CFG_PATH = PRIVATE / "portfolio" / "config.local.yaml"
SNAP_DIR = PRIVATE / "portfolio" / "snapshots"
STRAT_PATH = PRIVATE / "portfolio" / "strategies.json"
CACHE = ROOT / "var" / "cache"
PRICE_MAX_AGE_H = 12.0

BLOCK_COLORS = {"RV": "#3b6fb6", "OR": "#d4a017", "RF": "#5a9e6f"}
LINE_COLORS = ["#3b6fb6", "#c0504d", "#5a9e6f", "#8064a2", "#f79646", "#4bacc6", "#7f7f7f"]

st.set_page_config(page_title="KronosTrading · Cartera", page_icon="📈", layout="wide")


# ----------------------------------------------------------------------------- formatting
def eur(x: float, dec: int = 0) -> str:
    if x is None or not np.isfinite(x):
        return "—"
    s = f"{x:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} €"


def pct(x: float | None, dec: int = 1, sign: bool = False) -> str:
    if x is None or not np.isfinite(x):
        return "—"
    s = f"{x * 100:+.{dec}f}" if sign else f"{x * 100:.{dec}f}"
    return s.replace(".", ",") + " %"


def fig_style(fig: go.Figure, height: int = 380) -> go.Figure:
    fig.update_layout(
        template="plotly_white",
        height=height,
        margin={"l": 10, "r": 10, "t": 40, "b": 10},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0},
        hovermode="x unified",
    )
    return fig


# ----------------------------------------------------------------------------- data (cached)
def _mtime(p: Path) -> float:
    return p.stat().st_mtime if p.exists() else 0.0


@st.cache_data(show_spinner=False)
def load_cfg(_mt: float) -> pf.DashboardConfig:
    return pf.load_config(CFG_PATH)


@st.cache_data(show_spinner=False)
def load_snaps(_key: tuple[float, ...]) -> list[pf.Snapshot]:
    return pf.load_snapshots(SNAP_DIR)


@st.cache_data(show_spinner="Carregant dades de mercat…", ttl=3600)
def load_market(_nonce: int) -> MarketData:
    return standard_returns(CACHE, max_age_hours=24.0 * 7, fred_max_age_hours=None)


@st.cache_data(show_spinner="Actualitzant preus dels fons…", ttl=3600)
def load_prices(symbols: tuple[str, ...], _nonce: int) -> dict[str, pd.Series]:
    out = {}
    for s in symbols:
        try:
            out[s] = yahoo_close(s, CACHE, max_age_hours=PRICE_MAX_AGE_H)
        except Exception:  # a missing fund price must not break the dashboard
            continue
    return out


@st.cache_data(show_spinner=False, ttl=3600)
def daily(symbol: str, _nonce: int) -> pd.Series:
    try:
        return yahoo_close(symbol, CACHE, max_age_hours=PRICE_MAX_AGE_H)
    except Exception:
        return pd.Series(dtype=float)


@st.cache_data(show_spinner=False)
def fred(sid: str, _mt: float) -> pd.Series:
    try:
        return fred_series(sid, CACHE)
    except Exception:
        return pd.Series(dtype=float)


# ----------------------------------------------------------------------------- policies
def scaled_policy(
    block_mix: dict[str, dict[str, float]],
    block_w: dict[str, float],
    rebalance: str,
    bands: dict[str, tuple[float, float]] | None = None,
) -> Policy:
    """Build a policy from block weights and the proxy mix inside each block."""
    w: dict[str, float] = {}
    blocks: dict[str, list[str]] = {}
    for b, mix in block_mix.items():
        tot = sum(mix.values())
        for k, v in mix.items():
            if v <= 0 or block_w.get(b, 0.0) <= 0:
                continue
            w[k] = w.get(k, 0.0) + block_w[b] * v / tot
            blocks.setdefault(b, []).append(k)
    s = sum(w.values())
    w = {k: v / s for k, v in w.items()}
    blocks = {b: list(dict.fromkeys(v)) for b, v in blocks.items()}
    bands = {b: v for b, v in (bands or {}).items() if b in blocks}
    mode = rebalance if (rebalance != "bands" or bands) else "monthly"
    return Policy(weights=w, blocks=blocks, bands=bands, rebalance=mode)  # type: ignore[arg-type]


def mix_from_holdings(h: pd.DataFrame, cfg: pf.DashboardConfig) -> dict[str, dict[str, float]]:
    w = pf.proxy_weights(h, cfg)
    blocks = pf.proxy_blocks(h, cfg)
    return {b: {k: w[k] for k in ks} for b, ks in blocks.items()}


def run_policy(
    ret: pd.DataFrame,
    pol: Policy,
    trend: tuple[bool, int] = (False, 10),
    world_level: pd.Series | None = None,
    rv_proxies: list[str] | None = None,
) -> pd.Series:
    cols = list(pol.weights)
    r = ret[cols].dropna()
    if not trend[0] or world_level is None or not rv_proxies:
        return simulate(r, pol).equity
    sma = world_level.rolling(trend[1]).mean()
    on = (world_level > sma).reindex(r.index).fillna(True)
    base = dict(pol.weights)
    off = dict(base)
    moved = sum(base.get(k, 0.0) for k in rv_proxies)
    for k in rv_proxies:
        if k in off:
            off[k] = 0.0
    if "Cash" not in off:
        off["Cash"] = 0.0
        r = ret[[*cols, "Cash"]].dropna()
        base["Cash"] = 0.0
    off["Cash"] += moved
    tg = pd.DataFrame([base if o else off for o in on.reindex(r.index).fillna(True)], index=r.index)
    pol2 = Policy(weights=base, rebalance="monthly")
    return simulate(r, pol2, targets=tg).equity


# ----------------------------------------------------------------------------- guard
if not CFG_PATH.exists() or not SNAP_DIR.exists():
    st.error(
        f"No trobo la configuració privada a `{CFG_PATH}` o els snapshots a `{SNAP_DIR}`. "
        "Aquest tauler llegeix les dades personals de `private/`, fora de git."
    )
    st.stop()

cfg = load_cfg(_mtime(CFG_PATH))
snaps = load_snaps(tuple(_mtime(p) for p in sorted(SNAP_DIR.glob("*.json"))))
if not snaps:
    st.error("No hi ha cap snapshot a private/portfolio/snapshots/.")
    st.stop()

if "nonce" not in st.session_state:
    st.session_state["nonce"] = 0

# ----------------------------------------------------------------------------- sidebar
with st.sidebar:
    st.title("📈 Cartera")
    page = st.radio(
        "Pantalla", ["Avui", "Risc", "Laboratori", "Senyals"], label_visibility="collapsed"
    )
    st.divider()
    snap_labels = [f"{s.date:%d/%m/%Y}" for s in snaps]
    sel = st.selectbox("Revisió de referència", snap_labels, index=len(snaps) - 1)
    snap = snaps[snap_labels.index(sel)]
    basis = st.radio(
        "Pesos calculats amb",
        ["Estimació d'avui", "Imports de la revisió"],
        help="L'estimació d'avui mou cada fons amb el seu preu diari des de la data de la revisió.",
    )
    if st.button("🔄 Actualitzar preus"):
        st.session_state["nonce"] += 1
        for p in (CACHE / "yahoo").glob("*.csv"):
            os.utime(p, (0, 0))  # mark stale so the next read refetches
        st.cache_data.clear()
        st.rerun()

nonce = int(st.session_state["nonce"])
market = load_market(nonce)
symbols = tuple(sorted({p.yahoo for p in cfg.positions.values() if p.yahoo}))
prices = load_prices(symbols, nonce)
m2m = pf.mark_to_market(snap, cfg, prices, market.gold_eur_daily)
amounts = (
    m2m["estimate"].drop(pf.GOLD_ID, errors="ignore").to_dict()
    if basis == "Estimació d'avui"
    else dict(snap.positions)
)
gold_px = float(market.gold_eur_daily.iloc[-1]) if basis == "Estimació d'avui" else snap.gold_eur_oz
h = pf.holdings(amounts, gold_px, cfg)
stress = pf.assumed_stress(h, cfg)
worst = float(stress.min().min()) if len(stress) else None
rules = pf.check_rules(h, cfg, worst)
fred_date = None
fp = fred_path("ICSA", CACHE)
if fp.exists():
    s_ = fred("ICSA", _mtime(fp))
    fred_date = s_.index[-1] if len(s_) else None

with st.sidebar:
    st.caption(
        f"Última revisió: **{snaps[-1].date:%d/%m/%Y}** · preus fins al "
        f"**{m2m['price_date'].max():%d/%m/%Y}** · dades mensuals fins al "
        f"**{market.returns.index[-1]:%m/%Y}**"
        + (f" · FRED fins al **{fred_date:%d/%m/%Y}**" if fred_date is not None else "")
    )
    st.caption("Dades privades: `private/`. No és assessorament financer.")


# ============================================================================= AVUI
def page_today() -> None:
    st.header("La cartera avui")
    total = float(m2m["estimate"].sum())
    total_snap = float(m2m["snapshot"].sum())
    inv = float(h["invested"].sum())
    prev = [s for s in snaps if s.date < snap.date]
    c = st.columns(4)
    c[0].metric(
        "Valor estimat avui", eur(total), f"{eur(total - total_snap)} des del {snap.date:%d/%m}"
    )
    c[1].metric(
        "Cartera invertida",
        eur(inv),
        help=f"Sense el fons d'emergència de {eur(cfg.emergency_fund)}",
    )
    if prev:
        p0 = prev[-1]
        t0 = sum(p0.positions.values()) + (
            cfg.physical_gold.oz * p0.gold_eur_oz if cfg.physical_gold else 0
        )
        flows = snap.flows
        c[2].metric(
            "Canvi des de la revisió anterior",
            eur(total_snap - t0 - flows),
            pct((total_snap - t0 - flows) / t0, 2, True) + f" (des del {p0.date:%d/%m})",
        )
    ok = sum(r.ok for r in rules)
    c[3].metric(
        "Regles de l'IPS",
        f"{ok} de {len(rules)} OK",
        "tot correcte" if ok == len(rules) else "hi ha alertes",
        delta_color="normal" if ok == len(rules) else "inverse",
    )
    unpriced = m2m[~m2m["priced"]]["label"].tolist()
    st.caption(
        "Estimació: cada fons es mou amb el seu valor liquidatiu (que arriba amb 1-2 dies de retard). "
        f"Sense preu diari (es manté l'import de la revisió): {', '.join(unpriced) or 'cap'}. "
        + " ".join(f"{p.label}: {p.yahoo_note}." for p in cfg.positions.values() if p.yahoo_note)
    )

    left, right = st.columns([3, 2])
    with left:
        st.subheader("Pesos contra les bandes")
        bw = pf.block_weights(h, cfg)
        fig = go.Figure()
        for i, (_bid, row) in enumerate(bw.iterrows()):
            if np.isfinite(row["lo"]):
                fig.add_shape(
                    type="rect",
                    x0=row["lo"] * 100,
                    x1=row["hi"] * 100,
                    y0=i - 0.4,
                    y1=i + 0.4,
                    fillcolor="rgba(255,165,0,0.10)",
                    line={"color": "#ff9f1c", "width": 2},
                    layer="above",
                )
            fig.add_shape(
                type="line",
                x0=row["target"] * 100,
                x1=row["target"] * 100,
                y0=i - 0.45,
                y1=i + 0.45,
                line={"color": "#e63946", "width": 3},
                layer="above",
            )
        fig.add_trace(
            go.Bar(
                y=[r["label"] for _, r in bw.iterrows()],
                x=bw["weight"].astype(float) * 100,
                orientation="h",
                marker_color=[BLOCK_COLORS.get(str(b), "#888") for b in bw.index],
                text=[pct(float(v)) for v in bw["weight"]],
                textposition="outside",
                hovertemplate="%{y}: %{x:.1f} %<extra></extra>",
            )
        )
        fig.update_xaxes(
            title="% de la cartera invertida", range=[0, max(70, float(bw["weight"].max()) * 110)]
        )
        fig.update_layout(showlegend=False)
        st.plotly_chart(fig_style(fig, 260), use_container_width=True)
        st.caption("Requadre taronja: banda de l'IPS · línia vermella: pes objectiu.")
        room = pf.band_room(h, cfg, "RV")
        cc = st.columns(2)
        if "fall_to_lower_band" in room:
            cc[0].info(
                f"La renda variable baixaria de la banda si la borsa cau un **{pct(room['fall_to_lower_band'])}** més."
            )
        tgt = room["to_target_eur"]
        cc[1].info(
            f"Per tornar a l'objectiu de RV: {'comprar' if tgt > 0 else 'vendre'} **{eur(abs(tgt))}** "
            "(només si la regla de bandes ho demana)."
        )
    with right:
        st.subheader("Regles de l'IPS")
        for r in rules:
            icon = "✅" if r.ok else "⚠️"
            st.markdown(f"{icon} {r.label}: **{pct(r.value)}**")
        expo = pf.exposure_values(h, cfg)
        st.caption(
            " · ".join(f"{k.capitalize()}: {pct(v)}" for k, v in expo.items())
            + " (exposicions estimades; cal validar-les amb un X-Ray)"
        )

    st.subheader("Composició")
    comp = h.copy()
    comp["block_label"] = comp["block"].map(lambda b: cfg.blocks[b].label)
    a, b = st.columns([2, 3])
    with a:
        fig = px.sunburst(
            comp.reset_index(),
            path=["block_label", "label"],
            values="invested",
            color="block",
            color_discrete_map=BLOCK_COLORS,
        )
        fig.update_traces(hovertemplate="%{label}: %{value:,.0f} €<extra></extra>")
        st.plotly_chart(fig_style(fig, 420), use_container_width=True)
    with b:
        tab = m2m.join(h[["block", "weight"]], how="left")
        ter = {pid: p.ter for pid, p in cfg.positions.items()}
        rows = []
        for pid, r in tab.sort_values("estimate", ascending=False).iterrows():
            rows.append(
                {
                    "Posició": r["label"],
                    "Bloc": cfg.blocks[str(r["block"])].label if pd.notna(r["block"]) else "",
                    "Revisió": eur(float(r["snapshot"])),
                    "Avui (est.)": eur(float(r["estimate"])),
                    "Canvi": pct(float(r["change"]), 1, True) if r["priced"] else "—",
                    "Pes": pct(float(r["weight"])) if pd.notna(r["weight"]) else "—",
                    "Cost": pct(ter.get(str(pid)) or float("nan"), 2) if ter.get(str(pid)) else "—",
                }
            )
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True, height=420)
    known = [
        (float(h.loc[k, "invested"]), cfg.positions[k].ter)
        for k in h.index
        if k in cfg.positions and cfg.positions[k].ter is not None
    ]
    if known:
        w_ter = sum(a_ * t for a_, t in known) / sum(a_ for a_, _ in known)
        st.caption(
            f"Cost corrent ponderat dels fons amb cost conegut: **{pct(w_ter, 2)}** (límit de l'IPS: 0,50 %)."
        )

    st.subheader("Historial de revisions")
    hist = pd.DataFrame(
        [
            {
                "data": s.date,
                "total": sum(s.positions.values())
                + (cfg.physical_gold.oz * s.gold_eur_oz if cfg.physical_gold else 0),
            }
            for s in snaps
        ]
    )
    fig = go.Figure(go.Scatter(x=hist["data"], y=hist["total"], mode="lines+markers", name="Total"))
    fig.add_trace(
        go.Scatter(
            x=[m2m["price_date"].max()],
            y=[total],
            mode="markers",
            name="Estimació d'avui",
            marker={"size": 11, "symbol": "star"},
        )
    )
    fig.update_yaxes(title="€")
    st.plotly_chart(fig_style(fig, 300), use_container_width=True)


# ============================================================================= RISC
@st.cache_data(show_spinner="Calculant la frontera…")
def frontier(mix_json: str, start: str, _nonce: int) -> pd.Series:
    mix = json.loads(mix_json)
    ret = market.returns.loc[start:]
    out = {}
    for rv in np.arange(0.0, 0.61, 0.02):
        rv = round(float(rv), 2)
        bw = {"RV": rv, "OR": 0.10, "RF": 0.90 - rv}
        bands = {"RV": (rv - 0.03, rv + 0.02), "OR": (0.08, 0.12)} if rv >= 0.03 else None
        pol = scaled_policy(mix, bw, "bands", bands)
        out[rv] = mt.max_drawdown(run_policy(ret, pol)).depth
    return pd.Series(out)


def page_risk() -> None:
    st.header("Risc")
    st.caption(
        "Totes les proves són estimacions. Les dades històriques són mensuals: les caigudes de dins del mes són més grans "
        "(el març del 2020 la borsa mundial va caure un 34 % en dades diàries i un 19 % en tancaments de mes)."
    )
    st.subheader("Proves d'estrès amb supòsits fixos (cartera.py)")
    s = stress.copy() * 100
    fig = go.Figure()
    fig.add_trace(
        go.Bar(x=s.index, y=s["refuge"], name="Or fent de refugi", marker_color="#3b6fb6")
    )
    fig.add_trace(
        go.Bar(x=s.index, y=s["forced"], name="Or amb vendes forçades", marker_color="#c0504d")
    )
    fig.add_hline(
        y=cfg.loss_limit * 100, line_dash="dash", line_color="red", annotation_text="límit −15 %"
    )
    fig.add_hline(
        y=cfg.design_loss * 100,
        line_dash="dot",
        line_color="orange",
        annotation_text="disseny −14 %",
    )
    fig.update_layout(barmode="group")
    fig.update_yaxes(title="% de la cartera invertida")
    st.plotly_chart(fig_style(fig, 360), use_container_width=True)

    st.subheader("La cartera d'avui a cada crisi des del 2001")
    eq_today, epi_today = pf.historical_stress(h, cfg, market.returns)
    mix = mix_from_holdings(h, cfg)
    pol_ips = scaled_policy(
        mix,
        {b: cfg.blocks[b].target for b in cfg.blocks},
        "bands",
        {b: cfg.blocks[b].band for b in cfg.blocks if cfg.blocks[b].band},
    )  # type: ignore[misc]
    eq_ips = run_policy(market.returns, pol_ips)
    epi_ips = pf.episode_table(eq_ips, cfg.episodes)
    c1, c2 = st.columns([3, 2])
    with c1:
        fig = go.Figure()
        for name, eq, col in (
            ("Cartera d'avui", eq_today, "#3b6fb6"),
            ("Política IPS", eq_ips, "#8064a2"),
        ):
            fig.add_trace(
                go.Scatter(x=eq.index, y=mt.drawdown(eq) * 100, name=name, line={"color": col})
            )
        fig.add_hline(y=cfg.loss_limit * 100, line_dash="dash", line_color="red")
        fig.update_yaxes(title="caiguda des del màxim (%)")
        st.plotly_chart(fig_style(fig, 380), use_container_width=True)
    with c2:
        tab = pd.DataFrame(
            {
                "Cartera d'avui": [pct(float(v)) for v in epi_today["depth"]],
                "Política IPS": [pct(float(v)) for v in epi_ips["depth"].reindex(epi_today.index)],
                "Mesos per recuperar": [
                    str(v) if v is not None else "encara no" for v in epi_today["months_to_recover"]
                ],
            },
            index=epi_today.index,
        )
        st.dataframe(tab, use_container_width=True, height=300)
        st.caption(
            "Simulació mensual amb índexs (vegeu els substituts a la validació). "
            "Els fons value s'aproximen amb el MSCI World Value, que en reprodueix malament el comportament."
        )

    st.subheader("Frontera: renda variable contra caiguda màxima")
    fr = frontier(json.dumps(mix, sort_keys=True), "2001-01-31", nonce)
    rv_now = float(pf.block_weights(h, cfg).loc["RV", "weight"])
    fig = go.Figure(
        go.Scatter(
            x=fr.index * 100,
            y=fr.values * 100,
            mode="lines+markers",
            name="caiguda màxima 2001-avui",
        )
    )
    fig.add_hline(
        y=cfg.loss_limit * 100, line_dash="dash", line_color="red", annotation_text="−15 %"
    )
    fig.add_hline(
        y=cfg.design_loss * 100, line_dash="dot", line_color="orange", annotation_text="−14 %"
    )
    fig.add_vline(x=rv_now * 100, line_dash="dot", annotation_text=f"avui {pct(rv_now)}")
    fig.update_xaxes(
        title="% de renda variable (or al 10 %, la resta renda fixa, composició d'avui)"
    )
    fig.update_yaxes(title="caiguda màxima (%)")
    st.plotly_chart(fig_style(fig, 360), use_container_width=True)
    ok = fr[fr >= cfg.loss_limit]
    if len(ok):
        st.info(
            f"Amb la composició d'avui, el màxim de renda variable que hauria respectat el −15 % és un **{ok.index.max() * 100:.0f} %**."
        )


# ============================================================================= LABORATORI
CORES = {
    "Regional (com ara)": None,
    "MSCI World": {"World": 1.0},
    "MSCI ACWI (un sol fons)": {"ACWI": 1.0},
    "Equiponderat": {"EqualW": 1.0},
    "Mínima volatilitat": {"MinVol": 1.0},
}
REBAL = {"Bandes (IPS)": "bands", "Mensual": "monthly", "Anual": "annual", "Mai": "never"}


def strategy_from_controls(
    c: dict[str, Any], regional: dict[str, float]
) -> tuple[Policy, list[str]]:
    core = CORES[c["core"]] or regional
    idx_share = c["index_share"] / 100
    rv_mix = {k: v * idx_share for k, v in core.items()}
    if idx_share < 1:
        rv_mix["Value"] = rv_mix.get("Value", 0.0) + (1 - idx_share)
    gh = c["gold_hedged"] / 100
    gold_mix = {"Gold": 1 - gh, "GoldH": gh}
    b_s, b_i, b_l = c["rf_bonds"] / 100, c["rf_infl"] / 100, c["rf_long"] / 100
    cash = max(1 - b_s - b_i - b_l, 0.0)
    rf_mix = {"Bond": b_s, "InflShort": b_i, "BondAll": b_l, "Cash": cash}
    rv, au = c["rv"] / 100, c["gold"] / 100
    bw = {"RV": rv, "OR": au, "RF": max(1 - rv - au, 0.0)}
    bands = {}
    if rv >= 0.03:
        bands["RV"] = (rv - 0.03, rv + 0.02)
    if au >= 0.02:
        bands["OR"] = (au - 0.02, au + 0.02)
    pol = scaled_policy(
        {"RV": rv_mix, "OR": gold_mix, "RF": rf_mix}, bw, REBAL[c["rebalance"]], bands
    )
    return pol, [k for k in rv_mix if rv_mix[k] > 0]


def load_strategies() -> dict[str, dict[str, Any]]:
    if STRAT_PATH.exists():
        data: dict[str, dict[str, Any]] = json.loads(STRAT_PATH.read_text(encoding="utf-8"))
        return data
    return {}


def page_lab() -> None:
    st.header("Laboratori d'estratègies")
    st.caption(
        "Prova estratègies actuals o futures amb la història del 2001 ençà. Res d'aquí és una recomanació: "
        "serveix per entendre el risc i el retorn de cada opció abans de decidir. Les simulacions són mensuals i sense impostos."
    )
    mix_now = mix_from_holdings(h, cfg)
    regional = {k: v for k, v in mix_now.get("RV", {}).items() if k != "Value"}
    tot_rv = sum(mix_now.get("RV", {}).values())
    idx_now = sum(regional.values()) / tot_rv if tot_rv else 0.4
    regional = (
        {k: v / sum(regional.values()) for k, v in regional.items()} if regional else {"World": 1.0}
    )
    gold_now = mix_now.get("OR", {})
    gh_now = gold_now.get("GoldH", 0.0) / sum(gold_now.values()) if gold_now else 0.0
    bw_now = pf.block_weights(h, cfg)

    saved = load_strategies()
    with st.expander("⚙️ La teva estratègia", expanded=True):
        c = st.columns(4)
        ctl: dict[str, Any] = {}
        ctl["rv"] = c[0].slider(
            "Renda variable %", 0, 60, round(float(bw_now.loc["RV", "weight"]) * 100)
        )
        ctl["gold"] = c[0].slider("Or %", 0, 30, round(float(bw_now.loc["OR", "weight"]) * 100))
        ctl["core"] = c[1].selectbox("Nucli indexat", list(CORES))
        ctl["index_share"] = c[1].slider(
            "Part indexada de la RV % (la resta, value)", 0, 100, round(idx_now * 100)
        )
        ctl["gold_hedged"] = c[2].slider("Or cobert a EUR %", 0, 100, round(gh_now * 100))
        ctl["rf_bonds"] = c[2].slider("Bons curts % de la RF", 0, 100, 45)
        ctl["rf_infl"] = c[3].slider("Bons lligats a la inflació % de la RF", 0, 50, 9)
        ctl["rf_long"] = c[3].slider("Bons llargs % de la RF", 0, 100, 0)
        c2 = st.columns(4)
        ctl["rebalance"] = c2[0].selectbox("Rebalanceig", list(REBAL))
        ctl["trend"] = c2[1].checkbox(
            "Filtre de tendència a la RV",
            help="La RV passa a monetari quan el MSCI World és sota la seva mitjana de N mesos. Exploratori.",
        )
        ctl["trend_months"] = c2[1].number_input(
            "Mesos de la mitjana", 3, 24, 10, disabled=not ctl["trend"]
        )
        ctl["start"] = c2[2].selectbox("Des de", ["2001", "2008", "2012", "2018", "2020"], index=0)
        compare = c2[3].multiselect("Estratègies desades a comparar", list(saved))
        if ctl["rf_bonds"] + ctl["rf_infl"] + ctl["rf_long"] > 100:
            st.warning("La renda fixa suma més del 100 %: el monetari queda a zero i es reescala.")
        sc = st.columns([3, 1])
        name = sc[0].text_input(
            "Nom per desar-la", placeholder="p. ex. RV 35 % amb ACWI i or sense cobrir"
        )
        if sc[1].button("💾 Desar", disabled=not name):
            saved[name] = ctl
            STRAT_PATH.write_text(json.dumps(saved, indent=1, ensure_ascii=False), encoding="utf-8")
            st.success(f"Desada: {name}")

    ret = market.returns.loc[f"{ctl['start']}-01-01" :]
    world = market.levels["World"]
    runs: dict[str, pd.Series] = {}
    pol_today = pf.portfolio_policy(h, cfg)
    runs["Cartera d'avui"] = run_policy(ret, pol_today)
    pol_ips = scaled_policy(
        mix_now,
        {b: cfg.blocks[b].target for b in cfg.blocks},
        "bands",
        {b: cfg.blocks[b].band for b in cfg.blocks if cfg.blocks[b].band},
    )  # type: ignore[misc]
    runs["Política IPS"] = run_policy(ret, pol_ips)
    pol_me, rvp = strategy_from_controls(ctl, regional)
    runs["La teva estratègia"] = run_policy(
        ret, pol_me, (bool(ctl["trend"]), int(ctl["trend_months"])), world, rvp
    )
    for n in compare:
        p_, rv_ = strategy_from_controls(saved[n], regional)
        runs[n] = run_policy(
            ret,
            p_,
            (bool(saved[n].get("trend")), int(saved[n].get("trend_months", 10))),
            world,
            rv_,
        )
    start = max(e.index[0] for e in runs.values())
    runs = {k: (e.loc[start:] / e.loc[start:].iloc[0]) for k, e in runs.items()}

    rows = {}
    for k, e in runs.items():
        s = mt.summary(e)
        rows[k] = {
            "Retorn anual": pct(s["cagr"], 2),
            "Volatilitat": pct(s["vol"]),
            "Caiguda màxima": pct(s["max_dd"]),
            "Pitjor any": pct(s["worst_year"]),
            "Pitjors 12 mesos": pct(s["worst_12m"]),
            "Anys negatius": f"{int(s['neg_years'])} de {int(s['n_years'])}",
            "Dins del −15 %": "✅" if s["max_dd"] >= cfg.loss_limit else "⚠️",
        }
    st.subheader(f"Resultats ({start:%m/%Y} → {max(e.index[-1] for e in runs.values()):%m/%Y})")
    st.dataframe(pd.DataFrame(rows).T, use_container_width=True)
    if start > pd.Timestamp(f"{ctl['start']}-01-31"):
        st.caption(f"Comença el {start:%m/%Y} perquè alguna sèrie triada no té dades abans.")
    if ctl["core"] in ("Equiponderat", "Mínima volatilitat"):
        st.caption(
            "⚠️ Aquests índexs es van llançar cap al 2008: la història anterior és una reconstrucció de MSCI. "
            "A més, no hi ha fons traspassables que els repliquin a MyInvestor."
        )
    if ctl["trend"]:
        st.caption(
            "⚠️ El filtre de tendència és optimista: senyal i execució a final de mes, sense el retard d'un traspàs "
            "ni les caigudes de dins del mes. Xoca amb el principi de l'IPS de no moure's per cops de mercat."
        )

    c1, c2 = st.columns(2)
    with c1:
        fig = go.Figure()
        for i, (k, e) in enumerate(runs.items()):
            fig.add_trace(
                go.Scatter(x=e.index, y=e.values * 100, name=k, line={"color": LINE_COLORS[i % 7]})
            )
        fig.update_yaxes(type="log", title="valor (100 = inici)")
        fig.update_layout(title="Evolució")
        st.plotly_chart(fig_style(fig, 400), use_container_width=True)
    with c2:
        fig = go.Figure()
        for i, (k, e) in enumerate(runs.items()):
            fig.add_trace(
                go.Scatter(
                    x=e.index, y=mt.drawdown(e) * 100, name=k, line={"color": LINE_COLORS[i % 7]}
                )
            )
        fig.add_hline(y=cfg.loss_limit * 100, line_dash="dash", line_color="red")
        fig.update_yaxes(title="caiguda (%)")
        fig.update_layout(title="Caigudes des del màxim")
        st.plotly_chart(fig_style(fig, 400), use_container_width=True)

    c3, c4 = st.columns(2)
    with c3:
        epi = {k: pf.episode_table(e, cfg.episodes)["depth"] for k, e in runs.items()}
        df = pd.DataFrame(epi).astype(float) * 100
        fig = go.Figure()
        for i, k in enumerate(df.columns):
            fig.add_trace(go.Bar(x=df.index, y=df[k], name=k, marker_color=LINE_COLORS[i % 7]))
        fig.update_layout(barmode="group", title="Caiguda a cada crisi")
        fig.update_yaxes(title="%")
        st.plotly_chart(fig_style(fig, 380), use_container_width=True)
    with c4:
        yr = pd.DataFrame({k: mt.calendar_year_returns(e) for k, e in runs.items()}) * 100
        fig = go.Figure()
        for i, k in enumerate(yr.columns):
            fig.add_trace(go.Bar(x=yr.index, y=yr[k], name=k, marker_color=LINE_COLORS[i % 7]))
        fig.update_layout(barmode="group", title="Rendiment per any")
        fig.update_yaxes(title="%")
        st.plotly_chart(fig_style(fig, 380), use_container_width=True)

    with st.expander("Composició de la teva estratègia"):
        st.dataframe(
            pd.DataFrame(
                {
                    "Pes": {
                        f"{k} — {DESCRIPTIONS.get(k, k)}": pct(v) for k, v in pol_me.weights.items()
                    }
                }
            ),
            use_container_width=True,
        )


# ============================================================================= SENYALS
def threshold_chart_log(*args: Any, **kwargs: Any) -> go.Figure:
    fig = threshold_chart(*args, **kwargs)
    fig.update_yaxes(type="log")
    return fig


def threshold_chart(
    s: pd.Series, thr: float, title: str, above_is_bad: bool, ytitle: str, since: str = "2000"
) -> go.Figure:
    s = s.loc[since:]
    fig = go.Figure(go.Scatter(x=s.index, y=s.values, name=title, line={"color": "#3b6fb6"}))
    fig.add_hline(
        y=thr,
        line_dash="dash",
        line_color="red" if above_is_bad else "green",
        annotation_text=f"llindar {thr:g}",
    )
    fig.update_layout(title=title, showlegend=False)
    fig.update_yaxes(title=ytitle)
    return fig_style(fig, 300)


def status(ok: bool, on: str, off: str) -> str:
    return f"🔴 {on}" if ok else f"⚪ {off}"


def page_signals() -> None:
    st.header("Senyals i context")
    st.caption(
        "Cap d'aquests senyals ordena compres ni vendes. Al costat de cadascun hi ha què en diu la validació amb dades."
    )
    rc = cfg.signals.recession
    st.subheader("Protocol de recessió (IPS)")
    icsa = fred("ICSA", _mtime(fred_path("ICSA", CACHE)))
    ig = fred("BAMLC0A0CM", _mtime(fred_path("BAMLC0A0CM", CACHE)))
    pmi_months = snap.signals.get("pmi_sota_50_mesos")
    a_val = float(icsa.iloc[-1]) if len(icsa) else snap.signals.get("atur", float("nan"))
    i_val = float(ig.iloc[-1]) if len(ig) else snap.signals.get("ig", float("nan"))
    a_on = a_val > rc.get("claims_threshold", 250000)
    i_on = i_val > rc.get("ig_threshold", 1.0)
    p_on = (pmi_months or 0) >= rc.get("pmi_months", 2)
    c = st.columns(4)
    c[0].metric(
        "Peticions d'atur EUA",
        f"{a_val:,.0f}".replace(",", "."),
        status(a_on, "ACTIU", "no"),
        delta_color="off",
        delta_arrow="off",
        help=f"Llindar: {rc.get('claims_threshold', 250000):,.0f}. Dada setmanal de FRED.",
    )
    c[1].metric(
        "Diferencial deute de qualitat",
        f"{i_val:.2f} %".replace(".", ","),
        status(i_on, "ACTIU", "no"),
        delta_color="off",
        delta_arrow="off",
        help="Llindar: 1,00 %. ICE BofA US Corporate OAS (FRED).",
    )
    c[2].metric(
        "Mesos amb el PMI compost < 50",
        "—" if pmi_months is None else f"{pmi_months:.0f}",
        status(p_on, "ACTIU", "no"),
        delta_color="off",
        delta_arrow="off",
        help="No hi ha font gratuïta del PMI compost: surt del camp `senyals` de l'última revisió.",
    )
    n_on = int(a_on) + int(i_on) + int(p_on)
    c[3].metric(
        "Senyals actius",
        f"{n_on} de 3",
        "s'activa el protocol" if n_on >= 2 else "no s'activa",
        delta_color="off",
        delta_arrow="off",
    )
    g1, g2 = st.columns(2)
    if len(icsa):
        g1.plotly_chart(
            threshold_chart_log(
                icsa.resample("ME").mean(),
                rc.get("claims_threshold", 250000),
                "Peticions d'atur (mitjana mensual)",
                True,
                "peticions",
                "1990",
            ),
            use_container_width=True,
        )
    if len(ig):
        g2.plotly_chart(
            threshold_chart(
                ig, rc.get("ig_threshold", 1.0), "Diferencial IG (només 3 anys a FRED)", True, "%"
            ),
            use_container_width=True,
        )
    st.warning(
        "**Validació (H8):** amb aquests llindars de nivell, dos dels tres senyals haurien estat encesos gairebé sempre "
        "entre 1986 i 2014 (l'atur va estar per sobre de 250.000 tots els mesos). El protocol no distingeix les "
        "recessions, i l'acció que proposa (passar del 31 al 28 % de RV) només hauria estalviat 1,4 punts de caiguda el 2008."
    )

    st.subheader("Senyals de millora (només seguiment)")
    im = cfg.signals.improvement
    dxy = daily("DX-Y.NYB", nonce)
    tnx = daily("^TNX", nonce)
    brent = daily("BZ=F", nonce)
    vals = {
        "Índex del dòlar (DXY)": (dxy, im.get("dxy_below", 100), lambda v, t: v < t, "per sota de"),
        "Bo dels EUA a 10 anys (%)": (
            tnx,
            im.get("us10y_at_most", 4.5),
            lambda v, t: v <= t,
            "com a màxim",
        ),
        "Brent ($)": (brent, im.get("brent_at_most", 70), lambda v, t: v <= t, "com a màxim"),
    }
    c = st.columns(3)
    met = 0
    for i, (lab, (s, thr, fn, word)) in enumerate(vals.items()):
        if len(s):
            v = float(s.iloc[-1])
            okv = bool(fn(v, thr))
            met += okv
            c[i].metric(
                lab,
                f"{v:.2f}".replace(".", ","),
                f"{'✅ complert' if okv else '✖ no'} ({word} {thr:g})",
                delta_color="off",
                delta_arrow="off",
            )
            c[i].plotly_chart(
                threshold_chart(s.resample("W").last(), thr, lab, False, ""),
                use_container_width=True,
            )
    st.info(
        f"Condicions complertes: **{met} de 3**. **Validació (H9):** no han mostrat valor predictiu; l'efecte es concentra "
        "al període 2001-2013 i després desapareix o s'inverteix."
    )

    st.subheader("Or")
    g = market.gold_eur_daily
    if len(g):
        dd = g / g.cummax() - 1
        orw = (
            float(pf.block_weights(h, cfg).loc["OR", "weight"])
            if "OR" in cfg.blocks
            else float("nan")
        )
        c = st.columns(3)
        c[0].metric(
            "Or en EUR (unça)",
            eur(float(g.iloc[-1])),
            f"{pct(float(dd.iloc[-1]), 1, True)} des del màxim",
            delta_color="off",
            delta_arrow="off",
        )
        band = cfg.blocks["OR"].band if "OR" in cfg.blocks else None
        c[1].metric(
            "Pes de l'or a la cartera",
            pct(orw),
            f"banda {band[0] * 100:.0f}-{band[1] * 100:.0f} %" if band else "",
            delta_color="off",
            delta_arrow="off",
        )
        c[2].metric(
            "Què diu la regla",
            "dins la banda" if band and band[0] <= orw <= band[1] else "fora de la banda",
            "l'or es gestiona només amb la banda",
            delta_color="off",
            delta_arrow="off",
        )
        fig = go.Figure(go.Scatter(x=g.index, y=g.values, name="Or EUR", line={"color": "#d4a017"}))
        fig.update_layout(title="Or en EUR per unça")
        a, b = st.columns(2)
        a.plotly_chart(fig_style(fig, 300), use_container_width=True)
        fig = go.Figure(
            go.Scatter(
                x=dd.index,
                y=dd.values * 100,
                name="caiguda",
                fill="tozeroy",
                line={"color": "#d4a017"},
            )
        )
        fig.update_layout(title="Caiguda des del màxim (%)")
        b.plotly_chart(fig_style(fig, 300), use_container_width=True)
        st.info(
            "**Validació (H17):** després de les caigudes de l'or, els rendiments dels 3, 6 i 12 mesos següents han estat "
            "**més baixos**, no més alts (no significatiu). Que hagi caigut no és, per si sol, un senyal de compra."
        )

    st.subheader("Tipus de l'euro")
    ecb = fred("ECBDFR", _mtime(fred_path("ECBDFR", CACHE)))
    if len(ecb):
        st.plotly_chart(
            threshold_chart(
                ecb.resample("W").last(), 0.0, "Tipus de dipòsit del BCE (%)", False, "%"
            ),
            use_container_width=True,
        )
    if fred_date is not None:
        st.caption(
            f"Les sèries de FRED arriben fins al {fred_date:%d/%m/%Y}. FRED no respon des d'aquest PC: "
            "s'actualitzen des del servidor amb `make fred-refresh`."
        )


{"Avui": page_today, "Risc": page_risk, "Laboratori": page_lab, "Senyals": page_signals}[page]()
