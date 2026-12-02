"""Shared steps for the CLI and the dashboard: add an expert, fetch new transcripts."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from kronostrading.experts import claims as cl
from kronostrading.experts import youtube as yt

BLOCKED_MSG = (
    "YouTube està bloquejant temporalment les transcripcions des d'aquesta connexió. "
    "S'atura la descàrrega per no empitjorar-ho. Torna-ho a provar d'aquí unes hores; "
    "els vídeos que falten es baixaran llavors."
)


def paths(folder: Path) -> tuple[Path, Path, Path]:
    """(experts file, claims file, transcripts folder) inside private/experts."""
    return folder / "experts.local.yaml", folder / "claims.local.yaml", folder / "transcripts"


def slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:30] or "expert"


def add_expert(
    folder: Path,
    channel: str,
    name: str = "",
    languages: list[str] | None = None,
    incentives: str = "",
) -> cl.ExpertCfg:
    """Check that the channel exists and has a feed, then store it.

    The name defaults to the channel's own title. Raises YouTubeError or ValueError.
    """
    experts_path, _, _ = paths(folder)
    ef = cl.load_experts(experts_path)
    cid = yt.resolve_channel_id(channel)
    if any(e.channel_id == cid for e in ef.experts):
        raise ValueError("aquest canal ja hi és")
    title = yt.channel_title(cid)
    name = name.strip() or title or channel
    base, n = slug(name), 1
    eid = base
    while any(e.id == eid for e in ef.experts):
        n += 1
        eid = f"{base}-{n}"
    e = cl.ExpertCfg(
        id=eid,
        name=name,
        channel=channel.strip(),
        channel_id=cid,
        languages=languages or ["es", "ca", "en"],
        incentives=incentives.strip(),
    )
    ef.experts.append(e)
    cl.save_experts(ef, experts_path)
    return e


Log = Callable[[str], None]


def list_videos(folder: Path, log: Log = print) -> list[tuple[cl.ExpertCfg, yt.Video]]:
    """Latest videos of every active expert: the last 30 of the channel's /videos tab plus the
    public feed (exact dates, and it also has the shorts). Newest first.

    Only reads public pages: no transcript is requested, so this does not count against
    YouTube's transcript limits.
    """
    experts_path, _, _ = paths(folder)
    ef = cl.load_experts(experts_path)
    out: list[tuple[cl.ExpertCfg, yt.Video]] = []
    changed = False
    for e in ef.experts:
        if not e.active:
            continue
        try:
            if not e.channel_id:
                e.channel_id = yt.resolve_channel_id(e.channel)
                changed = True
            exact = {v.id: v for v in yt.latest_videos(e.channel_id)}
        except yt.YouTubeError as exc:
            log(f"[{e.name}] {exc}")
            exact = {}
        try:
            page = yt.channel_page_videos(
                e.channel_id or "", e.languages[0] if e.languages else "es"
            )
        except yt.YouTubeError as exc:
            log(f"[{e.name}] {exc}")
            page = []
        merged = {v.id: v for v in page} | exact  # the feed's exact dates win
        out += [(e, v) for v in merged.values()]
    if changed:
        cl.save_experts(ef, experts_path)
    return sorted(out, key=lambda ev: ev[1].published, reverse=True)


def download(folder: Path, picks: list[tuple[cl.ExpertCfg, yt.Video]], log: Log = print) -> int:
    """Download the transcripts of the chosen videos; returns how many were added.

    Stops at the first block so as not to make it worse.
    """
    _, claims_path, transcripts = paths(folder)
    cf = cl.load_claims(claims_path)
    known = {v.id for v in cf.videos}
    new = 0
    for e, v in picks:
        if v.id in known:
            continue
        if v.approx:
            d = yt.exact_date(v.id)
            v = yt.Video(v.id, v.title, d) if d else v
        try:
            text, lang, gen = yt.fetch_transcript(v.id, e.languages)
        except yt.YouTubeBlockedError:
            log(BLOCKED_MSG)
            break
        except yt.YouTubeError as exc:
            log(f"[{e.name}] {v.published} {v.title[:60]}: {exc}")
            continue
        yt.save_transcript(yt.transcript_path(transcripts, e.id, v), e.id, v, text, lang, gen)
        cf.videos.append(cl.VideoRecord(id=v.id, expert=e.id, title=v.title, published=v.published))
        known.add(v.id)
        new += 1
        log(f"[{e.name}] {v.published} {v.title[:70]} ({len(text):,} caràcters, {lang})")
    if new:
        cf.videos.sort(key=lambda v: (v.published, v.expert))
        cl.save_claims(cf, claims_path)
    return new


def set_skipped(folder: Path, skip: dict[str, bool]) -> int:
    """Mark downloaded videos as skipped (True) or to evaluate (False); returns changes.

    Videos already processed keep their claims whatever the flag says.
    """
    _, claims_path, _ = paths(folder)
    cf = cl.load_claims(claims_path)
    changed = 0
    for v in cf.videos:
        if v.id in skip and v.skipped != skip[v.id]:
            v.skipped = skip[v.id]
            changed += 1
    if changed:
        cl.save_claims(cf, claims_path)
    return changed


def fetch_new(folder: Path, days: int = 30, log: Log = print) -> int:
    """Download transcripts of every video not seen yet from the last `days` days."""
    experts_path, claims_path, _ = paths(folder)
    if not cl.load_experts(experts_path).experts:
        log("No hi ha cap expert configurat.")
        return 0
    known = {v.id for v in cl.load_claims(claims_path).videos}
    since = datetime.now().astimezone().date() - timedelta(days=days)
    picks = [
        (e, v) for e, v in list_videos(folder, log) if v.id not in known and v.published >= since
    ]
    return download(folder, picks, log)
