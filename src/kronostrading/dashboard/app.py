"""KronosTrading — local portfolio dashboard.

Run:  make dashboard   (or: streamlit run src/kronostrading/dashboard/app.py)
Reads the personal configuration and snapshots from private/portfolio/ (outside git).
"""

from __future__ import annotations

import datetime as dt
import json
import os
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from kronostrading.dashboard import journal as jn
from kronostrading.dashboard import portfolio as pf
from kronostrading.dashboard import ui
from kronostrading.experts import claims as ec
from kronostrading.experts import extract, pipeline
from kronostrading.experts import impact as eim
from kronostrading.experts.youtube import Video, YouTubeError
from kronostrading.policy import metrics as mt
from kronostrading.policy.library import DESCRIPTIONS, MarketData, standard_returns
from kronostrading.policy.series import fred_path, fred_series, yahoo_close
from kronostrading.policy.simulate import Policy, simulate

ROOT = Path(__file__).resolve().parents[3]
PRIVATE = Path(os.environ.get("KT_PRIVATE_DIR", ROOT / "private"))
CFG_PATH = PRIVATE / "portfolio" / "config.local.yaml"
SNAP_DIR = PRIVATE / "portfolio" / "snapshots"
STRAT_PATH = PRIVATE / "portfolio" / "strategies.json"
JOURNAL_PATH = PRIVATE / "portfolio" / "journal.local.yaml"
CACHE = ROOT / "var" / "cache"
PRICE_MAX_AGE_H = 12.0

BLOCK_COLORS = ui.BLOCK
LINE_COLORS = ui.SERIES

st.set_page_config(page_title="KronosTrading · Cartera", page_icon="📈", layout="wide")
ui.register_template()
ui.inject_css()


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
    titled = bool(fig.layout.title.text)
    fig.update_layout(
        template="kronos",
        height=height,
        # A title sits on top and the legend just above the plot, so they never collide.
        margin={"l": 12, "r": 16, "t": 78 if titled else 44, "b": 24},
        title={"y": 0.985, "yanchor": "top", "x": 0.01, "xanchor": "left"} if titled else {},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.01, "x": 0, "title": None},
        hovermode="x unified",
    )
    return fig


def signed(df: pd.DataFrame, cols: list[str]) -> Any:
    """Colour text cells that start with + (green) or - (red); for st.dataframe."""

    def color(v: object) -> str:
        s = str(v).strip()
        if s.startswith("+") and s.strip("+0,. %€") != "":
            return f"color: {ui.GOOD_TEXT}"
        if s.startswith(("-", "−")) and s.strip("-−0,. %€") != "":
            return f"color: {ui.TONE_COLOR['bad']}"
        return ""

    return df.style.map(color, subset=[c for c in cols if c in df.columns])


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
NAV_ICONS = {
    "Avui": ":material/dashboard:",
    "Evolució": ":material/trending_up:",
    "Risc": ":material/shield:",
    "Laboratori": ":material/science:",
    "Fons": ":material/account_balance:",
    "Senyals": ":material/sensors:",
    "Previsions i diari": ":material/menu_book:",
    "Experts": ":material/record_voice_over:",
}

