# ruff: noqa: E501  (long CSS lines)
"""Visual layer of the dashboard: colours, Plotly template, CSS and small HTML components.

One dark theme, designed rather than flipped. The categorical colours are the dark steps of a
validated palette (CVD-safe in this order on the card surface below); status colours are
reserved for good / warning / bad and always ship with an icon or a word, never colour alone.
"""

from __future__ import annotations

import html
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

import plotly.graph_objects as go
import plotly.io as pio
import streamlit as st

# --- surfaces and inks
PAGE = "#0d1220"
SURFACE = "#161d2d"
SURFACE_2 = "#1d2638"
INK = "#e8ecf3"
INK_2 = "#9aa4b8"
INK_3 = "#6b7489"
GRID = "#263047"
AXIS = "#3a4560"
BORDER = "rgba(255,255,255,0.08)"

# --- categorical (fixed order, never cycled) and blocks
SERIES = [
    "#338ced",  # blue
    "#e76624",  # orange
    "#00a888",  # aqua
    "#d28e05",  # yellow
    "#e24d8b",  # magenta
    "#0aac23",  # green
    "#9887ef",  # violet
    "#eb6263",  # red
]
BLUE, ORANGE, AQUA, YELLOW, MAGENTA, GREEN, VIOLET, RED = SERIES
BLOCK = {"RV": BLUE, "OR": YELLOW, "RF": AQUA}

# --- diverging (gains / losses) and status
POS = BLUE
NEG = RED
GOOD = "#0aac23"
WARN = "#fbb315"
SERIOUS = "#f18a59"
BAD = "#dc3c3d"
GOOD_TEXT = "#53c556"

Tone = Literal["good", "warn", "bad", "neutral", "info"]
TONE_COLOR: dict[str, str] = {
    "good": GOOD_TEXT,
    "warn": WARN,
    "bad": "#ff7b7c",
    "neutral": INK_2,
    "info": "#7db6f5",
}
TONE_ICON = {"good": "✓", "warn": "!", "bad": "✕", "neutral": "·", "info": "i"}


def rgba(hex_color: str, alpha: float) -> str:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha})"


# ----------------------------------------------------------------------------- Plotly
def register_template() -> None:
    axis = {
        "gridcolor": GRID,
        "gridwidth": 1,
        "zerolinecolor": AXIS,
        "zerolinewidth": 1,
        "linecolor": AXIS,
        "tickcolor": AXIS,
        "tickfont": {"color": INK_2, "size": 11},
        "title": {"font": {"color": INK_2, "size": 12}},
        "showline": False,
        "ticks": "",
        "automargin": True,
    }
    pio.templates["kronos"] = go.layout.Template(
        layout={
            "font": {
                "family": "Inter, system-ui, -apple-system, Segoe UI, sans-serif",
                "color": INK,
                "size": 12,
            },
            "paper_bgcolor": "rgba(0,0,0,0)",
            "plot_bgcolor": "rgba(0,0,0,0)",
            "colorway": SERIES,
            "title": {"font": {"size": 14, "color": INK}, "x": 0, "xanchor": "left"},
            "xaxis": {**axis, "showgrid": False},
            "yaxis": axis,
            "legend": {"font": {"color": INK_2, "size": 11}, "bgcolor": "rgba(0,0,0,0)"},
            "hoverlabel": {
                "bgcolor": SURFACE_2,
                "bordercolor": AXIS,
                "font": {"color": INK, "size": 12},
            },
            "bargap": 0.28,
            "uniformtext": {"minsize": 10, "mode": "hide"},
            "annotationdefaults": {"font": {"color": INK_2, "size": 11}},
            "shapedefaults": {"line": {"color": AXIS}},
        },
        data={
            "scatter": [go.Scatter(line={"width": 2})],
            "bar": [go.Bar(marker={"line": {"width": 0}, "cornerradius": 4})],
        },
    )
    pio.templates.default = "kronos"


# ----------------------------------------------------------------------------- CSS
CSS = f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');

html, body, .stApp, .stMarkdown p, .stMarkdown li, [data-testid="stMetricValue"],
[data-testid="stMetricLabel"] p, h1, h2, h3, .kt-hero, .kt-kpi, .kt-rule, .kt-callout {{
  font-family: Inter, system-ui, -apple-system, "Segoe UI", sans-serif;
}}
.stApp {{
  background:
    radial-gradient(1200px 600px at 85% -10%, rgba(51,140,237,0.10), transparent 60%),
    radial-gradient(900px 500px at -10% 110%, rgba(0,168,136,0.07), transparent 60%),
    {PAGE};
}}
[data-testid="stHeader"] {{ background: transparent; }}
.block-container {{ padding-top: 2.2rem; max-width: 1480px; }}

/* headings */
h1, h2, h3 {{ letter-spacing: -0.01em; }}
[data-testid="stMarkdownContainer"] h3, .stHeading h3 {{
  font-size: 1.12rem; font-weight: 650; margin-top: 0.6rem;
  display: flex; align-items: center; gap: 0.55rem;
}}
.stHeading h3::before {{
  content: ""; width: 4px; height: 1.05em; border-radius: 3px;
  background: linear-gradient(180deg, {BLUE}, {AQUA});
}}

