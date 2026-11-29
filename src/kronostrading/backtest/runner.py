"""Orchestrate phase 1b: precompute forecasts, then evaluate and write the report."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from kronostrading.backtest.forecast_store import ForecastStore
from kronostrading.backtest.precompute import decision_grid, precompute_instrument
from kronostrading.backtest.stats import MeanTest, hac_lag, newey_west_test
from kronostrading.backtest.viability import (
    StrategyResult,
    Verdict,
    ViabilitySpec,
    baseline_frame,
    calibration_table,
    decide,
    direction_table,
    forecast_frame,
    ic_difference_test,
    ic_series,
    paired_test,
    rank_table,
    rotation_strategy,
    strategy_table,
    timing_strategy,
)
from kronostrading.config.settings import AppConfig, ViabilityConfig
from kronostrading.data.calendar import SessionCalendar
from kronostrading.data.service import MarketData
from kronostrading.logs import get_logger
from kronostrading.models.base import Forecast, Forecaster
from kronostrading.models.baselines import BootstrapForecaster, NaiveForecaster

log = get_logger("viability")


def viability_cfg(cfg: AppConfig) -> ViabilityConfig:
    if cfg.viability is None:
        raise ValueError("config has no 'viability' section")
    return cfg.viability


def instrument_set(cfg: AppConfig, which: str) -> list[str]:
    v = viability_cfg(cfg)
    if which == "timing":
        return list(v.timing)
    if which == "rotation":
        return list(v.rotation)
    if which == "all":
        return list(dict.fromkeys(v.timing + v.rotation))
    raise ValueError(f"unknown instrument set '{which}'")


def model_key(cfg: AppConfig, model: str) -> str:
    """Store key: model name plus every parameter that changes its forecasts."""
    v = viability_cfg(cfg)
    h = max(v.horizons)
    if model == "kronos":
        k = cfg.kronos
        rev = (k.model_revision or "latest")[:8]
        name = k.model_id.split("/")[-1]
        return f"kronos-{name}-{rev}-lb{k.lookback}-p{v.kronos_n_paths}-h{h}-s{k.seed}"
    if model == "bootstrap":
        return f"bootstrap250-p{v.kronos_n_paths}-h{h}-s{cfg.kronos.seed}"
    raise ValueError(f"model '{model}' is not precomputed")


def build_model(cfg: AppConfig, model: str, calendar: SessionCalendar) -> Forecaster:
    v = viability_cfg(cfg)
    if model == "kronos":
        from kronostrading.models.kronos_forecaster import KronosForecaster

        kc = cfg.kronos.model_copy(
            update={"n_paths": v.kronos_n_paths, "batch_size": v.kronos_n_paths}
        )
        return KronosForecaster(kc, calendar)
    if model == "bootstrap":
        return BootstrapForecaster(
            calendar, lookback=250, n_paths=v.kronos_n_paths, seed=cfg.kronos.seed
        )
    raise ValueError(f"unknown model '{model}'")


def load_bars(cfg: AppConfig, ids: list[str]) -> dict[str, pd.DataFrame]:
    md = MarketData(cfg)
    out: dict[str, pd.DataFrame] = {}
    for i in ids:
        b = md.cached(cfg.instrument(i))
        if b is None:
            raise FileNotFoundError(f"no cached bars for {i}; run `kt fetch` first")
        out[i] = b
    return out


def grid(
    cfg: AppConfig, start: pd.Timestamp | None = None, end: pd.Timestamp | None = None
) -> pd.DatetimeIndex:
    v = viability_cfg(cfg)
    cal = SessionCalendar("XETR")
    s = pd.Timestamp(start) if start is not None else pd.Timestamp(v.start)
    e = (
        pd.Timestamp(end)
        if end is not None
        else pd.Timestamp(v.end or pd.Timestamp.today().normalize())
    )
    # The grid always starts at v.start so that runs over sub-ranges land on the same dates.
    full = decision_grid(cal, pd.Timestamp(v.start), e, v.decision_every)
    return full[full >= s]


def run_precompute(
    cfg: AppConfig,
    model: str,
    which: str,
    start: pd.Timestamp | None = None,
    end: pd.Timestamp | None = None,
) -> int:
    v = viability_cfg(cfg)
    store = ForecastStore(v.forecast_dir)
    key = model_key(cfg, model)
    dates = grid(cfg, start, end)
    ids = instrument_set(cfg, which)
    bars = load_bars(cfg, ids)
    forecaster = build_model(cfg, model, SessionCalendar("XETR"))
    min_hist = cfg.kronos.lookback if model == "kronos" else 251
    total = 0
    for i in ids:
        total += precompute_instrument(
            forecaster, store, key, i, bars[i], dates, max(v.horizons), min_hist
        )
    log.info("precompute_done", model=key, set=which, new_forecasts=total, dates=len(dates))
    return total


def make_spec(cfg: AppConfig) -> ViabilitySpec:
    v = viability_cfg(cfg)
    capital = cfg.account.capital
    timing_notional = capital * cfg.risk.max_position_pct
    rotation_notional = capital / v.top_k
    t_cost = max(cfg.cost_bps(i, timing_notional) for i in v.timing)
    r_cost = max(cfg.cost_bps(i, rotation_notional) for i in v.rotation)
    return ViabilitySpec(
        horizons=tuple(v.horizons),
        primary_horizon=v.primary_horizon,
        every=v.decision_every,
        holdout_start=pd.Timestamp(cfg.backtest.holdout_start),
        top_k=v.top_k,
        momentum_lookbacks=tuple(v.momentum_lookbacks),
        sma_period=v.sma_period,
        meanrev_lookback=v.meanrev_lookback,
        timing_cost_bps=t_cost,
        rotation_cost_bps=r_cost,
    )


@dataclass
class ViabilityResult:
    spec: ViabilitySpec
    frame: pd.DataFrame  # probabilistic + baseline rows
    direction: pd.DataFrame
    calibration: pd.DataFrame
    ranks: pd.DataFrame
    strategies: pd.DataFrame
    strategy_returns: dict[str, StrategyResult]
    diagnostics: pd.DataFrame
    verdict: Verdict
    coverage: pd.DataFrame


def _naive_forecasts(
    bars: dict[str, pd.DataFrame], dates_by_inst: dict[str, list[pd.Timestamp]], h: int
) -> dict[str, list[Forecast]]:
    nf = NaiveForecaster(SessionCalendar("XETR"))
    return {i: [nf.predict(bars[i].loc[:t], h) for t in ts] for i, ts in dates_by_inst.items()}


def _sleeve(results: list[StrategyResult], name: str) -> StrategyResult:
    """Equal-weight portfolio of per-instrument timing strategies (aligned on dates)."""
    df = pd.concat({r.name: r.returns for r in results}, axis=1).dropna()
    exposure = float(sum(r.exposure for r in results) / len(results))
    return StrategyResult(name, df.mean(axis=1), exposure, sum(r.trades for r in results))


def evaluate(cfg: AppConfig) -> ViabilityResult:
    v = viability_cfg(cfg)
    spec = make_spec(cfg)
    store = ForecastStore(v.forecast_dir)
    ids = instrument_set(cfg, "all")
    bars = load_bars(cfg, ids)
    h_max = max(v.horizons)

    fcs: dict[str, dict[str, list[Forecast]]] = {}
    for model in ("kronos", "bootstrap"):
        key = model_key(cfg, model)
        fcs[model] = {i: store.load(key, i, model) for i in ids}
    # Evaluate only dates where both Kronos and bootstrap exist, so every model sees the same cases.
    common: dict[str, list[pd.Timestamp]] = {}
    for i in ids:
        k = {f.decision_time for f in fcs["kronos"][i]}
        b = {f.decision_time for f in fcs["bootstrap"][i]}
        common[i] = sorted(k & b)
        for model in ("kronos", "bootstrap"):
            keep = set(common[i])
            fcs[model][i] = [f for f in fcs[model][i] if f.decision_time in keep]
    fcs["naive"] = _naive_forecasts(bars, common, h_max)

    coverage = pd.DataFrame(
        [
            {
                "instrument": i,
                "dates": len(common[i]),
                "first": min(common[i]).date() if common[i] else None,
                "last": max(common[i]).date() if common[i] else None,
            }
            for i in ids
        ]
    )
    all_dates = pd.DatetimeIndex(sorted({t for ts in common.values() for t in ts}))
    prob = forecast_frame(fcs, bars, v.horizons)
    if not prob.empty:
        stored = prob[prob["model"].isin(["kronos", "bootstrap"])]
        rescaled = (stored["price_scale"] - 1.0).abs().gt(1e-4).groupby(stored["instrument"]).mean()
        coverage["rescaled_share"] = coverage["instrument"].map(rescaled).fillna(0.0)
        if (coverage["rescaled_share"] > 0).any():
            log.warning(
                "bars_rescaled_since_precompute",
                detail="dividend re-adjustment; returns unaffected",
            )
    base = baseline_frame(bars, all_dates, v.horizons, spec)
    if not base.empty:
        keys = {(i, t) for i, ts in common.items() for t in ts}
        base = base[[(i, t) in keys for i, t in zip(base["instrument"], base["t"], strict=True)]]
    frame = pd.concat([prob, base], ignore_index=True)
    frame["set"] = frame["instrument"].map(lambda i: "timing" if i in v.timing else "rotation")

    timing = frame[frame["set"] == "timing"]
    rotation = frame[frame["set"] == "rotation"]
    direction = pd.concat(
        [
            direction_table(timing, spec).assign(set="timing"),
            direction_table(rotation, spec).assign(set="rotation"),
        ],
        ignore_index=True,
    )
    calib = calibration_table(frame[frame["model"].isin(["kronos", "bootstrap", "naive"])], spec)
    score_models = [
        "kronos",
        "bootstrap",
        *[f"momentum{lb}" for lb in spec.momentum_lookbacks],
        f"sma{spec.sma_period}",
        f"meanrev{spec.meanrev_lookback}",
    ]
    ranks = rank_table(rotation, score_models, spec)

    # ---- strategies (primary horizon scores)
    hp = spec.primary_horizon
    prim = frame[frame["h"] == hp]
    timing_results: dict[str, list[StrategyResult]] = {}
    for model in [
        "kronos",
        "bootstrap",
        "always_up",
        f"momentum{spec.momentum_lookbacks[0]}",
        f"sma{spec.sma_period}",
        f"meanrev{spec.meanrev_lookback}",
    ]:
        per_inst = []
        for i in v.timing:
            s = prim[(prim["model"] == model) & (prim["instrument"] == i)].set_index("t")["score"]
            if len(s) > 1:
                per_inst.append(timing_strategy(f"{model}:{i}", s, bars[i], spec.timing_cost_bps))
        if per_inst:
            timing_results[model] = per_inst
    timing_sleeves = [_sleeve(rs, f"A:{m}") for m, rs in timing_results.items()]

    rotation_results: list[StrategyResult] = []
    rot_scores = {
        m: prim[(prim["model"] == m) & (prim["set"] == "rotation")].pivot_table(
            index="t", columns="instrument", values="score"
        )
        for m in score_models
    }
    for m, sc in rot_scores.items():
        if not sc.empty:
            rotation_results.append(
                rotation_strategy(f"B:{m}", sc, bars, spec.top_k, spec.rotation_cost_bps)
            )
    if rot_scores.get("kronos") is not None and not rot_scores["kronos"].empty:
        rotation_results.append(
            rotation_strategy(
                "B:equal_weight",
                rot_scores["kronos"],
                bars,
                spec.top_k,
                spec.rotation_cost_bps,
                equal_weight_all=True,
            )
        )
    strategies = pd.concat(
        [
            strategy_table(timing_sleeves, spec, "A_timing"),
            strategy_table(rotation_results, spec, "B_rotation"),
        ],
        ignore_index=True,
    )
    strat_returns = {r.name: r for r in [*timing_sleeves, *rotation_results]}

    # ---- pre-registered tests (docs/PHASE1B.md)
    def by_period(df: pd.DataFrame, period: str) -> pd.DataFrame:
        return (
            df[df["t"] < spec.holdout_start]
            if period == "pre"
            else df[df["t"] >= spec.holdout_start]
        )

    timing_hits = timing.assign(
        hit=((timing["score"] > 0) == (timing["realised"] > 0)).astype(float)
    )
    timing_hits = timing_hits[timing_hits["realised"].notna()]
    tests: dict[str, tuple[MeanTest, MeanTest]] = {
        "direction_timing": (
            paired_test(by_period(timing_hits, "pre"), "kronos", "always_up", hp, "hit", spec),
            paired_test(by_period(timing_hits, "holdout"), "kronos", "always_up", hp, "hit", spec),
        ),
        "crps_vs_bootstrap": (
            paired_test(
                by_period(frame, "pre"),
                "kronos",
                "bootstrap",
                hp,
                "crps",
                spec,
                higher_is_better=False,
            ),
            paired_test(
                by_period(frame, "holdout"),
                "kronos",
                "bootstrap",
                hp,
                "crps",
                spec,
                higher_is_better=False,
            ),
        ),
    }
    ics = ic_series(rotation, "kronos", hp)
    lag = hac_lag(hp, spec.every)
    tests["rank_ic_rotation"] = (
        newey_west_test(ics[ics.index < spec.holdout_start].to_numpy(), lag),
        newey_west_test(ics[ics.index >= spec.holdout_start].to_numpy(), lag),
    )

    def sharpe(name: str) -> float:
        row = strategies[(strategies["strategy"] == name) & (strategies["period"] == "pre")]
        return float(row["sharpe"].iloc[0]) if len(row) else float("nan")

    a_base = [s.name for s in timing_sleeves if s.name not in ("A:kronos", "A:bootstrap")]
    b_base = [r.name for r in rotation_results if r.name not in ("B:kronos", "B:bootstrap")]
    economic_ok = {
        "direction_timing": bool(a_base) and sharpe("A:kronos") >= max(sharpe(n) for n in a_base),
        "rank_ic_rotation": bool(b_base) and sharpe("B:kronos") >= max(sharpe(n) for n in b_base),
        "crps_vs_bootstrap": False,  # calibration alone is not a strategy
    }
    verdict = decide(tests, economic_ok, spec)

    diag_rows = []
    for base_model in (f"momentum{spec.momentum_lookbacks[0]}", f"meanrev{spec.meanrev_lookback}"):
        for period in ("pre", "holdout"):
            t = ic_difference_test(rotation, "kronos", base_model, hp, period, spec)
            diag_rows.append(
                {
                    "comparison": f"IC(kronos) - IC({base_model})",
                    "period": period,
                    "mean": t.mean,
                    "t_stat": t.t,
                    "n": t.n,
                }
            )
    for base_model in (
        f"momentum{spec.momentum_lookbacks[0]}",
        f"sma{spec.sma_period}",
        f"meanrev{spec.meanrev_lookback}",
    ):
        for period in ("pre", "holdout"):
            t = paired_test(by_period(timing_hits, period), "kronos", base_model, hp, "hit", spec)
            diag_rows.append(
                {
                    "comparison": f"hit(kronos) - hit({base_model}) [timing]",
                    "period": period,
                    "mean": t.mean,
                    "t_stat": t.t,
                    "n": t.n,
                }
            )
    # Is Kronos' score mostly the mean-reversion z-score? (rank correlation per date, rotation set)
    mr = f"meanrev{spec.meanrev_lookback}"
    wide = (
        prim[prim["model"].isin(["kronos", mr])]
        .pivot_table(index=["t", "instrument"], columns="model", values="score")
        .dropna()
    )
    if not wide.empty:
        corr = wide.groupby(level="t").apply(
            lambda g: g["kronos"].rank().corr(g[mr].rank()) if len(g) > 4 else float("nan")
        )
        diag_rows.append(
            {
                "comparison": f"rank corr(score kronos, {mr}) per date",
                "period": "all",
                "mean": float(corr.mean()),
                "t_stat": float("nan"),
                "n": int(corr.notna().sum()),
            }
        )
    diagnostics = pd.DataFrame(diag_rows)

    return ViabilityResult(
        spec,
        frame,
        direction,
        calib,
        ranks,
        strategies,
        strat_returns,
        diagnostics,
        verdict,
        coverage,
    )


def write_outputs(res: ViabilityResult, out_dir: Path) -> Path:
    from kronostrading.reports.viability_report import write_report

    return write_report(res, out_dir)