with st.sidebar:
    ui.brand("Cartera", "Seguiment de l'IPS")
    with st.container(key="nav"):
        page = st.radio(
            "Pantalla",
            list(NAV_ICONS),
            format_func=lambda p: f"{NAV_ICONS[p]}&nbsp;&nbsp;{p}",
            label_visibility="collapsed",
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
    if st.button("Actualitzar preus", icon=":material/refresh:", width="stretch"):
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
    st.markdown(
        '<div class="kt-fresh">'
        f"Última revisió <b>{snaps[-1].date:%d/%m/%Y}</b><br>"
        f"Preus fins al <b>{m2m['price_date'].max():%d/%m/%Y}</b><br>"
        f"Dades mensuals fins al <b>{market.returns.index[-1]:%m/%Y}</b>"
        + (f"<br>FRED fins al <b>{fred_date:%d/%m/%Y}</b>" if fred_date is not None else "")
        + "</div>",
        unsafe_allow_html=True,
    )
    st.caption("Dades privades a `private/`. No és assessorament financer.")


# ============================================================================= AVUI
def page_today() -> None:
    ui.page_header(
        "La cartera avui",
        "Valor, pesos contra les bandes i compliment de les regles de la política d'inversió.",
        "Avui",
    )
    total = float(m2m["estimate"].sum())
    total_snap = float(m2m["snapshot"].sum())
    inv = float(h["invested"].sum())
    prev = [s for s in snaps if s.date < snap.date]
    ok = sum(r.ok for r in rules)
    d_today = total - total_snap
    cards = [
        ui.Kpi(
            "Valor estimat avui",
            eur(total),
            ui.pill(("+" if d_today >= 0 else "") + eur(d_today), "good" if d_today >= 0 else "bad")
            + f" des del {snap.date:%d/%m}",
            ui.BLUE,
        ),
        ui.Kpi(
            "Cartera invertida",
            eur(inv),
            ui.esc(f"Sense el fons d'emergència ({eur(cfg.emergency_fund)})"),
            ui.AQUA,
        ),
    ]
    if prev:
        p0 = prev[-1]
        t0 = sum(p0.positions.values()) + (
            cfg.physical_gold.oz * p0.gold_eur_oz if cfg.physical_gold else 0
        )
        chg = total_snap - t0 - snap.flows
        cards.append(
            ui.Kpi(
                "Des de la revisió anterior",
                ("+" if chg >= 0 else "") + eur(chg),
                ui.pill(pct(chg / t0, 2, True), "good" if chg >= 0 else "bad")
                + f" del {p0.date:%d/%m} al {snap.date:%d/%m}",
                ui.POS if chg >= 0 else ui.NEG,
            )
        )
    n_bad = len(rules) - ok
    cards.append(
        ui.Kpi(
            "Regles de l'IPS",
            f"{ok} de {len(rules)}",
            ui.pill("tot correcte", "good")
            if not n_bad
            else ui.pill(f"{n_bad} alerta{'es' if n_bad > 1 else ''}", "warn") + " es compleixen",
            ui.GOOD if not n_bad else ui.WARN,
        )
    )
    ui.kpis(cards)
    unpriced = m2m[~m2m["priced"]]["label"].tolist()
    st.caption(
        "Estimació: cada fons es mou amb el seu valor liquidatiu (que arriba amb 1-2 dies de retard). "
        f"Sense preu diari (es manté l'import de la revisió): {', '.join(unpriced) or 'cap'}. "
        + " ".join(f"{p.label}: {p.yahoo_note}." for p in cfg.positions.values() if p.yahoo_note)
    )

    left, right = st.columns([3, 2], gap="large")
    with left:
        st.subheader("Pesos contra les bandes")
        bw = pf.block_weights(h, cfg)
        xmax = max(70.0, float(bw["weight"].max()) * 115)
        fig = go.Figure()
        labels = [str(r["label"]) for _, r in bw.iterrows()]
        fig.add_trace(  # track
            go.Bar(
                y=labels,
                x=[xmax] * len(bw),
                orientation="h",
                marker={"color": ui.rgba(ui.INK, 0.04), "cornerradius": 6},
                width=0.62,
                hoverinfo="skip",
                showlegend=False,
            )
        )
        notes = []
        for i, (_bid, row) in enumerate(bw.iterrows()):
            w = float(row["weight"])
            has_band = bool(np.isfinite(row["lo"]))
            inside = (not has_band) or (row["lo"] <= w <= row["hi"])
            if has_band:
                fig.add_shape(
                    type="rect",
                    x0=row["lo"] * 100,
                    x1=row["hi"] * 100,
                    y0=i - 0.36,
                    y1=i + 0.36,
                    fillcolor=ui.rgba(ui.INK, 0.10),
                    line={"color": ui.rgba(ui.INK, 0.45), "width": 1, "dash": "dot"},
                    layer="below",
                )
            fig.add_shape(
                type="line",
                x0=row["target"] * 100,
                x1=row["target"] * 100,
                y0=i - 0.42,
                y1=i + 0.42,
                line={"color": ui.INK, "width": 3},
            )
            band_txt = (
                f"banda {pct(row['lo'], 0)}–{pct(row['hi'], 0)}" if has_band else "sense banda"
            )
            state = "✓ dins" if inside else "! fora"
            color = ui.GOOD_TEXT if inside else ui.WARN
            notes.append(
                f"<b>{pct(w)}</b>  <span style='color:{color}'>{state}</span>"
                f"<br><span style='color:{ui.INK_3}'>objectiu {pct(row['target'], 0)} · {band_txt}</span>"
            )
        fig.add_trace(
            go.Bar(
                y=labels,
                x=bw["weight"].astype(float) * 100,
                orientation="h",
                width=0.34,
                marker={"color": [BLOCK_COLORS.get(str(b), ui.INK_2) for b in bw.index]},
                hovertemplate="%{y}: %{x:.1f} %<extra></extra>",
                showlegend=False,
            )
        )
        for i, txt in enumerate(notes):
            fig.add_annotation(
                x=xmax,
                y=i,
                text=txt,
                showarrow=False,
                xanchor="left",
                align="left",
                xshift=12,
                font={"size": 11.5, "color": ui.INK},
            )
        fig.update_xaxes(range=[0, xmax], showgrid=False, showticklabels=False)
        fig.update_yaxes(showgrid=False, tickfont={"size": 13, "color": ui.INK}, automargin=True)
        fig = fig_style(fig, 250)
        fig.update_layout(
            barmode="overlay", hovermode="closest", margin={"l": 8, "r": 215, "t": 12, "b": 8}
        )
        st.plotly_chart(fig, width="stretch", theme=None)
        st.caption("Barra: pes actual · zona puntejada: banda de l'IPS · traç blanc: pes objectiu.")
        room = pf.band_room(h, cfg, "RV")
        tips = []
        if "fall_to_lower_band" in room:
            tips.append(
                "La renda variable sortiria de la banda si la borsa cau un "
                f"<b>{pct(room['fall_to_lower_band'])}</b> més."
            )
        tgt = room["to_target_eur"]
        tips.append(
            f"Per tornar a l'objectiu de RV caldria {'comprar' if tgt > 0 else 'vendre'} "
            f"<b>{eur(abs(tgt))}</b>, però només si la regla de bandes ho demana."
        )
        ui.callouts(tips)
    with right:
        st.subheader("Regles de l'IPS")
        ui.rule_rows((r.ok, r.label, "", pct(r.value)) for r in rules)
        expo = pf.exposure_values(h, cfg)
        st.caption(
            " · ".join(f"{k.capitalize()}: {pct(v)}" for k, v in expo.items())
            + " (exposicions estimades; cal validar-les amb un X-Ray)"
        )

    st.subheader("Composició")
    comp = h.copy()
    comp["block_label"] = comp["block"].map(lambda b: cfg.blocks[b].label)
    a, b = st.columns([1, 1], gap="large")
    with a:
        fig = px.treemap(
            comp.reset_index(),
            path=["block_label", "label"],
            values="invested",
            color="block",
            color_discrete_map=BLOCK_COLORS,
        )
        fig.update_traces(
            texttemplate="<b>%{label}</b><br>%{value:,.0f} €<br>%{percentRoot:.1%}",
            hovertemplate="<b>%{label}</b><br>%{value:,.0f} € · %{percentRoot:.1%}<extra></extra>",
            marker={"cornerradius": 6, "line": {"width": 2, "color": ui.PAGE}},
            tiling={"pad": 3},
            pathbar={"visible": False},
            root={"color": "rgba(0,0,0,0)"},
            textfont={"color": "#ffffff", "size": 12},
        )
        fig = fig_style(fig, 440)
        fig.update_layout(margin={"l": 0, "r": 0, "t": 8, "b": 0})
        st.plotly_chart(fig, width="stretch", theme=None)
    with b:
        tab = m2m.join(h[["block", "weight"]], how="left")
        ter = {pid: p.ter for pid, p in cfg.positions.items()}
        rows = []
        for pid, r in tab.sort_values("estimate", ascending=False).iterrows():
            t_ = ter.get(str(pid))
            rows.append(
                {
                    "Posició": r["label"],
                    "Bloc": cfg.blocks[str(r["block"])].label if pd.notna(r["block"]) else "",
                    "Avui (est.)": float(r["estimate"]),
                    "Canvi": pct(float(r["change"]), 1, True) if r["priced"] else "—",
                    "Pes": float(r["weight"]) * 100 if pd.notna(r["weight"]) else float("nan"),
                    "Cost": t_ * 100 if t_ else float("nan"),
                }
            )
        top = max([float(np.nan_to_num(r["Pes"])) for r in rows] + [30.0])
        st.dataframe(
            pd.DataFrame(rows),
            hide_index=True,
            width="stretch",
            height=440,
            column_config={
                "Avui (est.)": st.column_config.NumberColumn(format="%,.0f €"),
                "Pes": st.column_config.ProgressColumn(
                    format="%.1f %%", min_value=0, max_value=top
                ),
                "Cost": st.column_config.NumberColumn(format="%.2f %%"),
            },
        )
    known = [
        (float(h.loc[k, "invested"]), cfg.positions[k].ter)
        for k in h.index
        if k in cfg.positions and cfg.positions[k].ter is not None
    ]
    if known:
        w_ter = sum(a_ * t for a_, t in known) / sum(a_ for a_, _ in known)
        st.caption(f"Cost corrent ponderat dels fons amb cost conegut: **{pct(w_ter, 2)}**.")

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
    lo_ = float(min(hist["total"].min(), total))
    hi_ = float(max(hist["total"].max(), total))
    pad = max((hi_ - lo_) * 0.25, hi_ * 0.005)
    fig = go.Figure(
        go.Scatter(
            x=hist["data"],
            y=hist["total"],
            mode="lines+markers",
            name="Revisions",
            line={"color": ui.BLUE, "width": 2.5},
            marker={"size": 8, "color": ui.BLUE, "line": {"width": 2, "color": ui.PAGE}},
            fill="tozeroy",
            fillcolor=ui.rgba(ui.BLUE, 0.12),
            hovertemplate="%{x|%d/%m/%Y}: %{y:,.0f} €<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=[m2m["price_date"].max()],
            y=[total],
            mode="markers+text",
            name="Estimació d'avui",
            marker={
                "size": 13,
                "symbol": "star",
                "color": ui.AQUA,
                "line": {"width": 2, "color": ui.PAGE},
            },
            text=[eur(total)],
            textposition="top center",
            textfont={"color": ui.INK, "size": 12},
            hovertemplate="Avui (est.): %{y:,.0f} €<extra></extra>",
        )
    )
    fig.update_yaxes(range=[lo_ - pad, hi_ + pad], tickformat=",.0f", ticksuffix=" €")
    fig.update_xaxes(tickformat="%d/%m")
    fig = fig_style(fig, 300)
    fig.update_layout(hovermode="closest")
    st.plotly_chart(fig, width="stretch", theme=None)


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
    ui.page_header(
        "Risc",
        "Què passaria en una crisi: proves d'estrès, crisis històriques i la frontera entre renda variable i caiguda màxima.",
        "Protecció",
    )
    st.caption(
        "Totes les proves són estimacions. Les dades històriques són mensuals: les caigudes de dins del mes són més grans "
        "(el març del 2020 la borsa mundial va caure un 34 % en dades diàries i un 19 % en tancaments de mes)."
    )
    st.subheader("Proves d'estrès amb supòsits fixos (cartera.py)")
    s = stress.copy() * 100
    fig = go.Figure()
    fig.add_trace(go.Bar(x=s.index, y=s["refuge"], name="Or fent de refugi", marker_color=ui.BLUE))
    fig.add_trace(
        go.Bar(x=s.index, y=s["forced"], name="Or amb vendes forçades", marker_color=ui.ORANGE)
    )
    fig.add_hline(
        y=cfg.loss_limit * 100,
        line_dash="dash",
        line_color=ui.BAD,
        annotation_text=f"límit {pct(cfg.loss_limit, 0)}",
    )
    fig.add_hline(
        y=cfg.design_loss * 100,
        line_dash="dot",
        line_color=ui.WARN,
        annotation_text=f"disseny {pct(cfg.design_loss, 0)}",
    )
    fig.update_layout(barmode="group")
    fig.update_yaxes(title="% de la cartera invertida")
    st.plotly_chart(fig_style(fig, 360), width="stretch", theme=None)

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
            ("Cartera d'avui", eq_today, ui.BLUE),
            ("Política IPS", eq_ips, ui.VIOLET),
        ):
            fig.add_trace(
                go.Scatter(x=eq.index, y=mt.drawdown(eq) * 100, name=name, line={"color": col})
            )
        fig.add_hline(y=cfg.loss_limit * 100, line_dash="dash", line_color=ui.BAD)
        fig.update_yaxes(title="caiguda des del màxim (%)")
        st.plotly_chart(fig_style(fig, 380), width="stretch", theme=None)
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
        st.dataframe(tab, width="stretch", height=300)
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
        y=cfg.loss_limit * 100,
        line_dash="dash",
        line_color=ui.BAD,
        annotation_text=f"límit {pct(cfg.loss_limit, 0)}",
        annotation_position="bottom left",
    )
    fig.add_hline(
        y=cfg.design_loss * 100,
        line_dash="dot",
        line_color=ui.WARN,
        annotation_text=f"disseny {pct(cfg.design_loss, 0)}",
        annotation_position="top left",
    )
    fig.add_vline(x=rv_now * 100, line_dash="dot", annotation_text=f"avui {pct(rv_now)}")
    fig.update_xaxes(
        title="% de renda variable (or al 10 %, la resta renda fixa, composició d'avui)"
    )
    fig.update_yaxes(title="caiguda màxima (%)")
    st.plotly_chart(fig_style(fig, 360), width="stretch", theme=None)
    ok = fr[fr >= cfg.loss_limit]
    if len(ok):
        st.info(
            f"Amb la composició d'avui, el màxim de renda variable que hauria respectat el {pct(cfg.loss_limit, 0)} és un **{ok.index.max() * 100:.0f} %**."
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
    ui.page_header(
        "Laboratori d'estratègies",
        "Compara polítiques amb dades reals des del 2001: pesos, rebalanceig i filtres de tendència.",
        "Simulació",
    )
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
        compare = c2[3].multiselect(
            "Estratègies desades a comparar", list(saved), placeholder="Cap"
        )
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
            f"Dins del {pct(cfg.loss_limit, 0)}": "✅" if s["max_dd"] >= cfg.loss_limit else "⚠️",
        }
    st.subheader(f"Resultats ({start:%m/%Y} → {max(e.index[-1] for e in runs.values()):%m/%Y})")
    st.dataframe(pd.DataFrame(rows).T, width="stretch")
    if start > pd.Timestamp(f"{ctl['start']}-01-31"):
        st.caption(f"Comença el {start:%m/%Y} perquè alguna sèrie triada no té dades abans.")
    if ctl["core"] in ("Equiponderat", "Mínima volatilitat"):
        st.caption(
            "⚠️ Aquests índexs es van llançar cap al 2008: la història anterior és una reconstrucció de MSCI. "
            "A més, no hi ha fons traspassables que els repliquin al bròquer actual."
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
                go.Scatter(
                    x=e.index,
                    y=e.values * 100,
                    name=k,
                    line={"color": LINE_COLORS[i % len(LINE_COLORS)]},
                )
            )
        fig.update_yaxes(type="log", title="valor (100 = inici)")
        fig.update_layout(title="Evolució")
        st.plotly_chart(fig_style(fig, 400), width="stretch", theme=None)
    with c2:
        fig = go.Figure()
        for i, (k, e) in enumerate(runs.items()):
            fig.add_trace(
                go.Scatter(
                    x=e.index,
                    y=mt.drawdown(e) * 100,
                    name=k,
                    line={"color": LINE_COLORS[i % len(LINE_COLORS)]},
                )
            )
        fig.add_hline(y=cfg.loss_limit * 100, line_dash="dash", line_color=ui.BAD)
        fig.update_yaxes(title="caiguda (%)")
        fig.update_layout(title="Caigudes des del màxim")
        st.plotly_chart(fig_style(fig, 400), width="stretch", theme=None)

    c3, c4 = st.columns(2)
    with c3:
        epi = {k: pf.episode_table(e, cfg.episodes)["depth"] for k, e in runs.items()}
        df = pd.DataFrame(epi).astype(float) * 100
        fig = go.Figure()
        for i, k in enumerate(df.columns):
            fig.add_trace(
                go.Bar(x=df.index, y=df[k], name=k, marker_color=LINE_COLORS[i % len(LINE_COLORS)])
            )
        fig.update_layout(barmode="group", title="Caiguda a cada crisi")
        fig.update_yaxes(title="%")
        st.plotly_chart(fig_style(fig, 380), width="stretch", theme=None)
    with c4:
        yr = pd.DataFrame({k: mt.calendar_year_returns(e) for k, e in runs.items()}) * 100
        fig = go.Figure()
        for i, k in enumerate(yr.columns):
            fig.add_trace(
                go.Bar(x=yr.index, y=yr[k], name=k, marker_color=LINE_COLORS[i % len(LINE_COLORS)])
            )
        fig.update_layout(barmode="group", title="Rendiment per any")
        fig.update_yaxes(title="%")
        st.plotly_chart(fig_style(fig, 380), width="stretch", theme=None)

    with st.expander("Composició de la teva estratègia"):
        st.dataframe(
            pd.DataFrame(
                {
                    "Pes": {
                        f"{k} — {DESCRIPTIONS.get(k, k)}": pct(v) for k, v in pol_me.weights.items()
                    }
                }
            ),
            width="stretch",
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
    fig = go.Figure(go.Scatter(x=s.index, y=s.values, name=title, line={"color": ui.BLUE}))
    fig.add_hline(
        y=thr,
        line_dash="dash",
        line_color=ui.BAD if above_is_bad else ui.GOOD,
        annotation_text=f"llindar {thr:g}",
    )
    fig.update_layout(title=title, showlegend=False)
    fig.update_yaxes(title=ytitle)
    return fig_style(fig, 300)


def status(ok: bool, on: str, off: str) -> str:
    return f"🔴 {on}" if ok else f"⚪ {off}"


def page_signals() -> None:
    ui.page_header(
        "Senyals i context",
        "El protocol de recessió de l'IPS, els senyals de millora i el context de l'or i els tipus.",
        "Mercat",
    )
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
            width="stretch",
        )
    if len(ig):
        g2.plotly_chart(
            threshold_chart(
                ig, rc.get("ig_threshold", 1.0), "Diferencial IG (només 3 anys a FRED)", True, "%"
            ),
            width="stretch",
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
                width="stretch",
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
        fig = go.Figure(go.Scatter(x=g.index, y=g.values, name="Or EUR", line={"color": ui.YELLOW}))
        fig.update_layout(title="Or en EUR per unça")
        a, b = st.columns(2)
        a.plotly_chart(fig_style(fig, 300), width="stretch")
        fig = go.Figure(
            go.Scatter(
                x=dd.index,
                y=dd.values * 100,
                name="caiguda",
                fill="tozeroy",
                line={"color": ui.YELLOW},
            )
        )
        fig.update_layout(title="Caiguda des del màxim (%)")
        b.plotly_chart(fig_style(fig, 300), width="stretch")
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
            width="stretch",
            theme=None,
        )
    if fred_date is not None:
        st.caption(
            f"Les sèries de FRED arriben fins al {fred_date:%d/%m/%Y}. FRED no respon des d'aquest PC: "
            "s'actualitzen des del servidor amb `make fred-refresh`."
        )


