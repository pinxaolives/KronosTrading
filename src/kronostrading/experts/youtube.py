"""Fetch new videos of a YouTube channel and their automatic transcripts (no API key).

The channel's public RSS feed lists its latest ~15 videos; transcripts come from
`youtube-transcript-api` (optional extra `experts`). Transcripts are stored privately for
personal analysis only.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from defusedxml import ElementTree

FEED_URL = "https://www.youtube.com/feeds/videos.xml"
_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept-Language": "en"}
# Skips the EU consent interstitial on youtube.com pages.
_COOKIES = {"SOCS": "CAI"}
_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}
_CHANNEL_RE = re.compile(r"/channel/(UC[\w-]{22})")
_PAGE_ID_RES = (
    re.compile(r'"externalId":"(UC[\w-]{22})"'),
    re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"'),
    re.compile(r'"channelId":"(UC[\w-]{22})"'),
)


class YouTubeError(RuntimeError):
    pass


class YouTubeBlockedError(YouTubeError):
    """YouTube refuses transcript requests from this connection (usually temporary)."""


@dataclass(frozen=True)
class Video:
    id: str
    title: str
    published: date
    approx: bool = False  # date estimated from "3 weeks ago" on the channel page

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.id}"


def channel_id_from_page(html: str) -> str | None:
    for rx in _PAGE_ID_RES:
        m = rx.search(html)
        if m:
            return m.group(1)
    return None


def resolve_channel_id(channel: str, client: httpx.Client | None = None) -> str:
    """Accept a channel id, a /channel/ URL, an @handle or a handle URL."""
    channel = channel.strip()
    if re.fullmatch(r"UC[\w-]{22}", channel):
        return channel
    m = _CHANNEL_RE.search(channel)
    if m:
        return m.group(1)
    handle = channel if channel.startswith("http") else None
    if handle is None:
        handle = "https://www.youtube.com/" + (
            channel if channel.startswith("@") else "@" + channel
        )
    own = client is None
    c = client or httpx.Client(headers=_HEADERS, cookies=_COOKIES, follow_redirects=True)
    try:
        r = c.get(handle, timeout=20)
        r.raise_for_status()
    except httpx.HTTPError as exc:
        raise YouTubeError(f"could not open {handle}: {exc}") from exc
    finally:
        if own:
            c.close()
    cid = channel_id_from_page(r.text)
    if cid is None:
        raise YouTubeError(f"no channel id found on {handle}")
    return cid


def parse_feed(xml: str) -> list[Video]:
    root = ElementTree.fromstring(xml)
    out = []
    for e in root.findall("a:entry", _NS):
        vid = e.findtext("yt:videoId", default="", namespaces=_NS)
        title = e.findtext("a:title", default="", namespaces=_NS)
        pub = e.findtext("a:published", default="", namespaces=_NS)
        if not vid or not pub:
            continue
        out.append(Video(vid, title, datetime.fromisoformat(pub).date()))
    return sorted(out, key=lambda v: v.published)


def _feed(channel_id: str, client: httpx.Client | None = None) -> str:
    own = client is None
    c = client or httpx.Client(headers=_HEADERS, follow_redirects=True)
    try:
        r = c.get(FEED_URL, params={"channel_id": channel_id}, timeout=20)
        r.raise_for_status()
    except httpx.HTTPError as exc:
        raise YouTubeError(f"feed request failed for {channel_id}: {exc}") from exc
    finally:
        if own:
            c.close()
    return r.text


def latest_videos(channel_id: str, client: httpx.Client | None = None) -> list[Video]:
    return parse_feed(_feed(channel_id, client))


def feed_title(xml: str) -> str:
    return (
        ElementTree.fromstring(xml).findtext("a:title", default="", namespaces=_NS) or ""
    ).strip()


def channel_title(channel_id: str, client: httpx.Client | None = None) -> str:
    return feed_title(_feed(channel_id, client))


_UNITS = (  # stems in English, Spanish and Catalan, without accents
    (("second", "segund", "segon"), 0),
    (("minut",), 0),
    (("hour", "hora"), 0),
    (("day", "dia"), 1),
    (("week", "seman", "setman"), 7),
    (("month", "mes"), 30),
    (("year", "ano", "any"), 365),
)
_AGE_RE = re.compile(r"(\d+)\s+([a-z]+)")


def relative_days(label: str) -> int | None:
    """Days in "3 weeks ago" / "hace 3 semanas" / "fa 3 setmanes"; None if not understood."""
    s = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().lower()
    m = _AGE_RE.search(s)
    if not m:
        return None
    n, word = int(m.group(1)), m.group(2)
    for stems, days in _UNITS:
        if word.startswith(stems):
            return n * days
    return None


def _walk(o: object, key: str, out: list[dict[str, Any]]) -> None:
    if isinstance(o, dict):
        if key in o and isinstance(o[key], dict):
            out.append(o[key])
        for v in o.values():
            _walk(v, key, out)
    elif isinstance(o, list):
        for v in o:
            _walk(v, key, out)


def parse_videos_page(html: str, today: date) -> list[Video]:
    """Videos on a channel's /videos tab (the latest 30), with approximate dates."""
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", html, re.S)
    if not m:
        return []
    found: list[dict[str, Any]] = []
    _walk(json.loads(m.group(1)), "lockupViewModel", found)
    out = []
    for lv in found:
        if lv.get("contentType") not in (None, "LOCKUP_CONTENT_TYPE_VIDEO"):
            continue
        vid = lv.get("contentId")
        md = lv.get("metadata", {}).get("lockupMetadataViewModel", {})
        title = md.get("title", {}).get("content", "")
        rows = md.get("metadata", {}).get("contentMetadataViewModel", {}).get("metadataRows", [])
        days = None
        for row in rows:
            for part in row.get("metadataParts", []):
                label = part.get("accessibilityLabel") or part.get("text", {}).get("content", "")
                days = relative_days(label) if days is None else days
        if not vid or days is None:
            continue
        out.append(Video(vid, title, today - timedelta(days=days), approx=True))
    return out


