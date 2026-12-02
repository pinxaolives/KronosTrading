"""Expert claims, resolution, base rates and portfolio impact on synthetic data."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from kronostrading.dashboard.portfolio import DashboardConfig, holdings
from kronostrading.experts import claims as cl
from kronostrading.experts import impact as im
from kronostrading.experts import youtube as yt


def _line(start: str, days: int, p0: float, step: float) -> pd.Series:
    idx = pd.bdate_range(start, periods=days)
    return pd.Series(p0 + step * np.arange(days), index=idx, dtype=float)


def _claim(**kw: object) -> cl.Claim:
    base: dict[str, object] = {
        "id": "x-1",
        "expert": "x",
        "said": date(2026, 1, 5),
        "kind": "direction",
        "text": "t",
        "instrument": "sp500",
        "direction": "up",
        "horizon": date(2026, 3, 2),
    }
    base.update(kw)
    return cl.Claim.model_validate(base)


def test_validation() -> None:
    with pytest.raises(ValueError):
        _claim(instrument="nope")
    with pytest.raises(ValueError):
        _claim(kind="level", threshold=None)
    with pytest.raises(ValueError):
        _claim(horizon=date(2026, 1, 1))
    assert _claim(kind="vague", horizon=None, instrument=None, direction=None).kind == "vague"


def test_resolve_direction_level_touch() -> None:
    up = _line("2025-01-01", 400, 100.0, 0.1)  # rises steadily
    today = date(2026, 6, 1)
    assert cl.resolve(_claim(), up, today).status == "hit"
    assert cl.resolve(_claim(direction="down"), up, today).status == "miss"
    assert cl.resolve(_claim(), up, date(2026, 2, 1)).status == "open"
    lvl = _claim(kind="level", threshold=1000.0)
    assert cl.resolve(lvl, up, today).status == "miss"
    p0 = cl.resolve(_claim(), up, today).start
    touch = _claim(kind="touch", threshold=p0 + 1.0, horizon=date(2026, 12, 31))
    r = cl.resolve(touch, up, date(2026, 2, 1))
    assert r.status == "hit" and r.resolved_on is not None and r.resolved_on < date(2026, 2, 1)
    assert (
        cl.resolve(_claim(kind="event", instrument=None, direction=None), up, today).status
        == "open"
    )
    assert cl.resolve(_claim(outcome=False), up, today).status == "miss"


def test_base_rate_no_lookahead() -> None:
    idx = pd.bdate_range("2000-01-03", "2026-12-31")
    past = pd.Series(100.0 + 0.01 * np.arange(len(idx)), index=idx)
    future = past.copy()
    future[future.index > "2026-01-05"] = 1.0  # a crash after the claim must not matter
    c = _claim()
    assert cl.base_rate(c, past) == pytest.approx(1.0)
    assert cl.base_rate(c, future) == pytest.approx(1.0)
    assert cl.base_rate(_claim(direction="down"), past) == pytest.approx(0.0)


def test_base_rate_touch_vs_level() -> None:
    rng = np.random.default_rng(0)
    idx = pd.bdate_range("2000-01-03", "2026-01-05")
    s = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx)))), index=idx)
    p0 = float(s.iloc[-1])
    lvl = cl.base_rate(_claim(kind="level", threshold=p0 * 1.05), s)
    tch = cl.base_rate(_claim(kind="touch", threshold=p0 * 1.05), s)
    assert 0 < lvl < tch < 1  # touching a level is easier than ending above it


def test_evaluate_and_scorecard() -> None:
    up = _line("2025-01-01", 400, 100.0, 0.1)
    prices = {"^GSPC": up}
    claims = [
        _claim(id="a-1", expert="a", probability=0.8),
        _claim(id="a-2", expert="a", direction="down", probability=0.6),
        _claim(id="a-3", expert="a", kind="vague", horizon=None, instrument=None, direction=None),
        _claim(id="b-1", expert="b", horizon=date(2027, 1, 4)),
    ]
    ev = cl.evaluate(claims, prices, date(2026, 6, 1))
    sc = cl.scorecard(ev)
    assert sc.loc["a", "resolved"] == 2 and sc.loc["a", "hit_rate"] == pytest.approx(0.5)
    assert sc.loc["a", "vague_share"] == pytest.approx(1 / 3)
    assert sc.loc["a", "brier"] == pytest.approx(((0.8 - 1) ** 2 + 0.6**2) / 2)
    assert sc.loc["b", "open"] == 1 and not sc.loc["b", "enough"]


def test_roundtrip(tmp_path: Path) -> None:
    cf = cl.ClaimsFile(
        videos=[cl.VideoRecord(id="v", expert="a", title="T", published=date(2026, 1, 5))],
        claims=[_claim(id="a-1", expert="a")],
    )
    p = tmp_path / "claims.local.yaml"
    cl.save_claims(cf, p)
    assert cl.load_claims(p) == cf
    assert cl.next_claim_id(cf, "a", date(2026, 1, 5)) == "a-20260105-1"
    with pytest.raises(ValueError):
        cl.ClaimsFile(claims=[_claim(id="d"), _claim(id="d")])


def test_open_views_and_impact() -> None:
    gold = _line("2025-01-01", 600, 2000.0, 0.0)
    claims = [
        _claim(
            id="a-1",
            expert="a",
            instrument="or",
            kind="level",
            threshold=1600.0,
            direction="down",
            horizon=date(2027, 6, 1),
        ),
        _claim(id="a-2", expert="a", magnitude=-20.0, direction="down", horizon=date(2027, 6, 1)),
    ]
    views = cl.open_views(claims, {"GC=F": gold}, date(2026, 6, 1))
    assert set(views["bucket"]) == {"or", "borsa_mundial"}
    b = im.bucket_shocks(views)
    assert b["or"] == pytest.approx(-0.20)
    assert b["borsa_mundial"] == pytest.approx(-0.18)  # S&P factor 0.9
    shocks = im.proxy_shocks(b, {"World": 1.0, "EM": 1.2})
    assert shocks["EM"] == pytest.approx(-0.216) and shocks["Cash"] == 0.0

    cfg = DashboardConfig.model_validate(
        {
            "blocks": {
                "RV": {"label": "E", "target": 0.5, "band": [0.47, 0.53]},
                "RF": {"label": "B", "target": 0.5},
            },
            "positions": {
                "A": {"label": "A", "block": "RV", "proxy": "World", "stress": "DM"},
                "B": {"label": "B", "block": "RF", "proxy": "Cash", "stress": "cash"},
            },
        }
    )
    h = holdings({"A": 500.0, "B": 500.0}, 0.0, cfg)
    imp = im.scenario_impact(h, cfg, shocks)
    assert float(imp["change"].sum()) == pytest.approx(-90.0)
    after = im.after_shock(imp, cfg)
    assert bool(after.loc["RV", "outside"])
    assert float(after.loc["RV", "rebalance_eur"]) == pytest.approx(0.5 * 910 - 410)


def test_feed_and_text() -> None:
    xml = (
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">'
        "<entry><yt:videoId>abc</yt:videoId><title>Two</title>"
        "<published>2026-11-02T10:00:00+00:00</published></entry>"
        "<entry><yt:videoId>def</yt:videoId><title>One</title>"
        "<published>2026-11-01T10:00:00+00:00</published></entry></feed>"
    )
    vs = yt.parse_feed(xml)
    assert [v.id for v in vs] == ["def", "abc"]
    assert yt.channel_id_from_page('x"externalId":"UC' + "a" * 22 + '"') == "UC" + "a" * 22
    txt = yt.timestamped_text(
        [{"start": 0, "text": "hola"}, {"start": 30, "text": "a tots"}, {"start": 75, "text": "bé"}]
    )
    assert txt == "[0:00] hola a tots\n[1:15] bé"


def test_slug_and_feed_title() -> None:
    from kronostrading.experts import pipeline

    assert pipeline.slug("Canal Ñ · Economía!") == "canal-n-economia"
    xml = '<feed xmlns="http://www.w3.org/2005/Atom"><title> Canal X </title></feed>'
    assert yt.feed_title(xml) == "Canal X"


def test_pick_download_and_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kronostrading.experts import pipeline

    experts_path, claims_path, transcripts = pipeline.paths(tmp_path)
    e = cl.ExpertCfg(id="a", name="A", channel="@a", channel_id="UC" + "a" * 22)
    cl.save_experts(cl.ExpertsFile(experts=[e]), experts_path)
    vids = [yt.Video("v1", "One", date(2026, 11, 1)), yt.Video("v2", "Two", date(2026, 11, 2))]
    monkeypatch.setattr(yt, "latest_videos", lambda cid: vids)
    older = yt.Video("v0", "Zero", date(2026, 9, 1), approx=True)
    monkeypatch.setattr(yt, "channel_page_videos", lambda cid, lang: [vids[1], older])
    monkeypatch.setattr(yt, "exact_date", lambda vid: date(2026, 8, 30))
    calls: list[str] = []

    def fake_fetch(vid: str, langs: list[str]) -> tuple[str, str, bool]:
        calls.append(vid)
        if vid == "v3":
            raise yt.YouTubeBlockedError("blocked")
        return "[0:00] hola", "es", True

    monkeypatch.setattr(yt, "fetch_transcript", fake_fetch)
    listed = pipeline.list_videos(tmp_path)
    assert [v.id for _, v in listed] == ["v2", "v1", "v0"]  # newest first, no duplicates
    assert not listed[0][1].approx  # the feed's exact date wins
    listed = listed[:2][::-1]  # [v1, v2] for the rest of the test
    assert pipeline.download(tmp_path, [listed[1]]) == 1  # only the chosen one
    cf = cl.load_claims(claims_path)
    assert [v.id for v in cf.videos] == ["v2"] and cf.videos[0].pending
    assert (transcripts / "a" / "2026-11-02_v2.json").exists()
    assert pipeline.download(tmp_path, [listed[1]]) == 0  # already there
    msgs: list[str] = []
    blocked = (e, yt.Video("v3", "Three", date(2026, 11, 3)))
    assert pipeline.download(tmp_path, [blocked, listed[0]], msgs.append) == 0
    assert msgs == [pipeline.BLOCKED_MSG] and "v1" not in calls  # stops at the first block
    assert pipeline.set_skipped(tmp_path, {"v2": True}) == 1
    v2 = cl.load_claims(claims_path).videos[0]
    assert v2.skipped and not v2.pending
    assert pipeline.set_skipped(tmp_path, {"v2": True}) == 0
    assert pipeline.download(tmp_path, [(e, older)]) == 1
    v0 = next(v for v in cl.load_claims(claims_path).videos if v.id == "v0")
    assert v0.published == date(2026, 8, 30)  # exact date looked up before saving


def test_relative_days_and_videos_page() -> None:
    assert yt.relative_days("hace 3 días") == 3
    assert yt.relative_days("3 weeks ago") == 21
    assert yt.relative_days("fa 2 mesos") == 60
    assert yt.relative_days("hace 1 año") == 365
    assert yt.relative_days("hace 5 horas") == 0
    assert yt.relative_days("Premiere") is None
    lockup = {
        "contentId": "abc",
        "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
        "metadata": {
            "lockupMetadataViewModel": {
                "title": {"content": "Títol"},
                "metadata": {
                    "contentMetadataViewModel": {
                        "metadataRows": [
                            {
                                "metadataParts": [
                                    {"text": {"content": "1 K"}, "accessibilityLabel": "mil"},
                                    {
                                        "text": {"content": "hace 2 sem"},
                                        "accessibilityLabel": "hace 2 semanas",
                                    },
                                ]
                            }
                        ]
                    }
                },
            }
        },
    }
    data = json.dumps({"a": [{"lockupViewModel": lockup}]})
    html = f"x<script>var ytInitialData = {data};</script>"
    vs = yt.parse_videos_page(html, date(2026, 12, 2))
    assert vs == [yt.Video("abc", "Títol", date(2026, 11, 18), approx=True)]


def test_extract_with_fake_claude(tmp_path: Path) -> None:
    from kronostrading.experts import extract, pipeline

    experts_path, claims_path, transcripts = pipeline.paths(tmp_path)
    e = cl.ExpertCfg(id="a", name="A", channel="@a")
    cl.save_experts(cl.ExpertsFile(experts=[e]), experts_path)
    v = yt.Video("v1", "Vídeo", date(2026, 11, 20))
    yt.save_transcript(yt.transcript_path(transcripts, "a", v), "a", v, "[0:00] text", "es", True)
    cl.save_claims(
        cl.ClaimsFile(
            videos=[cl.VideoRecord(id="v1", expert="a", title="Vídeo", published=v.published)]
        ),
        claims_path,
    )
    answer = {
        "summary": "Parla de l'or.",
        "claims": [
            {
                "kind": "touch",
                "text": "L'or a 5.000",
                "instrument": "or",
                "direction": "up",
                "threshold": 5000,
                "horizon": "2027-11-20",
                "conviction": "alta",
                "minute": "3:10",
            },
            {"kind": "vague", "text": "Ve una tempesta", "horizon": None, "instrument": None},
            {
                "kind": "level",
                "text": "Sense nivell",
                "instrument": "or",
                "direction": "up",
                "horizon": "2027-01-01",
            },  # invalid: no threshold
        ],
    }
    prompts: list[str] = []

    def fake(prompt: str) -> str:
        prompts.append(prompt)
        return "```json\n" + json.dumps(answer) + "\n```"

    msgs: list[str] = []
    assert extract.process_pending(tmp_path, msgs.append, fake) == (1, 2)
    assert "no fiable" in prompts[0] and "Convencions d'extracció" in prompts[0]
    cf = cl.load_claims(claims_path)
    assert [c.id for c in cf.claims] == ["a-20261120-1", "a-20261120-2"]
    assert cf.claims[0].said == date(2026, 11, 20) and cf.claims[0].video == "v1"
    assert cf.videos[0].processed is not None and cf.videos[0].summary == "Parla de l'or."
    assert any("descartada" in m for m in msgs)
    assert extract.process_pending(tmp_path, msgs.append, fake) == (0, 0)  # nothing left

    def broken(prompt: str) -> str:
        raise extract.ExtractError(extract.LOGIN_MSG)

    cf.videos[0].processed = None
    cl.save_claims(cf, claims_path)
    assert extract.process_pending(tmp_path, msgs.append, broken) == (0, 0)
    assert cl.load_claims(claims_path).videos[0].pending  # left for the next try