# ============================================================================= EVOLUCIÓ
def ref_series() -> dict[str, pd.Series]:
    out = {}
    for leg in cfg.reference:
        out[leg.label] = (
            market.gold_eur_daily if leg.series == "gold_eur" else daily(leg.series, nonce)
        )
    return out


def page_evolution() -> None:
    ui.page_header(
        "Evolució",
        "Com ha anat la cartera entre revisions, contra la referència, i què ha sumat i què ha restat.",
        "Rendiment",
    )
    st.caption(
        "Rendiment entre revisions, net d'aportacions, comparat amb la cartera de referència de l'IPS "
        "(índexs als pesos objectiu). L'IPS avalua la política en períodes de 5 anys: uns pocs mesos són soroll."
    )
    if len(snaps) < 2:
        st.info("Calen com a mínim dues revisions.")
        return
    periods = jn.period_table(snaps, cfg)
    refs = ref_series()
    weights = {leg.label: leg.weight for leg in cfg.reference}
    if refs and all(len(s) for s in refs.values()):
        periods["ref"] = [
            jn.reference_return(refs, weights, r.start, r.end) for r in periods.itertuples()
        ]
    else:
        periods["ref"] = float("nan")
    # Period from the last review to today, with the estimate.
    last = snaps[-1]
    v_last = jn.snapshot_total(last, cfg)
    today_total = float(m2m["estimate"].sum())
    today = pd.Timestamp(m2m["price_date"].max())
    live = None
    if today > last.date:
        live = {
            "start": last.date,
            "end": today,
            "value_start": v_last,
            "value_end": today_total,
            "flows": 0.0,
            "result": today_total - v_last,
            "ret": today_total / v_last - 1,
            "ref": jn.reference_return(refs, weights, last.date, today) if refs else float("nan"),
        }
    allp = pd.concat([periods, pd.DataFrame([live])], ignore_index=True) if live else periods
    cum = (1 + allp["ret"]).cumprod() - 1
    cum_ref = (1 + allp["ref"]).cumprod() - 1
    dates = [allp["start"].iloc[0], *allp["end"].tolist()]
    c_p, c_r = float(cum.iloc[-1]), float(cum_ref.iloc[-1])
    diff = c_p - c_r
    ui.kpis(
        [
            ui.Kpi(
                "Cartera",
                pct(c_p, 2, True),
                ui.esc(f"des del {dates[0]:%d/%m/%Y}"),
                ui.POS if c_p >= 0 else ui.NEG,
            ),
            ui.Kpi("Referència de l'IPS", pct(c_r, 2, True), "índexs als pesos objectiu", ui.INK_2),
            ui.Kpi(
                "Diferència",
                pct(diff, 2, True),
                ui.pill(
                    "per davant" if diff >= 0 else "per darrere", "good" if diff >= 0 else "bad"
                )
                + ui.esc(f" {len(allp)} períodes" + (", l'últim estimat" if live else "")),
                ui.GOOD if diff >= 0 else ui.WARN,
            ),
        ]
    )
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=[0, *(cum_ref * 100).tolist()],
            mode="lines+markers",
            name="Referència IPS",
            line={"dash": "dash", "color": ui.INK_2, "width": 2},
            marker={"size": 7, "color": ui.INK_2},
            hovertemplate="Referència: %{y:+.2f} %<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=[0, *(cum * 100).tolist()],
            mode="lines+markers",
            name="Cartera",
            line={"color": ui.BLUE, "width": 2.5},
            marker={"size": 9, "color": ui.BLUE, "line": {"width": 2, "color": ui.PAGE}},
            fill="tozeroy",
            fillcolor=ui.rgba(ui.BLUE, 0.10),
            hovertemplate="Cartera: %{y:+.2f} %<extra></extra>",
        )
    )
    fig.update_yaxes(title="rendiment acumulat", ticksuffix=" %", zeroline=True)
    fig.update_xaxes(tickformat="%d/%m")
    st.plotly_chart(fig_style(fig, 340), width="stretch", theme=None)

    tab = pd.DataFrame(
        {
            "Des de": [f"{d:%d/%m/%Y}" for d in allp["start"]],
            "Fins a": [
                f"{d:%d/%m/%Y}" + (" (est.)" if live and i == len(allp) - 1 else "")
                for i, d in enumerate(allp["end"])
            ],
            "Valor inicial": [eur(v) for v in allp["value_start"]],
            "Valor final": [eur(v) for v in allp["value_end"]],
            "Aportacions": [eur(v) for v in allp["flows"]],
            "Resultat": [eur(v) for v in allp["result"]],
            "Cartera": [pct(v, 2, True) for v in allp["ret"]],
            "Referència": [pct(v, 2, True) for v in allp["ref"]],
            "Diferència": [
                pct(a - b, 2, True) for a, b in zip(allp["ret"], allp["ref"], strict=True)
            ],
        }
    )
    st.dataframe(
        signed(tab, ["Resultat", "Cartera", "Referència", "Diferència"]),
        hide_index=True,
        width="stretch",
    )
    st.caption(
        "Referència: "
        + " · ".join(f"{leg.weight * 100:.0f} % {leg.label}" for leg in cfg.reference)
        + ". Sense rebalanceig dins de cada període."
    )

    st.subheader("Què ha sumat i què ha restat")
    opts = [f"{a.date:%d/%m/%Y} → {b.date:%d/%m/%Y}" for a, b in pairwise(snaps)]
    pick = st.selectbox("Període", opts, index=len(opts) - 1)
    i = opts.index(pick)
    contrib = jn.contributions(snaps[i], snaps[i + 1], cfg)
    labels = {pid: p.label for pid, p in cfg.positions.items()}
    if cfg.physical_gold:
        labels[pf.GOLD_ID] = cfg.physical_gold.label
    contrib = contrib[contrib.abs() > 0.5]
    fig = go.Figure(
        go.Bar(
            y=[labels.get(k, k) for k in contrib.index],
            x=contrib.values,
            orientation="h",
            marker_color=[ui.NEG if v < 0 else ui.POS for v in contrib.values],
            text=[("+" if v >= 0 else "") + eur(float(v)) for v in contrib.values],
            textposition="outside",
            textfont={"color": ui.INK_2, "size": 11},
            cliponaxis=False,
            hovertemplate="%{y}: %{x:,.0f} €<extra></extra>",
        )
    )
    fig.update_xaxes(title=None, ticksuffix=" €", zeroline=True, zerolinecolor=ui.AXIS)
    fig.update_yaxes(showgrid=False)
    st.plotly_chart(fig_style(fig, 60 + 28 * max(len(contrib), 1)), width="stretch", theme=None)
    big = contrib[contrib.abs() > 0.2 * max(contrib.abs().max(), 1)]
    if snaps[i + 1].flows or (len(big) >= 2 and (big > 0).any() and (big < 0).any()):
        st.caption(
            "Si en aquest període hi ha hagut traspassos entre fons o aportacions, una part dels canvis no és rendiment: "
            "cal interpretar-los a mà."
        )


