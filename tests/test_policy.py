from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from kronostrading.policy import metrics, proxies, signals
from kronostrading.policy.series import _read_cache, _write_cache, parse_fred_csv, parse_msci
from kronostrading.policy.simulate import Policy, simulate


def _idx(n: int, start: str = "2000-01-31") -> pd.DatetimeIndex:
    return pd.date_range(start, periods=n, freq="ME")


def test_policy_rejects_bad_weights() -> None:
    with pytest.raises(ValueError):
        Policy(weights={"a": 0.5, "b": 0.4}, rebalance="never")
    with pytest.raises(ValueError):
        Policy(weights={"a": 0.5, "b": 0.5}, blocks={"x": ["c"]}, rebalance="never")


def test_never_rebalanced_is_buy_and_hold() -> None:
    idx = _idx(3)
    r = pd.DataFrame({"eq": [0.10, -0.20, 0.05], "bd": [0.0, 0.01, 0.0]}, index=idx)
    res = simulate(r, Policy(weights={"eq": 0.5, "bd": 0.5}, rebalance="never"))
    eq_val = 0.5 * 1.10 * 0.80 * 1.05
    bd_val = 0.5 * 1.0 * 1.01 * 1.0
    assert res.equity.iloc[-1] == pytest.approx(eq_val + bd_val)
    assert res.rebalances == []


def test_monthly_rebalance_compounds_blended_returns() -> None:
    idx = _idx(3)
    r = pd.DataFrame({"eq": [0.10, -0.20, 0.05], "bd": [0.0, 0.01, 0.0]}, index=idx)
    res = simulate(r, Policy(weights={"eq": 0.5, "bd": 0.5}, rebalance="monthly"))
    expected = (1 + 0.05) * (1 - 0.095) * (1 + 0.025)
    assert res.equity.iloc[-1] == pytest.approx(expected)


def test_band_rebalance_triggers_only_outside_band() -> None:
    idx = _idx(2)
    # Month 1: equity +10% -> weight 0.5*1.1/1.05 = 0.5238 (inside 0.45-0.55).
    # Month 2: equity +30% -> weight above 0.55 -> rebalance at month 2.
    r = pd.DataFrame({"eq": [0.10, 0.30], "bd": [0.0, 0.0]}, index=idx)
    pol = Policy(
        weights={"eq": 0.5, "bd": 0.5},
        blocks={"EQ": ["eq"]},
        bands={"EQ": (0.45, 0.55)},
        rebalance="bands",
    )
    res = simulate(r, pol)
    assert res.rebalances == [idx[1]]
    assert res.weights.loc[idx[0], "eq"] == pytest.approx(0.55 / 1.05)


def test_rebalance_decision_has_no_lookahead() -> None:
    """Changing a later month's return must not change earlier equity values."""
    idx = _idx(6)
    base = pd.DataFrame({"eq": [0.02, -0.15, 0.04, 0.01, 0.03, 0.02], "bd": 0.001}, index=idx)
    pol = Policy(weights={"eq": 0.3, "bd": 0.7}, blocks={"EQ": ["eq"]}, bands={"EQ": (0.28, 0.33)})
    a = simulate(base, pol).equity
    shocked = base.copy()
    shocked.iloc[4, 0] = -0.5
    b = simulate(shocked, pol).equity
    pd.testing.assert_series_equal(a.iloc[:5], b.iloc[:5])


def test_time_varying_targets_rebalance_next_month() -> None:
    idx = _idx(3)
    r = pd.DataFrame({"eq": [0.10, 0.10, 0.10], "cash": [0.0, 0.0, 0.0]}, index=idx)
    pol = Policy(weights={"eq": 0.5, "cash": 0.5}, rebalance="never")
    # Row idx[0] is decided at the end of month 1: go all cash from month 2 on.
    tg = pd.DataFrame({"eq": [0.0, 0.0, 0.0], "cash": [1.0, 1.0, 1.0]}, index=idx)
    res = simulate(r, pol, targets=tg)
    after_m1 = 0.5 * 1.1 + 0.5
    assert res.equity.iloc[1] == pytest.approx(after_m1)
    assert res.equity.iloc[-1] == pytest.approx(after_m1)  # flat afterwards
    assert res.rebalances == [idx[0]]
    with pytest.raises(ValueError):
        simulate(r, pol, targets=tg * 2)