/* sidebar */
[data-testid="stSidebar"] {{
  background: linear-gradient(180deg, #0f1626 0%, #0b101c 100%);
  border-right: 1px solid {BORDER};
}}
.st-key-nav [role="radiogroup"] {{ gap: 2px; }}
.st-key-nav [role="radiogroup"] label {{
  padding: 0.5rem 0.7rem; border-radius: 10px; width: 100%;
  transition: background .15s ease; margin: 0;
}}
.st-key-nav [role="radiogroup"] label:hover {{ background: rgba(255,255,255,0.05); }}
.st-key-nav [data-testid="stRadioOption"] > div > div:not([data-testid="stMarkdownContainer"]) {{
  display: none !important;
}}
.st-key-nav [role="radiogroup"] label[data-selected="true"] {{
  background: linear-gradient(90deg, rgba(51,140,237,0.22), rgba(51,140,237,0.06));
  box-shadow: inset 3px 0 0 {BLUE};
}}
.st-key-nav [role="radiogroup"] label p {{ font-size: 0.95rem; font-weight: 500; }}
.st-key-nav [role="radiogroup"] label[data-selected="true"] p {{ color: #fff; font-weight: 650; }}

/* metric cards */
[data-testid="stMetric"] {{
  background: linear-gradient(180deg, rgba(255,255,255,0.045), rgba(255,255,255,0.015));
  border: 1px solid {BORDER}; border-radius: 14px; padding: 14px 16px 12px;
}}
[data-testid="stMetricLabel"] p {{
  font-size: 0.74rem !important; text-transform: uppercase; letter-spacing: 0.06em;
  color: {INK_2} !important; font-weight: 600;
}}
[data-testid="stMetricValue"] {{ font-weight: 700; letter-spacing: -0.02em; }}

/* bordered containers, expanders, tables, alerts, buttons */
[data-testid="stVerticalBlockBorderWrapper"]:has(> div > [data-testid="stVerticalBlock"]) {{
  border-radius: 14px;
}}
[data-testid="stExpander"] details {{
  border-radius: 12px; border: 1px solid {BORDER}; background: rgba(255,255,255,0.02);
}}
[data-testid="stDataFrame"] {{ border-radius: 12px; overflow: hidden; border: 1px solid {BORDER}; }}
[data-testid="stAlert"] {{ border-radius: 12px; }}
.stButton button, .stFormSubmitButton button {{ border-radius: 10px; font-weight: 600; }}
[data-testid="stPlotlyChart"] {{
  background: linear-gradient(180deg, rgba(255,255,255,0.03), rgba(255,255,255,0.01));
  border: 1px solid {BORDER}; border-radius: 14px; padding: 8px 8px 2px;
}}

/* custom components */
.kt-hero {{ margin: 0 0 1.1rem; }}
.kt-hero .eyebrow {{
  font-size: .72rem; text-transform: uppercase; letter-spacing: .14em; color: {INK_3};
  font-weight: 700; margin-bottom: .25rem;
}}
.kt-hero h1 {{ font-size: 2.05rem; font-weight: 800; margin: 0; padding: 0; line-height: 1.15; }}
.kt-hero p {{ color: {INK_2}; margin: .35rem 0 0; font-size: .98rem; max-width: 70rem; }}
.kt-hero .rule {{
  height: 2px; margin-top: .9rem; border-radius: 2px;
  background: linear-gradient(90deg, {BLUE}, {AQUA} 35%, transparent 75%);
}}
.kt-kpis {{ display: grid; gap: 12px; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); margin: .3rem 0 .6rem; }}
.kt-kpi {{
  position: relative; overflow: hidden;
  background: linear-gradient(160deg, {SURFACE_2} 0%, {SURFACE} 100%);
  border: 1px solid {BORDER}; border-radius: 16px; padding: 16px 18px 14px;
}}
.kt-kpi::after {{
  content: ""; position: absolute; inset: 0 0 auto 0; height: 3px; background: var(--accent, {BLUE});
  opacity: .9;
}}
.kt-kpi .label {{ font-size: .72rem; text-transform: uppercase; letter-spacing: .08em; color: {INK_2}; font-weight: 650; }}
.kt-kpi .value {{ font-size: 1.85rem; font-weight: 750; letter-spacing: -.02em; margin-top: .3rem; color: {INK}; }}
.kt-kpi .sub {{ font-size: .82rem; color: {INK_2}; margin-top: .3rem; display: flex; gap: .4rem; align-items: center; flex-wrap: wrap; }}
.kt-pill {{
  display: inline-flex; align-items: center; gap: .3rem; padding: .12rem .5rem; border-radius: 999px;
  font-size: .76rem; font-weight: 650; border: 1px solid currentColor; line-height: 1.4;
  background: color-mix(in srgb, currentColor 12%, transparent);
}}
.kt-rules {{ display: grid; gap: 8px; }}
.kt-rule {{
  display: grid; grid-template-columns: 28px 1fr auto; align-items: center; gap: 10px;
  padding: 9px 12px; border-radius: 12px; border: 1px solid {BORDER};
  background: rgba(255,255,255,0.025);
}}
.kt-rule .ic {{
  width: 24px; height: 24px; border-radius: 8px; display: grid; place-items: center;
  font-weight: 800; font-size: .8rem; color: #0b0f19;
}}
.kt-rule .txt {{ font-size: .9rem; color: {INK}; }}
.kt-rule .txt small {{ display: block; color: {INK_3}; font-size: .75rem; margin-top: 1px; }}
.kt-rule .val {{ font-weight: 700; font-variant-numeric: tabular-nums; font-size: .95rem; }}
.kt-callouts {{ display: grid; gap: 10px; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); margin: .2rem 0 .4rem; }}
.kt-callout {{
  border-radius: 12px; padding: 12px 14px; border: 1px solid {BORDER};
  background: linear-gradient(160deg, rgba(51,140,237,0.10), rgba(51,140,237,0.03));
  font-size: .9rem; color: {INK};
}}
.kt-callout b {{ color: #fff; }}
.kt-brand {{ display: flex; align-items: center; gap: .6rem; margin: .2rem 0 .9rem; }}
.kt-brand .logo {{
  width: 34px; height: 34px; border-radius: 10px; display: grid; place-items: center;
  background: linear-gradient(135deg, {BLUE}, {AQUA}); color: white; font-weight: 800; font-size: 1rem;
  box-shadow: 0 6px 18px rgba(51,140,237,0.35);
}}
.kt-brand .name {{ font-weight: 800; font-size: 1.1rem; line-height: 1.1; }}
.kt-brand .tag {{ color: {INK_3}; font-size: .72rem; letter-spacing: .06em; text-transform: uppercase; }}
.kt-fresh {{ font-size: .78rem; color: {INK_2}; line-height: 1.7; }}
.kt-fresh b {{ color: {INK}; font-weight: 600; }}
</style>
"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


# ----------------------------------------------------------------------------- components
def esc(s: object) -> str:
    return html.escape(str(s))


def pill(text: str, tone: str = "neutral") -> str:
    color = TONE_COLOR.get(tone, INK_2)
    return f'<span class="kt-pill" style="color:{color}">{esc(text)}</span>'


def page_header(title: str, subtitle: str = "", eyebrow: str = "") -> None:
    st.markdown(
        '<div class="kt-hero">'
        + (f'<div class="eyebrow">{esc(eyebrow)}</div>' if eyebrow else "")
        + f"<h1>{esc(title)}</h1>"
        + (f"<p>{esc(subtitle)}</p>" if subtitle else "")
        + '<div class="rule"></div></div>',
        unsafe_allow_html=True,
    )


@dataclass
class Kpi:
    label: str
    value: str
    sub: str = ""  # already-safe HTML (use pill() / esc())
    accent: str = BLUE


def kpis(items: Iterable[Kpi]) -> None:
    cards = "".join(
        f'<div class="kt-kpi" style="--accent:{k.accent}">'
        f'<div class="label">{esc(k.label)}</div>'
        f'<div class="value">{esc(k.value)}</div>'
        + (f'<div class="sub">{k.sub}</div>' if k.sub else "")
        + "</div>"
        for k in items
    )
    st.markdown(f'<div class="kt-kpis">{cards}</div>', unsafe_allow_html=True)


def rule_rows(rows: Iterable[tuple[bool, str, str, str]]) -> None:
    """(ok, label, detail, value) as status rows: icon + word + colour, never colour alone."""
    out = []
    for ok, label, detail, value in rows:
        color = GOOD if ok else WARN
        out.append(
            '<div class="kt-rule">'
            f'<div class="ic" style="background:{color}" title="{"compleix" if ok else "alerta"}">'
            f"{'✓' if ok else '!'}</div>"
            f'<div class="txt">{esc(label)}'
            + (f"<small>{esc(detail)}</small>" if detail else "")
            + "</div>"
            f'<div class="val" style="color:{GOOD_TEXT if ok else WARN}">{esc(value)}</div>'
            "</div>"
        )
    st.markdown(f'<div class="kt-rules">{"".join(out)}</div>', unsafe_allow_html=True)


def callouts(items: Iterable[str]) -> None:
    """Short highlighted facts; items are already-safe HTML (bold with <b>)."""
    st.markdown(
        '<div class="kt-callouts">'
        + "".join(f'<div class="kt-callout">{t}</div>' for t in items)
        + "</div>",
        unsafe_allow_html=True,
    )


def brand(name: str, tag: str) -> None:
    st.markdown(
        f'<div class="kt-brand"><div class="logo">K</div><div><div class="name">{esc(name)}</div>'
        f'<div class="tag">{esc(tag)}</div></div></div>',
        unsafe_allow_html=True,
    )
