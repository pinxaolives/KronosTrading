"""CLI: python -m kronostrading.experts {fetch,pending,process}

fetch    download transcripts of new videos from the channels in experts.local.yaml
process  extract the claims of pending videos with headless Claude Code (the dashboard button)
pending  list videos chosen for evaluation whose claims have not been extracted yet
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from kronostrading.experts import claims as cl
from kronostrading.experts import extract, pipeline

ROOT = Path(__file__).resolve().parents[3]
FOLDER = Path(os.environ.get("KT_PRIVATE_DIR", ROOT / "private")) / "experts"


def _out(msg: str) -> None:
    sys.stdout.buffer.write((msg + "\n").encode("utf-8", "replace"))
    sys.stdout.buffer.flush()  # the dashboard follows the log while it runs


def fetch(days: int) -> int:
    n = pipeline.fetch_new(FOLDER, days, _out)
    _out(f"{n} new transcript(s).")
    return 0


def pending() -> int:
    _, claims_path, transcripts = pipeline.paths(FOLDER)
    cf = cl.load_claims(claims_path)
    todo = [v for v in cf.videos if v.pending]
    for v in todo:
        p = transcripts / v.expert / f"{v.published:%Y-%m-%d}_{v.id}.json"
        size = p.stat().st_size if p.exists() else 0
        _out(f"{v.expert}\t{v.published}\t{v.id}\t{size:,} B\t{v.title[:70]}\t{p}")
    _out(f"{len(todo)} pending video(s).")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m kronostrading.experts")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--days", type=int, default=30, help="ignore videos older than this")
    sub.add_parser("pending")
    sub.add_parser("process")
    a = ap.parse_args()
    if a.cmd == "process":
        extract.run_locked(FOLDER, _out)
        return 0
    return fetch(a.days) if a.cmd == "fetch" else pending()


if __name__ == "__main__":
    raise SystemExit(main())