# ============================================================================= FONS
@st.cache_data(show_spinner=False, ttl=3600)
def fund_month(symbol: str, _nonce: int) -> pd.Series:
    s = daily(symbol, _nonce)
    return s.resample("ME").last().dropna() if len(s) else s


def fund_stats(m: pd.Series) -> dict[str, float]:
    r = m.pct_change().dropna()
    out: dict[str, float] = {}
    for yrs in (1, 3, 5):
        if len(m) > 12 * yrs:
            out[f"{yrs}a"] = float((m.iloc[-1] / m.iloc[-1 - 12 * yrs]) ** (1 / yrs) - 1)
    out["total"] = mt.cagr(m) if len(m) > 12 else float("nan")
    out["vol"] = mt.ann_vol(r) if len(r) > 6 else float("nan")
    out["dd"] = mt.max_drawdown(m).depth if len(m) > 2 else float("nan")
    return out


def page_funds() -> None:
    ui.page_header(
        "Fons", "Cada fons al detall: història, costos i alternatives possibles.", "Posicions"
    )
    st.caption(
        "Cost, comportament de cada fons contra el seu índex de referència i alternatives trobades. "
        "Les alternatives no estan verificades una per una (sobretot si es poden traspassar)."
    )
    rows = []
    for pid, row in h.iterrows():
        p = cfg.positions.get(str(pid))
        if p is None:
            continue
        ter = p.ter
        rows.append(
            {
                "Posició": p.label,
                "Import": eur(float(row["invested"])),
                "Cost anual": pct(ter, 2) if ter else "—",
                "Cost en €/any": eur(float(row["invested"]) * ter) if ter else "—",
                "ISIN": p.isin or "—",
            }
        )
    total_cost = sum(
        float(h.loc[k, "invested"]) * (cfg.positions[k].ter or 0)
        for k in h.index
        if k in cfg.positions
    )
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    st.caption(f"Cost total estimat dels fons amb cost conegut: **{eur(total_cost)} l'any**.")

    priced = [pid for pid, p in cfg.positions.items() if p.yahoo and pid in h.index]
    pick = st.selectbox("Fitxa del fons", priced, format_func=lambda k: cfg.positions[k].label)
    p = cfg.positions[pick]
    m = fund_month(p.yahoo or "", nonce)
    if not len(m):
        st.warning("No hi ha preus d'aquest fons.")
        return
    proxy = p.proxy if isinstance(p.proxy, str) else None
    c = st.columns(5)
    stt = fund_stats(m)
    c[0].metric("Retorn 1 any", pct(stt.get("1a"), 1, True))
    c[1].metric("Retorn anual 3 anys", pct(stt.get("3a"), 1, True))
    c[2].metric(f"Retorn anual des del {m.index[0]:%Y}", pct(stt["total"], 1, True))
    c[3].metric("Volatilitat", pct(stt["vol"]))
    c[4].metric("Caiguda màxima", pct(stt["dd"]))
    if p.yahoo_note:
        st.caption(f"Nota: {p.yahoo_note}.")
    fig = go.Figure()
    base = m / m.iloc[0] * 100
    fig.add_trace(go.Scatter(x=base.index, y=base.values, name=p.label))
    if proxy and proxy in market.returns.columns:
        pr = market.returns[proxy].loc[m.index[0] + pd.offsets.MonthEnd(1) :]
        lv = (1 + pr).cumprod() * 100
        fig.add_trace(
            go.Scatter(
                x=lv.index,
                y=lv.values,
                name=f"Índex: {DESCRIPTIONS.get(proxy, proxy)}",
                line={"dash": "dash"},
            )
        )
        t = mt.tracking(pr, m.pct_change().dropna())
        st.caption(
            f"Contra l'índex ({int(t['n'])} mesos): correlació {t['corr']:.3f}, diferència anual "
            f"{pct(t['diff_ann'], 1, True)}, error de seguiment {pct(t['te'])}."
        )
    for alt in cfg.alternatives.get(pick, []):
        if alt.yahoo:
            am = fund_month(alt.yahoo, nonce)
            am = am.loc[m.index[0] :] if len(am) else am
            if len(am) > 1:
                fig.add_trace(
                    go.Scatter(
                        x=am.index,
                        y=(am / am.iloc[0] * 100).values,
                        name=f"Alternativa: {alt.label}",
                        line={"dash": "dot"},
                    )
                )
    fig.update_yaxes(title="valor (100 = inici)")
    st.plotly_chart(fig_style(fig, 380), width="stretch", theme=None)
    alts = cfg.alternatives.get(pick, [])
    if alts:
        amount = float(h.loc[pick, "invested"]) if pick in h.index else 0.0
        st.subheader("Alternatives")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Fons": a.label,
                        "ISIN": a.isin or "—",
                        "Cost": pct(a.ter, 2) if a.ter is not None else "—",
                        "Estalvi €/any": eur(amount * ((p.ter or 0) - a.ter))
                        if a.ter is not None and p.ter is not None
                        else "—",
                        "Nota": a.note,
                    }
                    for a in alts
                ]
            ),
            hide_index=True,
            width="stretch",
        )
        st.caption(
            "Estalvi positiu = l'alternativa és més barata. Un canvi de fons segueix les regles de l'IPS "
            "(traspàs, i entrada al diari de decisions si és un moviment gran)."
        )


