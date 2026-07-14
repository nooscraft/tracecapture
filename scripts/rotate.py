#!/usr/bin/env python3
"""Size rotation + retention pruning for tracecapture. Never blocks long."""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path
from typing import Optional

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import tc_lib as lib  # noqa: E402


def maybe_rotate_session(session_dir: Path, rotate_bytes: int = 10485760) -> Optional[Path]:
    """If events.jsonl exceeds rotate_bytes, rename to events.jsonl.<ts>."""
    if rotate_bytes <= 0:
        return None
    events = session_dir / "events.jsonl"
    try:
        if not events.is_file():
            return None
        if events.stat().st_size < rotate_bytes:
            return None
        ts = time.strftime("%Y%m%d%H%M%S")
        dest = session_dir / ("events.jsonl.%s" % ts)
        # avoid clobber
        n = 0
        while dest.exists():
            n += 1
            dest = session_dir / ("events.jsonl.%s.%d" % (ts, n))
        os.replace(str(events), str(dest))
        return dest
    except Exception:
        return None


def prune_sessions(traces_root: Path, retention_days: int = 14) -> int:
    """Delete session dirs older than retention_days. Returns count removed."""
    if retention_days is None or retention_days < 0:
        return 0
    if retention_days == 0:
        # 0 means keep forever
        return 0
    cutoff = time.time() - (retention_days * 86400)
    removed = 0
    try:
        if not traces_root.is_dir():
            return 0
        for p in list(traces_root.iterdir()):
            if not p.is_dir() or p.name.startswith("."):
                continue
            try:
                mtime = p.stat().st_mtime
                # prefer manifest ended_at / events mtime
                events = p / "events.jsonl"
                if events.is_file():
                    mtime = max(mtime, events.stat().st_mtime)
                if mtime < cutoff:
                    shutil.rmtree(p, ignore_errors=True)
                    removed += 1
            except Exception:
                continue
    except Exception:
        return removed
    return removed


def main(argv) -> int:
    # rotate.py [traces_root] [--days N] [--rotate-bytes N]
    traces = None
    days = 14
    rbytes = 10485760
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--days" and i + 1 < len(argv):
            days = int(argv[i + 1])
            i += 2
        elif a == "--rotate-bytes" and i + 1 < len(argv):
            rbytes = int(argv[i + 1])
            i += 2
        elif not a.startswith("-"):
            traces = Path(a)
            i += 1
        else:
            i += 1
    if traces is None:
        cfg = lib.load_config()
        traces, _ = lib.resolve_storage_dir(cfg)
        rbytes = int(cfg.get("rotate_bytes") or rbytes)
        days = int(cfg.get("retention_days") or days)
    for sess in lib.list_sessions(traces):
        maybe_rotate_session(sess, rbytes)
    n = prune_sessions(traces, days)
    print("pruned %d session(s) under %s" % (n, traces))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Exception as exc:
        sys.stderr.write("rotate error: %s\n" % exc)
        raise SystemExit(0)