def channel_page_videos(
    channel_id: str, language: str = "es", client: httpx.Client | None = None
) -> list[Video]:
    """The latest 30 videos of the channel's /videos tab. Titles come in the original language
    when `language` is the channel's own (YouTube translates them otherwise)."""
    own = client is None
    c = client or httpx.Client(headers=_HEADERS, cookies=_COOKIES, follow_redirects=True)
    url = f"https://www.youtube.com/channel/{channel_id}/videos"
    try:
        r = c.get(url, headers={"Accept-Language": language}, timeout=20)
        r.raise_for_status()
    except httpx.HTTPError as exc:
        raise YouTubeError(f"could not open {url}: {exc}") from exc
    finally:
        if own:
            c.close()
    return parse_videos_page(r.text, datetime.now().astimezone().date())


_DATE_RE = re.compile(r'itemprop="(?:datePublished|uploadDate)" content="(\d{4}-\d{2}-\d{2})')


def exact_date(video_id: str, client: httpx.Client | None = None) -> date | None:
    """Publication date from the video page (no transcript request involved)."""
    own = client is None
    c = client or httpx.Client(headers=_HEADERS, cookies=_COOKIES, follow_redirects=True)
    try:
        r = c.get(f"https://www.youtube.com/watch?v={video_id}", timeout=20)
        r.raise_for_status()
    except httpx.HTTPError:
        return None
    finally:
        if own:
            c.close()
    m = _DATE_RE.search(r.text)
    return date.fromisoformat(m.group(1)) if m else None


def _stamp(seconds: float) -> str:
    s = int(seconds)
    return (
        f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"
    )


def timestamped_text(snippets: list[dict[str, Any]], every: float = 60.0) -> str:
    """Join transcript snippets into paragraphs that start with a [m:ss] mark every ~minute."""
    paras: list[str] = []
    cur: list[str] = []
    start = 0.0
    for sn in snippets:
        t = float(sn["start"])
        if cur and t - start >= every:
            paras.append(f"[{_stamp(start)}] " + " ".join(cur))
            cur = []
        if not cur:
            start = t
        txt = str(sn["text"]).replace("\n", " ").strip()
        if txt:
            cur.append(txt)
    if cur:
        paras.append(f"[{_stamp(start)}] " + " ".join(cur))
    return "\n".join(paras)


def fetch_transcript(video_id: str, languages: list[str]) -> tuple[str, str, bool]:
    """Return (text with minute marks, language code, auto-generated?)."""
    from youtube_transcript_api import YouTubeTranscriptApi
    from youtube_transcript_api._errors import (
        IpBlocked,
        RequestBlocked,
        YouTubeTranscriptApiException,
    )

    api = YouTubeTranscriptApi()
    try:
        tl = api.list(video_id)
        try:
            tr = tl.find_transcript(languages)
        except YouTubeTranscriptApiException:
            tr = next(iter(tl))  # whatever exists, in its own language
        fetched = tr.fetch()
    except (IpBlocked, RequestBlocked) as exc:
        raise YouTubeBlockedError("YouTube blocks transcripts from this connection") from exc
    except (YouTubeTranscriptApiException, StopIteration) as exc:
        raise YouTubeError(f"no transcript for {video_id}: {type(exc).__name__}") from exc
    snippets = [{"start": s.start, "text": s.text} for s in fetched]
    return timestamped_text(snippets), tr.language_code, tr.is_generated


def transcript_path(folder: Path, expert: str, v: Video) -> Path:
    return folder / expert / f"{v.published:%Y-%m-%d}_{v.id}.json"


def save_transcript(
    path: Path, expert: str, v: Video, text: str, language: str, generated: bool
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": v.id,
        "expert": expert,
        "title": v.title,
        "published": v.published.isoformat(),
        "url": v.url,
        "language": language,
        "auto_generated": generated,
        "fetched": datetime.now(UTC).date().isoformat(),
        "text": text,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def load_transcript(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data
