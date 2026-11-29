"""Phase 1b viability evaluation: does Kronos beat simple baselines out of sample?

Everything here consumes precomputed point-in-time forecasts (see precompute.py) plus the
daily bars, and is threshold-free on purpose: signals are "expected return > 0" (mode A,
timing) and "top-k by expected return" (mode B, rotation). Nothing is fitted, so there is no
in-sample tuning to leak into the result. The decision rule lives in docs/PHASE1B.md.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

import numpy as np
import pandas as pd

from kronostrading.backtest.stats import (
    MeanTest,
    crps_ensemble,
    hac_lag,
    holm,
    newey_west_test,
    pit,
    rank_ic,
)
from kronostrading.models.base import Forecast

PROB_MODELS = ("kronos", "bootstrap", "naive")
PERIODS = ("pre", "holdout", "all")


@dataclass(frozen=True)
class ViabilitySpec:
    horizons: tuple[int, ...] = (5, 15)
    primary_horizon: int = 15
    every: int = 5  # sessions between decision dates
    holdout_start: pd.Timestamp = field(default_factory=lambda: pd.Timestamp("2025-09-01"))
    top_k: int = 3
    momentum_lookbacks: tuple[int, ...] = (63, 252)
    sma_period: int = 200
    meanrev_lookback: int = 400
    timing_cost_bps: float = 22.5  # per side: spread + slippage + fixed fee on the notional
    rotation_cost_bps: float = 24.0
    alpha: float = 0.05


def period_of(t: pd.Timestamp, spec: ViabilitySpec) -> str:
    return "holdout" if t >= spec.holdout_start else "pre"


def _with_periods(df: pd.DataFrame, spec: ViabilitySpec) -> list[tuple[str, pd.DataFrame]]:
    pre = df[df["t"] < spec.holdout_start]
    hold = df[df["t"] >= spec.holdout_start]
    return [("pre", pre), ("holdout", hold), ("all", df)]


# --------------------------------------------------------------------------- per-forecast frame


def bar_pos(bars: pd.DataFrame, t: pd.Timestamp) -> int:
    """Integer position of timestamp `t` in the bars index (KeyError if absent)."""
    i = int(bars.index.get_indexer(pd.DatetimeIndex([t]))[0])
    if i < 0:
        raise KeyError(t)
    return i


def realised_return(bars: pd.DataFrame, t: pd.Timestamp, h: int) -> float:
    """Close-to-close return from the decision bar to `h` sessions later (NaN if unknown)."""
    pos = bar_pos(bars, t)
    if pos + h >= len(bars):
        return float("nan")
    close = bars["close"].to_numpy()
    return float(close[pos + h] / close[pos] - 1.0)


def forecast_frame(
    forecasts: Mapping[str, Mapping[str, Sequence[Forecast]]],
    bars: Mapping[str, pd.DataFrame],
    horizons: Sequence[int],
) -> pd.DataFrame:
    """One row per (model, instrument, decision time, horizon) for probabilistic models.

    forecasts[model][instrument] -> forecasts. Returns columns: model, instrument, t, h,
    score (expected return), prob_up, crps, pit, in_band80, realised.
    """
    rows: list[dict[str, object]] = []
    for model, by_inst in forecasts.items():
        for inst, fcs in by_inst.items():
            b = bars[inst]
            for fc in fcs:
                t = fc.decision_time
                # Dividend adjustments rescale the whole adjusted history after the fact. Returns
                # (and Kronos, which z-scores its window) are scale-invariant, so a rescaled bar
                # is fine; price_scale records it so the report can show how often it happened.
                price_scale = float(b["close"].loc[t]) / fc.last_close
                for h in horizons:
                    if h > fc.horizon:
                        continue
                    rets = fc.returns_at(h - 1)
                    q10, q90 = np.quantile(rets, [0.1, 0.9])
                    y = realised_return(b, t, h)
                    rows.append(
                        {
                            "model": model,
                            "instrument": inst,
                            "t": t,
                            "h": h,
                            "score": float(rets.mean()),
                            "prob_up": float((rets > 0).mean()),
                            "crps": float(crps_ensemble(rets[None, :], np.array([y]))[0])
                            if math.isfinite(y)
                            else float("nan"),
                            "pit": float(pit(rets[None, :], np.array([y]))[0])
                            if math.isfinite(y)
                            else float("nan"),
                            "in_band80": float(q10 <= y <= q90)
                            if math.isfinite(y)
                            else float("nan"),
                            "realised": y,
                            "price_scale": price_scale,
                        }
                    )
    return pd.DataFrame(rows)


def baseline_frame(
    bars: Mapping[str, pd.DataFrame],
    dates: pd.DatetimeIndex,
    horizons: Sequence[int],
    spec: ViabilitySpec,
) -> pd.DataFrame:
    """Score-only baselines (no distribution): momentum, SMA trend, mean reversion, always-up.

    meanrev<N> is minus the z-score of the close within the last N closes. Kronos normalises
    its input window by its own mean/std of price levels, so this baseline checks whether
    Kronos adds anything beyond "revert towards the window mean".
    """
    rows: list[dict[str, object]] = []
    for inst, b in bars.items():
        close = b["close"]
        sma = close.rolling(spec.sma_period).mean()
        mr_mean = close.rolling(spec.meanrev_lookback).mean()
        mr_std = close.rolling(spec.meanrev_lookback).std(ddof=0)
        for t in dates:
            if t not in b.index:
                continue
            pos = bar_pos(b, t)
            scores: dict[str, float] = {"always_up": 1.0}
            for lb in spec.momentum_lookbacks:
                scores[f"momentum{lb}"] = (
                    float(close.iloc[pos] / close.iloc[pos - lb] - 1.0)
                    if pos >= lb
                    else float("nan")
                )
            s = sma.iloc[pos]
            scores[f"sma{spec.sma_period}"] = (
                float(close.iloc[pos] / s - 1.0) if np.isfinite(s) else float("nan")
            )
            m, sd = mr_mean.iloc[pos], mr_std.iloc[pos]
            scores[f"meanrev{spec.meanrev_lookback}"] = (
                float(-(close.iloc[pos] - m) / sd) if np.isfinite(sd) and sd > 0 else float("nan")
            )
            for h in horizons:
                y = realised_return(b, t, h)
                for model, sc in scores.items():
                    rows.append(
                        {
                            "model": model,
                            "instrument": inst,
                            "t": t,
                            "h": h,
                            "score": sc,
                            "realised": y,
                        }
                    )
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- forecast skill


def direction_table(frame: pd.DataFrame, spec: ViabilitySpec) -> pd.DataFrame:
    """Hit rate of sign(score) vs sign(realised), per model, horizon and period."""
    df = frame.dropna(subset=["score", "realised"])
    df = df.assign(hit=((df["score"] > 0) == (df["realised"] > 0)).astype(float))
    out = []
    for period, part in _with_periods(df, spec):
        g = part.groupby(["model", "h"])
        t = g.agg(
            hit_rate=("hit", "mean"),
            n=("hit", "size"),
            up_rate=("realised", lambda r: (r > 0).mean()),
        )
        out.append(t.reset_index().assign(period=period))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def paired_test(
    frame: pd.DataFrame,
    model: str,
    baseline: str,
    h: int,
    value: str,
    spec: ViabilitySpec,
    higher_is_better: bool = True,
) -> MeanTest:
    """HAC test that `model` beats `baseline` on `value`, averaged per decision date."""
    df = frame[(frame["h"] == h) & frame["model"].isin([model, baseline])].dropna(subset=[value])
    wide = df.pivot_table(index=["t", "instrument"], columns="model", values=value)
    if model not in wide or baseline not in wide:
        return newey_west_test(np.array([]), 1)
    wide = wide.dropna()
    diff = wide[model] - wide[baseline]
    if not higher_is_better:
        diff = -diff
    per_date = diff.groupby(level="t").mean().sort_index()
    return newey_west_test(per_date.to_numpy(), hac_lag(h, spec.every))


def calibration_table(frame: pd.DataFrame, spec: ViabilitySpec) -> pd.DataFrame:
    """Mean CRPS (returns), 10-90% band coverage (target 0.80) and Brier score of P(up)."""
    df = frame.dropna(subset=["realised"])
    df = df.assign(brier=(df["prob_up"] - (df["realised"] > 0).astype(float)) ** 2)
    out = []
    for period, part in _with_periods(df, spec):
        t = part.groupby(["model", "h"]).agg(
            crps=("crps", "mean"),
            coverage80=("in_band80", "mean"),
            brier=("brier", "mean"),
            n=("crps", "size"),
        )
        out.append(t.reset_index().assign(period=period))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def ic_series(frame: pd.DataFrame, model: str, h: int, min_assets: int = 5) -> pd.Series:
    df = frame[(frame["model"] == model) & (frame["h"] == h)]
    ics = {
        t: rank_ic(
            g.set_index("instrument")["score"], g.set_index("instrument")["realised"], min_assets
        )
        for t, g in df.groupby("t")
    }
    return pd.Series(ics, dtype=float).sort_index().dropna()


def rank_table(frame: pd.DataFrame, models: Sequence[str], spec: ViabilitySpec) -> pd.DataFrame:
    rows = []
    for model in models:
        for h in spec.horizons:
            s = ic_series(frame, model, h)
            for period, part in (
                ("pre", s[s.index < spec.holdout_start]),
                ("holdout", s[s.index >= spec.holdout_start]),
                ("all", s),
            ):
                test = newey_west_test(part.to_numpy(), hac_lag(h, spec.every))
                rows.append(
                    {
                        "model": model,
                        "h": h,
                        "period": period,
                        "mean_ic": test.mean,
                        "t_stat": test.t,
                        "p_one_sided": test.p_one_sided,
                        "ic_positive_share": float((part > 0).mean())
                        if len(part)
                        else float("nan"),
                        "n_dates": test.n,
                    }
                )
    return pd.DataFrame(rows)


def ic_difference_test(
    frame: pd.DataFrame, model: str, baseline: str, h: int, period: str, spec: ViabilitySpec
) -> MeanTest:
    a, b = ic_series(frame, model, h), ic_series(frame, baseline, h)
    d = (a - b).dropna()
    if period == "pre":
        d = d[d.index < spec.holdout_start]
    elif period == "holdout":
        d = d[d.index >= spec.holdout_start]
    return newey_west_test(d.to_numpy(), hac_lag(h, spec.every))


# --------------------------------------------------------------------------- strategies


@dataclass(frozen=True)
class StrategyResult:
    name: str
    returns: pd.Series  # net return per holding period, indexed by decision time
    exposure: float
    trades: int


def _open_to_open(b: pd.DataFrame, t0: pd.Timestamp, t1: pd.Timestamp) -> float:
    """Return from the open after t0 to the open after t1 (decide at close, act next open)."""
    i0 = bar_pos(b, t0) + 1
    i1 = bar_pos(b, t1) + 1
    if i1 >= len(b):
        return float("nan")
    opens = b["open"].to_numpy()
    return float(opens[i1] / opens[i0] - 1.0)


def timing_strategy(
    name: str, scores: pd.Series, b: pd.DataFrame, cost_bps: float
) -> StrategyResult:
    """Mode A: long from next open while score > 0, flat otherwise; pay cost on each switch."""
    s = scores.dropna().sort_index()
    s = s[s.index.isin(b.index)]
    rets: dict[pd.Timestamp, float] = {}
    prev, trades, longs = 0, 0, 0
    dates = list(s.index)
    for t0, t1 in pairwise(dates):
        pos = 1 if s.loc[t0] > 0 else 0
        r = _open_to_open(b, t0, t1)
        if not math.isfinite(r):
            break
        cost = abs(pos - prev) * cost_bps / 1e4
        trades += abs(pos - prev)
        longs += pos
        rets[t0] = (1.0 - cost) * (1.0 + pos * r) - 1.0  # cost paid on equity at entry/exit
        prev = pos
    out = pd.Series(rets, dtype=float)
    return StrategyResult(name, out, longs / len(out) if len(out) else float("nan"), trades)


def rotation_strategy(
    name: str,
    scores: pd.DataFrame,
    bars: Mapping[str, pd.DataFrame],
    top_k: int,
    cost_bps: float,
    equal_weight_all: bool = False,
) -> StrategyResult:
    """Mode B: hold the top-k instruments by score (equal weight) until the next decision.

    scores: index = decision time, columns = instrument. Turnover pays cost_bps per side on
    the traded weight. With equal_weight_all, hold every instrument with a score.
    """
    dates = list(scores.index.sort_values())
    rets: dict[pd.Timestamp, float] = {}
    w_prev: dict[str, float] = {}
    trades = 0
    for t0, t1 in pairwise(dates):
        row = scores.loc[t0].dropna()
        row = row[[i for i in row.index if t0 in bars[i].index and t1 in bars[i].index]]
        if row.empty:
            continue
        chosen = (
            list(row.index)
            if equal_weight_all
            else list(row.sort_values(ascending=False).index[:top_k])
        )
        w = {i: 1.0 / len(chosen) for i in chosen}
        period = [_open_to_open(bars[i], t0, t1) for i in chosen]
        if not all(math.isfinite(r) for r in period):
            break
        turnover = sum(abs(w.get(i, 0.0) - w_prev.get(i, 0.0)) for i in set(w) | set(w_prev))
        trades += sum(
            1 for i in set(w) | set(w_prev) if abs(w.get(i, 0.0) - w_prev.get(i, 0.0)) > 1e-9
        )
        rets[t0] = (1.0 - turnover * cost_bps / 1e4) * (1.0 + float(np.mean(period))) - 1.0
        w_prev = w
    return StrategyResult(name, pd.Series(rets, dtype=float), 1.0, trades)


def performance(res: StrategyResult, every: int) -> dict[str, float]:
    r = res.returns.dropna()
    if r.empty:
        return {
            "cagr": float("nan"),
            "vol": float("nan"),
            "sharpe": float("nan"),
            "max_dd": float("nan"),
        }
    per_year = 252.0 / every
    equity = (1.0 + r).cumprod()
    years = len(r) / per_year
    cagr = float(equity.iloc[-1] ** (1.0 / years) - 1.0) if years > 0 else float("nan")
    vol = float(r.std(ddof=1) * math.sqrt(per_year)) if len(r) > 1 else float("nan")
    sharpe = (
        float(r.mean() / r.std(ddof=1) * math.sqrt(per_year))
        if len(r) > 1 and r.std() > 0
        else float("nan")
    )
    dd = float((equity / equity.cummax() - 1.0).min())
    return {
        "total_return": float(equity.iloc[-1] - 1.0),
        "cagr": cagr,
        "vol": vol,
        "sharpe": sharpe,
        "max_dd": dd,
        "exposure": res.exposure,
        "trades": float(res.trades),
        "periods": float(len(r)),
    }


def strategy_table(
    results: Sequence[StrategyResult], spec: ViabilitySpec, group: str
) -> pd.DataFrame:
    rows = []
    for res in results:
        for period in PERIODS:
            r = res.returns
            if period == "pre":
                r = r[r.index < spec.holdout_start]
            elif period == "holdout":
                r = r[r.index >= spec.holdout_start]
            sub = StrategyResult(res.name, r, res.exposure, res.trades)
            rows.append(
                {
                    "group": group,
                    "strategy": res.name,
                    "period": period,
                    **performance(sub, spec.every),
                }
            )
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- decision


@dataclass
class Verdict:
    label: str  # VIABLE | FILTER_ONLY | NOT_VIABLE | INSUFFICIENT_DATA
    tests: pd.DataFrame
    notes: list[str]


def decide(
    tests: Mapping[str, tuple[MeanTest, MeanTest]],
    economic_ok: Mapping[str, bool],
    spec: ViabilitySpec,
    min_dates: int = 30,
) -> Verdict:
    """Apply the pre-registered rule of docs/PHASE1B.md.

    tests[name] = (pre-period test, holdout test), each H1: Kronos better than its baseline.
    A test passes when the pre-period p-value survives Holm correction at `alpha` AND the
    holdout point estimate has the same (favourable) sign. economic_ok[name] says whether the
    matching strategy's net Sharpe is at least the best baseline's in the pre period.
    """
    rows = []
    for name, (pre, hold) in tests.items():
        rows.append(
            {
                "test": name,
                "pre_mean": pre.mean,
                "pre_t": pre.t,
                "pre_p": pre.p_one_sided,
                "pre_n": pre.n,
                "holdout_mean": hold.mean,
                "holdout_t": hold.t,
                "holdout_n": hold.n,
            }
        )
    df = pd.DataFrame(rows)
    notes: list[str] = []
    if df.empty or (df["pre_n"] < min_dates).all():
        return Verdict("INSUFFICIENT_DATA", df, ["not enough decision dates to test"])
    adj = holm(dict(zip(df["test"], df["pre_p"], strict=True)))
    df["pre_p_holm"] = df["test"].map(adj)
    df["holdout_agrees"] = df["holdout_mean"] > 0
    df["statistical_pass"] = (df["pre_p_holm"] < spec.alpha) & df["holdout_agrees"]
    df["economic_pass"] = df["test"].map(lambda k: bool(economic_ok.get(k, False)))
    stat = set(df.loc[df["statistical_pass"], "test"])
    econ = set(df.loc[df["statistical_pass"] & df["economic_pass"], "test"])
    if econ & {"direction_timing", "rank_ic_rotation"}:
        label = "VIABLE"
    elif stat:
        label = "FILTER_ONLY"
        notes.append("statistically better on some criterion but not economically after costs")
    else:
        label = "NOT_VIABLE"
    if (df["holdout_n"] < min_dates).any():
        notes.append("holdout period is short: its estimates are noisy and only checked for sign")
    return Verdict(label, df, notes)