# ============================================================================= PREVISIONS I DIARI
def page_journal() -> None:
    ui.page_header(
        "Previsions i diari de decisions",
        "Previsions amb probabilitat per mesurar l'encert, i el registre de cada decisió important.",
        "Disciplina",
    )
    j = jn.load_journal(JOURNAL_PATH)
    today_d = pd.Timestamp.today().date()
    score, n = jn.brier(j.forecasts)
    open_f = [f for f in j.forecasts if f.outcome is None]
    due = [f for f in open_f if f.resolves <= today_d]
    c = st.columns(4)
    c[0].metric("Previsions obertes", len(open_f))
    c[1].metric("Vençudes per resoldre", len(due))
    c[2].metric("Resoltes", n)
    c[3].metric(
        "Puntuació de Brier",
        "—" if n == 0 else f"{score:.3f}".replace(".", ","),
        help="Mitjana de (probabilitat − resultat)². 0,25 equival a tirar una moneda; com més baix, millor.",
    )
    if n < 20:
        st.caption(
            f"Amb {n} previsions resoltes, la puntuació encara no diu res: calen unes 20 perquè les probabilitats "
            "es puguin considerar validades (regla de la skill). No han de moure diners per si soles."
        )

    st.subheader("Previsions")
    tab = pd.DataFrame(
        [
            {
                "Previsió": f.text,
                "Probabilitat": pct(f.probability, 0),
                "Creada": f"{f.created:%d/%m/%Y}",
                "Es resol": f"{f.resolves:%d/%m/%Y}",
                "Resultat": "✅ sí"
                if f.outcome is True
                else (
                    "❌ no"
                    if f.outcome is False
                    else ("⏰ vençuda" if f.resolves <= today_d else "oberta")
                ),
                "Nota": f.note,
            }
            for f in sorted(j.forecasts, key=lambda x: x.resolves)
        ]
    )
    st.dataframe(tab, hide_index=True, width="stretch")
    a, b = st.columns(2)
    with a.form("resolve"):
        st.markdown("**Resoldre una previsió**")
        if open_f:
            fid = st.selectbox(
                "Previsió",
                [f.id for f in open_f],
                format_func=lambda i: next(f.text for f in open_f if f.id == i),
            )
            out = st.radio("Resultat", ["Sí, s'ha complert", "No"], horizontal=True)
            note = st.text_input("Font o nota")
            if st.form_submit_button("Desar el resultat"):
                for f in j.forecasts:
                    if f.id == fid:
                        f.outcome = out.startswith("Sí")
                        f.note = note or f.note
                jn.save_journal(j, JOURNAL_PATH)
                st.success("Desat.")
                st.rerun()
        else:
            st.caption("No hi ha previsions obertes.")
            st.form_submit_button("Desar el resultat", disabled=True)
    with b.form("new_forecast", clear_on_submit=True):
        st.markdown("**Nova previsió** (binària i comprovable)")
        text = st.text_input(
            "Previsió", placeholder="p. ex. El BCE abaixa tipus abans del 30/06/2027"
        )
        prob = st.slider("Probabilitat %", 1, 99, 50)
        res = st.date_input("Es resol el", value=today_d + dt.timedelta(days=90))
        src = st.text_input("Font", placeholder="revisió mensual, expert…")
        if st.form_submit_button("Afegir") and text:
            j.forecasts.append(
                jn.Forecast(
                    id=f"{today_d:%Y-%m-%d}-{len(j.forecasts) + 1}",
                    text=text,
                    probability=prob / 100,
                    created=today_d,
                    resolves=res,
                    source=src,
                )
            )
            jn.save_journal(j, JOURNAL_PATH)
            st.success("Afegida.")
            st.rerun()
    if n:
        cal = jn.calibration(j.forecasts)
        fig = go.Figure()
        fig.add_trace(
            go.Scatter(
                x=[0, 100],
                y=[0, 100],
                mode="lines",
                name="calibratge perfecte",
                line={"dash": "dot"},
            )
        )
        fig.add_trace(
            go.Scatter(
                x=cal["mean_p"] * 100,
                y=cal["hit_rate"] * 100,
                mode="markers+text",
                name="les teves previsions",
                text=[f"n={k}" for k in cal["n"]],
                textposition="top center",
                marker={"size": 12},
            )
        )
        fig.update_xaxes(title="probabilitat donada (%)", range=[0, 100])
        fig.update_yaxes(title="s'han complert (%)", range=[0, 100])
        st.plotly_chart(fig_style(fig, 320), width="stretch", theme=None)

    st.subheader("Diari de decisions")
    st.caption(
        "L'IPS demana una entrada per a cada moviment gran: hipòtesi, què la refutaria i data de revisió."
    )
    drows = []
    for d in sorted(j.decisions, key=lambda x: x.date, reverse=True):
        flags = []
        if d.amount and d.amount > 3000 and not d.refutation:
            flags.append("falta què la refutaria")
        if d.review and d.review <= today_d:
            flags.append("revisió vençuda")
        drows.append(
            {
                "Data": f"{d.date:%d/%m/%Y}",
                "Decisió": d.title,
                "Import": eur(d.amount) if d.amount else "—",
                "Estat": d.status,
                "Revisió": f"{d.review:%d/%m/%Y}" if d.review else "—",
                "Hipòtesi": d.hypothesis,
                "Què la refutaria": d.refutation,
                "Avisos": ", ".join(flags),
            }
        )
    st.dataframe(pd.DataFrame(drows), hide_index=True, width="stretch")
    with st.form("new_decision", clear_on_submit=True):
        st.markdown("**Nova decisió**")
        cc = st.columns(3)
        title = cc[0].text_input("Decisió")
        amount = cc[1].number_input("Import (€)", min_value=0.0, step=100.0)
        review = cc[2].date_input("Data de revisió", value=today_d + dt.timedelta(days=90))
        hyp = st.text_input("Hipòtesi (per què)")
        ref = st.text_input("Què la refutaria (què et faria desfer-la)")
        status = st.selectbox("Estat", ["decidit", "fet", "pendent", "descartat"])
        if st.form_submit_button("Afegir al diari") and title:
            j.decisions.append(
                jn.Decision(
                    date=today_d,
                    title=title,
                    amount=amount or None,
                    hypothesis=hyp,
                    refutation=ref,
                    review=review,
                    status=status,
                )
            )
            jn.save_journal(j, JOURNAL_PATH)
            st.success("Afegida.")
            st.rerun()

    soon = sorted(
        [(f.resolves, f"Es resol: {f.text}") for f in open_f if f.resolves >= today_d]
        + [
            (d.review, f"Revisió: {d.title}")
            for d in j.decisions
            if d.review and d.review >= today_d
        ],
    )[:8]
    if soon:
        st.subheader("Properes dates")
        for when, what in soon:
            st.markdown(f"- **{when:%d/%m/%Y}** · {what}")


