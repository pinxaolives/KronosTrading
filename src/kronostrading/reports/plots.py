"""Forecast-over-candles chart (matplotlib only, headless-safe)."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.patches import Rectangle

from kronostrading.models.base import Forecast

_UP, _DOWN, _MUTED = "#26a69a", "#ef5350", "#9e9e9e"


def _draw_candles(ax: Axes, bars: pd.DataFrame, x0: int, alpha: float = 1.0) -> None:
    for i, (_, row) in enumerate(bars.iterrows()):
        x = x0 + i
        color = _UP if row["close"] >= row["open"] else _DOWN
        ax.vlines(x, row["low"], row["high"], color=color, linewidth=0.8, alpha=alpha)
        lo, hi = sorted((row["open"], row["close"]))
        ax.add_patch(
            Rectangle((x - 0.3, lo), 0.6, max(hi - lo, 1e-9), color=color, alpha=alpha, lw=0)
        )


def plot_forecast(
    history: pd.DataFrame,
    forecast: Forecast,
    out_path: Path,
    actual: pd.DataFrame | None = None,
    title: str = "",
    tail: int = 90,
    n_sample_paths: int = 8,
) -> Path:
    """History candles, optional realised future candles and the forecast distribution."""
    hist = history.iloc[-tail:]
    n_hist = len(hist)
    h = forecast.horizon
    fx = np.arange(n_hist, n_hist + h)

    fig, ax = plt.subplots(figsize=(12, 6))
    _draw_candles(ax, hist, 0)
    if actual is not None and len(actual):
        _draw_candles(ax, actual.iloc[:h], n_hist, alpha=0.45)

    q = forecast.close_quantiles((0.1, 0.25, 0.5, 0.75, 0.9))
    ax.fill_between(fx, q["q10"], q["q90"], color="#5c6bc0", alpha=0.15, label="10-90%")
    ax.fill_between(fx, q["q25"], q["q75"], color="#5c6bc0", alpha=0.30, label="25-75%")
    closes = forecast.close_paths()
    for k in range(min(n_sample_paths, forecast.n_paths)):
        ax.plot(fx, closes[k], color="#5c6bc0", linewidth=0.5, alpha=0.5)
    ax.plot(fx, q["q50"], color="#283593", linewidth=1.8, label="median close")
    ax.axvline(n_hist - 0.5, color=_MUTED, linestyle="--", linewidth=0.8)

    labels = list(hist.index) + list(forecast.index)
    step = max(1, len(labels) // 10)
    ticks = list(range(0, len(labels), step))
    ax.set_xticks(ticks)
    ax.set_xticklabels([pd.Timestamp(labels[i]).strftime("%Y-%m-%d") for i in ticks], rotation=30)
    ax.set_xlim(-1, n_hist + h)
    ax.grid(alpha=0.2)
    ax.legend(loc="upper left")
    subtitle = (
        f"{forecast.model} · paths={forecast.n_paths} · "
        f"P(up, h={h})={forecast.prob_up():.0%} · E[ret]={forecast.expected_return():+.2%}"
    )
    ax.set_title(f"{title}\n{subtitle}" if title else subtitle)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(out_path, dpi=120)
    plt.close(fig)
    return out_path
