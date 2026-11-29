"""Offline tests for phase 1b: stats, forecast store, precompute, strategies, decision rule."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from kronostrading.backtest.forecast_store import ForecastStore
from kronostrading.backtest.precompute import decision_grid, precompute_instrument
from kronostrading.backtest.stats import (
    MeanTest,
    crps_ensemble,
    holm,
    newey_west_test,
    pit,
    rank_ic,
)
from kronostrading.backtest.viability import (
    ViabilitySpec,
    decide,
    realised_return,
    rotation_strategy,
    timing_strategy,
)
from kronostrading.config import load_config
from kronostrading.data.cache import ParquetCache
from kronostrading.data.calendar import SessionCalendar
from kronostrading.models.baselines import BootstrapForecaster
from tests.conftest import make_bars

DEFAULT = Path(__file__).resolve().parents[1] / "config" / "default.yaml"


# ----------------------------------------------------------------- stats


def test_newey_west_lag0_matches_plain_t() -> None:
    rng = np.random.default_rng(1)
    x = rng.normal(0.1, 1.0, 500)
    t = newey_west_test(x, 0)
    plain = x.mean() / (x.std(ddof=0) / np.sqrt(len(x)))
    assert t.t == pytest.approx(plain)
    assert 0 < t.p_one_sided < 0.5


def test_newey_west_widens_se_for_autocorrelated_series() -> None:
    rng = np.random.default_rng(2)
    e = rng.normal(size=2000)
    x = np.convolve(e, np.ones(5), mode="valid") + 0.05  # MA(4): positive autocorrelation
    assert newey_west_test(x, 4).se > newey_west_test(x, 0).se


def test_crps_single_member_is_absolute_error_and_two_member_formula() -> None:
    assert crps_ensemble(np.array([[2.0]]), np.array([5.0]))[0] == pytest.approx(3.0)
    # members {0, 2}, y = 1: E|X-y| = 1, E|X-X'| = 1 -> CRPS = 0.5
    assert crps_ensemble(np.array([[0.0, 2.0]]), np.array([1.0]))[0] == pytest.approx(0.5)


def test_crps_rewards_sharper_correct_ensembles() -> None:
    rng = np.random.default_rng(3)
    y = np.zeros(200)
    sharp = rng.normal(0, 0.5, (200, 50))
    wide = rng.normal(0, 3.0, (200, 50))
    assert crps_ensemble(sharp, y).mean() < crps_ensemble(wide, y).mean()


def test_pit_and_rank_ic_and_holm() -> None:
    assert pit(np.array([[1.0, 2.0, 3.0, 4.0]]), np.array([2.5]))[0] == pytest.approx(0.5)
    a = pd.Series([1, 2, 3, 4, 5, 6], index=list("abcdef"), dtype=float)
    assert rank_ic(a, a * 10) == pytest.approx(1.0)
    assert rank_ic(a, -a) == pytest.approx(-1.0)
    assert np.isnan(rank_ic(a.iloc[:3], a.iloc[:3]))
    adj = holm({"x": 0.01, "y": 0.04, "z": 0.03})
    assert adj["x"] == pytest.approx(0.03)
    assert adj["z"] == pytest.approx(0.06)
    assert adj["y"] == pytest.approx(0.06)  # monotone: never below a smaller p's adjustment


# ----------------------------------------------------------------- store & precompute


def test_store_roundtrip_replace_and_resume(tmp_path: Path, xetr: SessionCalendar) -> None:
    bars = make_bars(400)
    f = BootstrapForecaster(xetr, lookback=100, n_paths=7, seed=1)
    store = ForecastStore(tmp_path)
    dates = decision_grid(xetr, bars.index[200], bars.index[-1], 20)
    n1 = precompute_instrument(
        f, store, "boot", "x", bars, dates, 5, min_history=101, flush_every=3
    )
    assert n1 == len(dates)
    again = precompute_instrument(f, store, "boot", "x", bars, dates, 5, min_history=101)
    assert again == 0  # resumable: nothing recomputed
    loaded = store.load("boot", "x")
    assert [fc.decision_time for fc in loaded] == list(dates)
    original = f.predict(bars.loc[: dates[0]], 5)
    np.testing.assert_allclose(loaded[0].paths, original.paths, rtol=1e-6)  # float32 storage
    # Re-appending an existing date replaces it instead of duplicating it.
    store.append("boot", "x", [original])
    assert len(store.load("boot", "x")) == len(dates)


def test_precompute_skips_short_history_and_missing_days(
    tmp_path: Path, xetr: SessionCalendar
) -> None:
    bars = make_bars(300)
    holed = bars.drop(bars.index[250])
    f = BootstrapForecaster(xetr, lookback=50, n_paths=3)
    dates = pd.DatetimeIndex([bars.index[10], bars.index[250], bars.index[260]])
    n = precompute_instrument(f, ForecastStore(tmp_path), "b", "x", holed, dates, 5, min_history=51)
    assert n == 1  # 10: too little history; 250: no bar that day; 260: ok


# ----------------------------------------------------------------- strategies & decision


def test_realised_return_and_timing_strategy_costs() -> None:
    bars = make_bars(60)
    t = bars.index[10]
    assert realised_return(bars, t, 5) == pytest.approx(
        bars["close"].iloc[15] / bars["close"].iloc[10] - 1
    )
    assert np.isnan(realised_return(bars, bars.index[-2], 5))
    dates = bars.index[10:50:5]
    always = pd.Series(1.0, index=dates)
    res = timing_strategy("long", always, bars, cost_bps=100.0)
    assert res.trades == 1 and res.exposure == 1.0
    gross = bars["open"].iloc[46] / bars["open"].iloc[11]
    net = float((1 + res.returns).prod())
    assert net == pytest.approx(gross * (1 - 0.01), rel=1e-9)
    flat = timing_strategy("flat", -always, bars, cost_bps=100.0)
    assert flat.trades == 0 and (flat.returns == 0).all()


def test_rotation_picks_top_k_by_score() -> None:
    bars = {k: make_bars(80, seed=i) for i, k in enumerate("abcd")}
    dates = bars["a"].index[10:70:10]
    scores = pd.DataFrame({"a": 4.0, "b": 3.0, "c": 2.0, "d": 1.0}, index=dates)
    res = rotation_strategy("top2", scores, bars, top_k=2, cost_bps=0.0)
    t0, t1 = dates[0], dates[1]
    exp = np.mean(
        [
            bars[k]["open"].iloc[bars[k].index.get_loc(t1) + 1]
            / bars[k]["open"].iloc[bars[k].index.get_loc(t0) + 1]
            - 1
            for k in "ab"
        ]
    )
    assert res.returns.iloc[0] == pytest.approx(exp)
    costly = rotation_strategy("top2", scores, bars, top_k=2, cost_bps=50.0)
    # Only the first period pays turnover (enter 2 positions = weight 1.0 traded).
    first = (1 - 0.005) * (1 + res.returns.iloc[0]) - 1
    assert costly.returns.iloc[0] == pytest.approx(first)
    assert (res.returns - costly.returns).iloc[1:].abs().max() == pytest.approx(0.0)


def _mt(mean: float, p: float, n: int = 100) -> MeanTest:
    return MeanTest(mean, 0.01, mean / 0.01, p, n)


def test_decision_rule_labels() -> None:
    spec = ViabilitySpec()
    strong = {
        "direction_timing": (_mt(0.05, 0.001), _mt(0.02, 0.2)),
        "crps_vs_bootstrap": (_mt(0.0, 0.5), _mt(0.0, 0.5)),
        "rank_ic_rotation": (_mt(0.0, 0.5), _mt(0.0, 0.5)),
    }
    assert decide(strong, {"direction_timing": True}, spec).label == "VIABLE"
    assert decide(strong, {"direction_timing": False}, spec).label == "FILTER_ONLY"
    contradicted = dict(strong, direction_timing=(_mt(0.05, 0.001), _mt(-0.01, 0.7)))
    assert decide(contradicted, {"direction_timing": True}, spec).label == "NOT_VIABLE"
    weak = {k: (_mt(0.01, 0.04), _mt(0.01, 0.3)) for k in strong}  # 0.04 fails after Holm (x3)
    assert decide(weak, dict.fromkeys(strong, True), spec).label == "NOT_VIABLE"
    tiny = {k: (_mt(0.1, 0.0001, n=5), _mt(0.1, 0.1, n=5)) for k in strong}
    assert decide(tiny, {}, spec).label == "INSUFFICIENT_DATA"


# ----------------------------------------------------------------- end to end (synthetic data)


def test_end_to_end_evaluate_and_report(tmp_path: Path) -> None:
    from kronostrading.backtest.runner import evaluate, model_key, run_precompute, write_outputs

    base = load_config(DEFAULT)
    assert base.viability is not None
    v = base.viability.model_copy(
        update={
            "start": pd.Timestamp("2023-06-01").date(),
            "end": pd.Timestamp("2024-11-29").date(),
            "decision_every": 10,
            "kronos_n_paths": 10,
            "forecast_dir": tmp_path / "fc",
        }
    )
    cfg = base.model_copy(
        update={
            "viability": v,
            "data": base.data.model_copy(update={"cache_dir": tmp_path / "cache"}),
            "backtest": base.backtest.model_copy(
                update={"holdout_start": pd.Timestamp("2024-06-03").date()}
            ),
        }
    )
    cache = ParquetCache(tmp_path / "cache")
    for k, inst_id in enumerate(dict.fromkeys(v.timing + v.rotation)):
        cache.save(
            "yfinance",
            cfg.instrument(inst_id).data_symbol,
            make_bars(800, seed=k, start="2021-11-01"),
        )
    n = run_precompute(cfg, "bootstrap", "all")
    assert n > 0
    # Stand-in for Kronos so the pipeline can run offline: copy bootstrap forecasts under its key.
    store = ForecastStore(v.forecast_dir)
    for inst_id in dict.fromkeys(v.timing + v.rotation):
        store.append(
            model_key(cfg, "kronos"), inst_id, store.load(model_key(cfg, "bootstrap"), inst_id)
        )
    res = evaluate(cfg)
    assert res.verdict.label in {"VIABLE", "FILTER_ONLY", "NOT_VIABLE", "INSUFFICIENT_DATA"}
    assert {"direction_timing", "crps_vs_bootstrap", "rank_ic_rotation"} == set(
        res.verdict.tests["test"]
    )
    assert {"A:kronos", "B:kronos", "B:equal_weight"} <= set(res.strategy_returns)
    report = write_outputs(res, tmp_path / "out")
    assert report.exists() and (tmp_path / "out" / "equity_B_rotation.png").exists()
    # Identical forecasts under both keys -> zero CRPS difference.
    crps = res.verdict.tests.set_index("test").loc["crps_vs_bootstrap"]
    assert crps["pre_mean"] == pytest.approx(0.0, abs=1e-12)