# ============================================================================= EXPERTS
EXPERTS_DIR = PRIVATE / "experts"
EXPERTS_PATH = EXPERTS_DIR / "experts.local.yaml"
CLAIMS_PATH = EXPERTS_DIR / "claims.local.yaml"
ARROW = {"up": "↑", "down": "↓"}
BUCKETS = {
    "borsa_mundial": "Borsa mundial",
    "borsa_europa": "Borsa europea",
    "borsa_japo": "Borsa japonesa",
    "emergents": "Emergents",
    "or": "Or",
    "dolar": "Dòlar (+ = més fort)",
    "tipus": "Tipus del bo EUA a 10 anys",
}
STATUS = {
    "open": "oberta",
    "hit": "✅ encert",
    "miss": "❌ error",
    "vague": "no verificable",
    "no_data": "sense preus",
}
KINDS = {
    "direction": "direcció (puja o baixa)",
    "level": "nivell en una data",
    "touch": "toca un nivell abans d'una data",
    "event": "esdeveniment (es resol a mà)",
    "vague": "no verificable",
}


def fmt_move(move: float | None, unit: str) -> str:
    if move is None or not np.isfinite(move):
        return "sense xifra"
    if unit == "yield":
        return f"{move:+.2f} pp".replace(".", ",")
    return f"{move:+.0f} %".replace(".", ",")


def view_cell(v: pd.Series) -> str:
    cond = " (condicional)" if v["conditional"] else ""
    return f"{ARROW.get(str(v['direction']), '')} {fmt_move(v['move'], str(v['unit']))} · {v['horizon']:%m/%Y}{cond}"


def page_experts() -> None:
    ui.page_header(
        "Opinions d'experts",
        "Què diuen els experts que segueixes, si encerten més que l'atzar i què li passaria a la cartera si tinguessin raó.",
        "Experts",
    )
    st.info(
        "Cap opinió no mou diners per si sola: mana l'IPS. Un expert no té pes fins que té unes 20 "
        "afirmacions resoltes i encerta més que el que encertaria qualsevol per defecte (la *taxa base*). "
        "Ja vam provar les condicions d'un analista que són a l'IPS (H9) i no tenien valor predictiu."
    )
    ef = ec.load_experts(EXPERTS_PATH)
    cf = ec.load_claims(CLAIMS_PATH)
    if not ef.experts:
        st.warning("Encara no hi ha cap expert. Afegeix el primer canal aquí sota.")
        experts_admin(ef)
        return
    names = {e.id: e.name for e in ef.experts}
    today_d = pd.Timestamp.today().date()
    syms = tuple(
        sorted(
            {
                ec.INSTRUMENTS[c.instrument].yahoo
                for c in cf.claims
                if c.instrument in ec.INSTRUMENTS
            }
        )
    )
    px_ = load_prices(syms, nonce) if syms else {}
    ev = ec.evaluate(cf.claims, px_, today_d)
    pending_v = [v for v in cf.videos if v.pending]

    c = st.columns(4)
    c[0].metric("Experts", len(ef.experts))
    c[1].metric(
        "Vídeos analitzats",
        sum(v.processed is not None for v in cf.videos),
        f"{len(pending_v)} pendents" if pending_v else None,
        delta_color="off",
        delta_arrow="off",
    )
    c[2].metric("Afirmacions", len(cf.claims))
    n_res = int(ev["status"].isin(["hit", "miss"]).sum()) if len(ev) else 0
    c[3].metric("Resoltes", n_res)
    process_panel(len(pending_v))

    # --- scorecard
    st.subheader("Historial de cada expert")
    if len(ev):
        sc = ec.scorecard(ev)
        tab = pd.DataFrame(
            {
                "Expert": [names.get(str(i), str(i)) for i in sc.index],
                "Afirmacions": sc["claims"].astype(int),
                "No verificables": [pct(x, 0) for x in sc["vague_share"]],
                "Obertes": sc["open"].astype(int),
                "Resoltes": sc["resolved"].astype(int),
                "Encerts": [pct(x, 0) for x in sc["hit_rate"]],
                "Taxa base": [pct(x, 0) for x in sc["base_rate"]],
                "Avantatge": [pct(x, 0, True) for x in sc["edge"]],
                "Brier": [
                    "—" if not np.isfinite(b) else f"{b:.3f} (n={n})".replace(".", ",")
                    for b, n in zip(sc["brier"], sc["n_brier"], strict=True)
                ],
                "Prou mostra": ["sí" if e else "encara no" for e in sc["enough"]],
            }
        )
        st.dataframe(tab, hide_index=True, width="stretch")
        st.caption(
            "**Taxa base**: com sovint s'hauria complert l'afirmació per pura estadística, amb els preus "
            "dels 20 anys anteriors al dia que es va dir (sense mirar el futur). Dir «la borsa pujarà d'aquí a un "
            "any» encerta prop del 70 % de les vegades sense saber res. **Avantatge** = encerts − taxa base: "
            "només un avantatge positiu i sostingut amb 20 o més afirmacions resoltes diu alguna cosa."
        )
    else:
        st.caption("Encara no hi ha afirmacions.")

    # --- open views
    views = ec.open_views(cf.claims, px_, today_d)
    st.subheader("Què opina cadascú ara")
    if views.empty:
        st.caption("No hi ha opinions obertes amb data i actiu concrets.")
    else:
        v2 = views.copy()
        v2["Actiu"] = [ec.INSTRUMENTS[str(i)].label for i in v2["instrument"]]
        v2["Expert"] = [names.get(str(e), str(e)) for e in v2["expert"]]
        v2["cell"] = [view_cell(r) for _, r in v2.iterrows()]
        mat = v2.pivot_table(index="Actiu", columns="Expert", values="cell", aggfunc="last").fillna(
            ""
        )
        st.dataframe(mat, width="stretch")
        disagree = [
            ec.INSTRUMENTS[str(i)].label
            for i, g in views.groupby("instrument")
            if g["direction"].nunique() > 1
        ]
        st.caption(
            "Cada casella: direcció, moviment que implica des d'avui i data límit. "
            + (
                f"**Discrepen** en: {', '.join(disagree)}."
                if disagree
                else "Cap discrepància entre experts."
            )
        )

        # --- scenario
        st.subheader("Si l'expert té raó, què li passa a la cartera?")
        betas = eim.betas_to_world(market.returns.dropna(subset=["World"]))
        options = [*sorted(views["expert"].unique().tolist()), "__consens__"]
        who = st.selectbox(
            "Escenari",
            options,
            format_func=lambda e: (
                "Consens (mediana dels experts)" if e == "__consens__" else names.get(e, e)
            ),
        )
        mine = views if who == "__consens__" else views[views["expert"] == who]
        buckets = eim.consensus_shocks(views) if who == "__consens__" else eim.bucket_shocks(mine)
        if not buckets:
            st.caption(
                "Aquest expert no dona cap xifra ni nivell sobre actius que tinguis; no es pot convertir en escenari."
            )
        else:
            shocks = eim.proxy_shocks(buckets, betas)
            imp = eim.scenario_impact(h, cfg, shocks)
            inv = float(h["invested"].sum())
            loss = float(imp["change"].sum())
            k = st.columns(3)
            k[0].metric(
                "Canvi de la cartera invertida",
                eur(loss),
                pct(loss / inv, 1, True),
                delta_color="normal",
            )
            k[1].metric(
                "Límit de pèrdua de l'IPS",
                pct(cfg.loss_limit, 0),
                "dins del límit" if loss / inv >= cfg.loss_limit else "el supera",
                delta_color="normal" if loss / inv >= cfg.loss_limit else "inverse",
                delta_arrow="off",
            )
            k[2].metric("Horitzó de les opinions", f"fins al {mine['horizon'].max():%m/%Y}")
            st.markdown(
                "**Supòsits de l'escenari:** "
                + "; ".join(
                    f"{BUCKETS.get(b, b)} {fmt_move(v if b == 'tipus' else v * 100, 'yield' if b == 'tipus' else 'price')}"
                    for b, v in buckets.items()
                )
            )
            left, right = st.columns([3, 2])
            with left:
                d = imp[imp["change"].abs() > 0.5].sort_values("change")
                fig = go.Figure(
                    go.Bar(
                        x=d["change"],
                        y=d["label"],
                        orientation="h",
                        marker_color=[ui.NEG if x < 0 else ui.POS for x in d["change"]],
                        text=[
                            f"{eur(x)} ({pct(s, 0, True)})"
                            for x, s in zip(d["change"], d["shock"], strict=True)
                        ],
                        textposition="auto",
                    )
                )
                fig.update_layout(title="Canvi per fons (€)", hovermode="closest")
                fig.update_yaxes(autorange="reversed")
                st.plotly_chart(
                    fig_style(fig, max(260, 28 * len(d) + 80)), width="stretch", theme=None
                )
            with right:
                aft = eim.after_shock(imp, cfg)
                st.dataframe(
                    pd.DataFrame(
                        {
                            "Bloc": aft["label"],
                            "Ara": [pct(x) for x in aft["before"]],
                            "Després": [pct(x) for x in aft["after"]],
                            "Banda": [
                                f"{pct(lo, 0)}–{pct(hi, 0)}" if np.isfinite(lo) else "—"
                                for lo, hi in zip(aft["lo"], aft["hi"], strict=True)
                            ],
                        }
                    ),
                    hide_index=True,
                    width="stretch",
                )
                moves = aft[aft["outside"]]
                if len(moves):
                    st.warning(
                        "**Què diria la regla:** "
                        + "; ".join(
                            f"{r['label']} surt de la banda ({pct(r['after'])}); tornar al {pct(cfg.blocks[str(b)].target, 0)} "
                            f"vol dir {'comprar' if r['rebalance_eur'] > 0 else 'vendre'} {eur(abs(r['rebalance_eur']))}"
                            for b, r in moves.iterrows()
                        )
                        + ". La regla actua quan passa, no abans."
                    )
                else:
                    st.success(
                        "**Què diria la regla:** res. Cap bloc no surt de la seva banda; no cal fer cap moviment."
                    )
            if who != "__consens__":
                others = views[views["expert"] != who]
                contra = []
                for _, v in mine.iterrows():
                    opp = others[
                        (others["bucket"] == v["bucket"]) & (others["direction"] != v["direction"])
                    ]
                    contra += [
                        f"{names.get(str(o['expert']), o['expert'])}: {ec.INSTRUMENTS[str(o['instrument'])].label} "
                        f"{ARROW.get(str(o['direction']), '')} {fmt_move(o['move'], str(o['unit']))} — {o['text']}"
                        for _, o in opp.iterrows()
                    ]
                rec = ec.scorecard(ev).loc[who] if who in set(ev["expert"]) else None
                lines = []
                if rec is not None:
                    lines.append(
                        f"Historial: {int(rec['resolved'])} afirmacions resoltes"
                        + (
                            f", encerta el {pct(rec['hit_rate'], 0)} contra una taxa base del {pct(rec['base_rate'], 0)}"
                            if rec["resolved"]
                            else ""
                        )
                        + ("." if rec["enough"] else " (encara massa poques per fiar-s'hi).")
                    )
                inc = next((e.incentives for e in ef.experts if e.id == who), "")
                if inc:
                    lines.append(f"Possibles interessos: {inc}.")
                lines += [f"Hi discrepa {x}" for x in contra] or [
                    "Cap altre expert no hi discrepa ara mateix."
                ]
                st.markdown("**Contrapunt**\n\n" + "\n".join(f"- {x}" for x in lines))
            st.caption(eim.ASSUMPTIONS)

    # --- all claims
    st.subheader("Totes les afirmacions")
    if len(ev):
        f1, f2 = st.columns(2)
        who_f = f1.multiselect(
            "Expert",
            sorted(ev["expert"].unique()),
            format_func=lambda e: names.get(e, e),
            placeholder="Tots",
        )
        st_f = f2.multiselect(
            "Estat", list(STATUS), format_func=lambda s: STATUS[s], placeholder="Tots"
        )
        show = ev
        if who_f:
            show = show[show["expert"].isin(who_f)]
        if st_f:
            show = show[show["status"].isin(st_f)]
        by_id = {c.id: c for c in cf.claims}
        st.dataframe(
            pd.DataFrame(
                {
                    "Dita": [f"{d:%d/%m/%Y}" for d in show["said"]],
                    "Expert": [names.get(str(e), str(e)) for e in show["expert"]],
                    "Afirmació": show["text"],
                    "Tipus": [KINDS[str(k)] for k in show["kind"]],
                    "Fins al": [
                        f"{d:%d/%m/%Y}" if d is not None and pd.notna(d) else "—"
                        for d in show["horizon"]
                    ],
                    "Prob.": [
                        pct(p, 0) if p is not None and pd.notna(p) else "—"
                        for p in show["probability"]
                    ],
                    "Estat": [STATUS[str(s)] for s in show["status"]],
                    "Taxa base": [pct(b, 0) for b in show["base_rate"]],
                    "Condició": [by_id[i].condition for i in show["id"]],
                    "Vídeo": [
                        f"https://www.youtube.com/watch?v={by_id[i].video}"
                        + (f"&t={_secs(by_id[i].minute)}s" if by_id[i].minute else "")
                        if by_id[i].video
                        else ""
                        for i in show["id"]
                    ],
                }
            ).iloc[::-1],
            hide_index=True,
            width="stretch",
            column_config={"Vídeo": st.column_config.LinkColumn("Vídeo", display_text="obrir")},
        )

    a, b = st.columns(2)
    open_ev = [c for c in cf.claims if c.kind == "event" and c.outcome is None]
    with a.form("resolve_claim"):
        st.markdown("**Resoldre un esdeveniment** (les afirmacions sobre preus es resolen soles)")
        if open_ev:
            cid = st.selectbox(
                "Afirmació", [c.id for c in open_ev], format_func=lambda i: by_id_text(open_ev, i)
            )
            out = st.radio("Resultat", ["S'ha complert", "No"], horizontal=True)
            note = st.text_input("Font")
            if st.form_submit_button("Desar"):
                for cl_ in cf.claims:
                    if cl_.id == cid:
                        cl_.outcome = out.startswith("S'ha")
                        cl_.note = note or cl_.note
                ec.save_claims(cf, CLAIMS_PATH)
                st.rerun()
        else:
            st.caption("No hi ha esdeveniments oberts.")
            st.form_submit_button("Desar", disabled=True)
    with b.form("add_claim", clear_on_submit=True):
        st.markdown("**Afegir una afirmació a mà**")
        e_id = st.selectbox("Expert", list(names), format_func=lambda e: names[e])
        text = st.text_input("Què diu (resumit)")
        kind = st.selectbox(
            "Tipus", [k for k in KINDS if k != "vague"], format_func=lambda k: KINDS[k]
        )
        cc = st.columns(2)
        inst = cc[0].selectbox(
            "Actiu", list(ec.INSTRUMENTS), format_func=lambda i: ec.INSTRUMENTS[i].label
        )
        direction = cc[1].radio(
            "Direcció",
            ["up", "down"],
            format_func=lambda d: "puja / per sobre" if d == "up" else "baixa / per sota",
            horizontal=True,
        )
        cc = st.columns(3)
        thr = cc[0].number_input("Nivell (si n'hi ha)", value=0.0)
        mag = cc[1].number_input("Moviment esperat % (o pp)", value=0.0)
        hor = cc[2].date_input("Fins al", value=today_d + dt.timedelta(days=182))
        said = st.date_input("Dit el", value=today_d)
        if st.form_submit_button("Afegir") and text:
            try:
                cf.claims.append(
                    ec.Claim(
                        id=ec.next_claim_id(cf, e_id, said),
                        expert=e_id,
                        said=said,
                        kind=kind,
                        text=text,
                        instrument=None if kind == "event" else inst,
                        direction=None if kind == "event" else direction,
                        threshold=thr or None,
                        magnitude=mag or None,
                        horizon=hor,
                    )
                )
                ec.save_claims(cf, CLAIMS_PATH)
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))

    video_picker(ef, cf)
    experts_admin(ef)