def test_max_drawdown_and_recovery() -> None:
    eq = pd.Series([1.0, 1.2, 0.9, 0.96, 1.25, 1.1], index=_idx(6))
    dd = metrics.max_drawdown(eq)
    assert dd.depth == pytest.approx(0.9 / 1.2 - 1)
    assert dd.peak == eq.index[1]
    assert dd.trough == eq.index[2]
    assert dd.recovered == eq.index[4]
    # A window around the second dip measures it from the all-time high (1.25).
    dd2 = metrics.max_drawdown(eq, start=eq.index[5])
    assert dd2.depth == pytest.approx(1.1 / 1.25 - 1)
    assert dd2.recovered is None


def test_calendar_year_returns_need_full_years() -> None:
    idx = pd.date_range("2000-06-30", "2003-03-31", freq="ME")
    eq = pd.Series(np.linspace(1.0, 2.0, len(idx)), index=idx)
    years = metrics.calendar_year_returns(eq)
    assert list(years.index) == [2001, 2002]


def test_tracking_identical_series() -> None:
    r = pd.Series(np.random.default_rng(0).normal(0, 0.02, 24), index=_idx(24))
    t = metrics.tracking(r, r)
    assert t["corr"] == pytest.approx(1.0)
    assert t["diff_ann"] == pytest.approx(0.0)


def test_cash_and_bond_proxies() -> None:
    rate = pd.Series([3.0, 3.0, 3.0], index=_idx(3))
    cash = proxies.cash_return(rate, fee_pct=0.12)
    assert cash.iloc[0] == pytest.approx((3.0 - 0.12) / 1200)
    y = pd.Series([2.0, 3.0], index=_idx(2))
    bond = proxies.synthetic_bond_return(y, duration=2.0)
    assert bond.iloc[0] == pytest.approx(0.02 / 12 - 2.0 * 0.01)


def test_hedged_return_adds_rate_differential() -> None:
    idx = _idx(2)
    r = pd.Series([0.01, 0.01], index=idx)
    eur = pd.Series([2.4, 2.4], index=idx)
    usd = pd.Series([3.6, 3.6], index=idx)
    h = proxies.hedged_return(r, eur, usd)
    assert h.iloc[0] == pytest.approx(0.01 + (2.4 - 3.6) / 1200)


def test_splice_prefers_primary() -> None:
    fb = pd.Series([0.1, 0.2, 0.3], index=_idx(3))
    pr = pd.Series([9.0], index=_idx(3)[2:])
    out = proxies.splice(pr, fb)
    assert list(out) == [0.1, 0.2, 9.0]


def test_conditional_difference_detects_shift() -> None:
    rng = np.random.default_rng(1)
    idx = _idx(300)
    cond = pd.Series(rng.random(300) < 0.3, index=idx)
    y = pd.Series(rng.normal(0, 0.01, 300), index=idx) + cond * 0.02
    res = signals.conditional_difference(y, cond, lag=1)
    assert res.beta == pytest.approx(0.02, abs=0.004)
    assert res.p_two_sided < 0.01
    assert res.mean_true - res.mean_false == pytest.approx(res.beta)


def test_runs_and_consecutive() -> None:
    idx = _idx(7)
    c = pd.Series([False, True, True, False, True, True, True], index=idx)
    assert signals.runs(c) == [(idx[1], idx[2]), (idx[4], idx[6])]
    two = signals.consecutive(c, 2)
    assert list(two) == [False, False, True, False, False, True, True]


def test_forward_return_alignment() -> None:
    lv = pd.Series([100.0, 110.0, 99.0], index=_idx(3))
    f = signals.forward_return(lv, 1)
    assert f.iloc[0] == pytest.approx(0.10)
    assert np.isnan(f.iloc[-1])


def test_parsers_and_cache_roundtrip(tmp_path: Path) -> None:
    payload = {
        "indexes": {
            "INDEX_LEVELS": [
                {"calc_date": 20001229, "level_eod": 100.0},
                {"calc_date": 20010131, "level_eod": 101.5},
            ]
        }
    }
    s = parse_msci(payload)
    assert list(s.index) == [pd.Timestamp("2000-12-31"), pd.Timestamp("2001-01-31")]
    f = parse_fred_csv("observation_date,X\n2020-01-01,1.5\n2020-02-01,.\n2020-03-01,2.0\n")
    assert len(f) == 2
    p = tmp_path / "x.csv"
    _write_cache(p, s)
    back = _read_cache(p)
    assert back is not None
    pd.testing.assert_series_equal(back, s, check_names=False, check_freq=False)