@st.cache_data(ttl=3600, show_spinner="Llegint els canals…")
def channel_videos(
    channels: tuple[tuple[str, str], ...],
) -> tuple[list[tuple[str, str, str, dt.date, bool]], list[str]]:
    """(expert id, video id, title, date, approximate?) of the active channels, plus errors.

    `channels` only keys the cache: it changes when a channel is added or switched off.
    """
    errs: list[str] = []
    rows = [
        (e.id, v.id, v.title, v.published, v.approx)
        for e, v in pipeline.list_videos(EXPERTS_DIR, errs.append)
    ]
    return rows, errs


VIDEO_STATE = {
    "new": "nou",
    "pending": "per analitzar",
    "skipped": "descartat",
    "done": "analitzat",
}


def video_picker(ef: ec.ExpertsFile, cf: ec.ClaimsFile) -> None:
    """List the channels' latest videos and let the user choose which ones to evaluate."""
    st.subheader("Vídeos dels canals: tria quins s'avaluen")
    flash = st.session_state.pop("videos_flash", None)
    if flash:
        msgs, n, changed = flash
        if pipeline.BLOCKED_MSG in msgs:
            st.warning(pipeline.BLOCKED_MSG)
        for m in msgs:
            if m != pipeline.BLOCKED_MSG:
                st.caption(m)
        done = []
        if n:
            done.append(f"{n} transcripcions baixades")
        if changed:
            done.append(f"{changed} vídeos canviats d'estat")
        if done:
            st.success(
                " · ".join(done)
                + ". Per extreure'n les afirmacions, prem «Processa» a dalt de tot."
            )
    by_id = {e.id: e for e in ef.experts}
    active = tuple((e.id, e.channel_id or e.channel) for e in ef.experts if e.active)
    feed, errs = channel_videos(active) if active else ([], [])
    for m in errs:
        st.caption(f"No s'ha pogut llegir un canal: {m}")

    known = {v.id: v for v in cf.videos}
    rows: dict[str, dict[str, object]] = {}
    for eid, vid, title, pub, approx in feed:
        rows[vid] = {
            "expert": eid,
            "id": vid,
            "title": title,
            "date": pub,
            "state": "new",
            "approx": approx,
        }
    for v in cf.videos:
        state = "done" if v.processed else "skipped" if v.skipped else "pending"
        rows[v.id] = {
            "expert": v.expert,
            "id": v.id,
            "title": v.title,
            "date": v.published,
            "state": state,
        }
    if not rows:
        st.caption("Encara no hi ha vídeos. Afegeix un canal aquí sota.")
        return
    items = sorted(rows.values(), key=lambda r: str(r["date"]), reverse=True)
    table = pd.DataFrame(
        {
            "Avaluar": [r["state"] in ("pending", "done") for r in items],
            "Data": [pd.Timestamp(str(r["date"])) for r in items],
            "Títol": [r["title"] for r in items],
            "Estat": [
                VIDEO_STATE[str(r["state"])] + (" · data aprox." if r.get("approx") else "")
                for r in items
            ],
            "Afirmacions": [sum(c.video == r["id"] for c in cf.claims) for r in items],
            "Expert": [names_of(by_id, str(r["expert"])) for r in items],
            "Resum": [known[str(r["id"])].summary if r["id"] in known else "" for r in items],
            "Enllaç": [f"https://www.youtube.com/watch?v={r['id']}" for r in items],
        }
    )
    with st.form("video_picker"):
        edited = st.data_editor(
            table,
            hide_index=True,
            width="stretch",
            disabled=[c for c in table.columns if c != "Avaluar"],
            column_config={
                "Avaluar": st.column_config.CheckboxColumn("Avaluar", width="small"),
                "Data": st.column_config.DateColumn("Data", format="DD/MM/YYYY"),
                "Títol": st.column_config.TextColumn("Títol", width="large"),
                "Enllaç": st.column_config.LinkColumn("Enllaç", display_text="obrir"),
            },
            key="video_picker_table",
        )
        save = st.form_submit_button("Desar la selecció", type="primary")
    left, right = st.columns([3, 1])
    left.caption(
        "La llista mostra els 30 últims vídeos de cada canal (més els curts recents) i els que ja "
        "hi ha baixats. Als més antics, YouTube només diu «fa 3 mesos»: la data exacta es "
        "comprova en baixar-los. **Nou** marcat → se'n baixa la transcripció. **Per analitzar** desmarcat → "
        "queda descartat i Claude no el processarà. Els ja analitzats conserven les afirmacions."
    )
    if right.button("🔄 Actualitza la llista"):
        channel_videos.clear()
        st.rerun()
    if not save:
        return

    picks: list[tuple[ec.ExpertCfg, Video]] = []
    skip: dict[str, bool] = {}
    for r, want in zip(items, edited["Avaluar"], strict=True):
        vid, state = str(r["id"]), str(r["state"])
        if state == "new" and want and str(r["expert"]) in by_id:
            date_ = r["date"]
            assert isinstance(date_, dt.date)
            picks.append(
                (
                    by_id[str(r["expert"])],
                    Video(vid, str(r["title"]), date_, approx=bool(r.get("approx"))),
                )
            )
        elif state in ("pending", "skipped"):
            skip[vid] = not bool(want)
    msgs: list[str] = []
    n = 0
    if picks:
        with st.status(f"Baixant {len(picks)} transcripcions…", expanded=True) as box:

            def log(m: str) -> None:
                msgs.append(m)
                box.write(m)

            n = pipeline.download(EXPERTS_DIR, picks, log)
            box.update(label=f"{n} transcripcions baixades", state="complete")
    changed = pipeline.set_skipped(EXPERTS_DIR, skip) if skip else 0
    st.session_state["videos_flash"] = (msgs, n, changed)
    st.rerun()


@st.fragment(run_every=5)
def process_progress() -> None:
    """Follow the background extraction; reload the whole page when it ends."""
    if not extract.is_running(EXPERTS_DIR):
        st.rerun()
    st.info("🤖 Claude està llegint els vídeos i n'extreu les afirmacions…")
    st.code(extract.log_tail(EXPERTS_DIR, 15) or "Començant…", language=None)
    st.caption("Cada vídeo triga uns minuts. Pots canviar de pantalla: la feina continua.")


def process_panel(n_pending: int) -> None:
    """Button that extracts the claims of the pending videos with headless Claude Code."""
    if extract.is_running(EXPERTS_DIR):
        process_progress()
        return
    tail = extract.log_tail(EXPERTS_DIR)
    if tail:
        failed = "✗" in tail
        with st.expander("Última extracció" + (" (amb errors)" if failed else ""), expanded=failed):
            st.code(tail, language=None)
    if not n_pending:
        return
    if st.button(
        f"🤖 Processa {n_pending} vídeo{'s' if n_pending > 1 else ''} pendent"
        + ("s" if n_pending > 1 else ""),
        type="primary",
    ):
        with st.spinner("Comprovant la sessió de Claude Code…"):
            ok = extract.signed_in()
        if ok is False:
            st.warning(extract.LOGIN_MSG)
            st.code("claude auth login", language="powershell")
            return
        extract.start_background(EXPERTS_DIR)
        st.rerun()
    st.caption(
        "Claude Code llegeix cada transcripció i n'extreu les afirmacions seguint "
        "`docs/EXPERTS.md`. Fa servir la teva sessió de Claude (sense clau d'API) i no té cap eina: "
        "només llegeix i respon. Cada afirmació es valida abans de desar-la."
    )


def names_of(by_id: dict[str, ec.ExpertCfg], eid: str) -> str:
    e = by_id.get(eid)
    return e.name if e else eid


def experts_admin(ef: ec.ExpertsFile) -> None:
    """Add channels and switch them on or off."""
    st.subheader("Canals")
    left, right = st.columns(2)
    with left.form("add_expert", clear_on_submit=True):
        st.markdown("**Afegir un canal de YouTube**")
        channel = st.text_input("Enllaç del canal", placeholder="https://www.youtube.com/@canal")
        name = st.text_input("Nom (opcional; si no, el del canal)")
        langs = st.multiselect(
            "Idiomes de la transcripció, per ordre", ["es", "ca", "en"], default=["es", "en"]
        )
        inc = st.text_input(
            "Possibles interessos", placeholder="p. ex. treballa per a un bròquer, ven cursos…"
        )
        if st.form_submit_button("Afegir") and channel:
            try:
                with st.spinner("Comprovant el canal…"):
                    e = pipeline.add_expert(EXPERTS_DIR, channel, name, langs or None, inc)
                st.success(f"Afegit: {e.name}. Els seus vídeos surten a la llista de dalt.")
                channel_videos.clear()
                st.rerun()
            except (ValueError, YouTubeError) as exc:
                st.error(f"No s'ha pogut afegir: {exc}")
    left.caption(
        "Es baixen les transcripcions automàtiques de YouTube (sense clau) a `private/experts/`. "
        "Les afirmacions les extreu el botó «Processa» de dalt de tot."
    )
    if ef.experts:
        with right.form("active_experts"):
            st.markdown("**Canals actius**")
            flags = {
                e.id: st.checkbox(
                    f"{e.name} · {e.channel}"
                    + (f" · interessos: {e.incentives}" if e.incentives else ""),
                    value=e.active,
                    key=f"active_{e.id}",
                )
                for e in ef.experts
            }
            if st.form_submit_button("Desar"):
                for e in ef.experts:
                    e.active = flags[e.id]
                ec.save_experts(ef, EXPERTS_PATH)
                st.rerun()


def _secs(minute: str) -> int:
    parts = [int(p) for p in minute.split(":") if p.strip().isdigit()]
    out = 0
    for p in parts:
        out = out * 60 + p
    return out


def by_id_text(claims: list[ec.Claim], cid: str) -> str:
    return next(c.text for c in claims if c.id == cid)


PAGES = {
    "Avui": page_today,
    "Evolució": page_evolution,
    "Risc": page_risk,
    "Laboratori": page_lab,
    "Fons": page_funds,
    "Senyals": page_signals,
    "Previsions i diari": page_journal,
    "Experts": page_experts,
}
PAGES[page]()
