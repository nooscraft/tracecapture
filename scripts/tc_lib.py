#!/usr/bin/env python3
"""Shared helpers for tracecapture: config, paths, atomic IO, state."""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "capture_level": "args",  # metadata | args | full
    "record_results": True,
    "tools": {"allow": [], "deny": []},
    "max_payload_bytes": 4096,
    "rotate_bytes": 10485760,
    "retention_days": 14,
    "redact": {
        "extra_patterns": [],
        "extra_fields": [
            "password",
            "token",
            "secret",
            "api_key",
            "apikey",
            "authorization",
            "auth",
            "credential",
            "private_key",
        ],
    },
    "storage_dir": "",
}


def plugin_root() -> Path:
    env = os.environ.get("GROK_PLUGIN_ROOT") or os.environ.get("CLAUDE_PLUGIN_ROOT") or ""
    if env:
        return Path(env)
    # scripts/ is one level below plugin root
    return Path(__file__).resolve().parent.parent


def plugin_data() -> Path:
    env = os.environ.get("GROK_PLUGIN_DATA") or os.environ.get("CLAUDE_PLUGIN_DATA") or ""
    if env:
        return Path(env)
    return Path.home() / ".grok" / "tracecapture"


def fallback_note_path(data: Path) -> Path:
    return data / ".using_fallback_storage"


def iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(workspace: Optional[str] = None) -> Dict[str, Any]:
    """Load config: defaults < bundled < workspace < plugin data < TRACECAPTURE_CONFIG.

    Later sources win. Plugin data and env override workspace so a user can
    disable capture globally even when a repo ships an enabling config.
    """
    cfg = dict(DEFAULT_CONFIG)
    root = plugin_root()
    data = plugin_data()
    candidates = [
        root / "tracecapture.config.json",
        Path.home() / ".grok" / "tracecapture.config.json",
    ]
    if workspace:
        ws = Path(workspace)
        candidates.extend(
            [
                ws / "tracecapture.config.json",
                ws / ".tracecapture.config.json",
                ws / ".grok" / "tracecapture.config.json",
            ]
        )
    # Plugin data wins over workspace (user-level control)
    candidates.append(data / "tracecapture.config.json")
    # Explicit path always last among files
    env_path = os.environ.get("TRACECAPTURE_CONFIG")
    if env_path:
        candidates.append(Path(env_path))

    for p in candidates:
        try:
            if p.is_file():
                with open(p, "r", encoding="utf-8") as f:
                    user = json.load(f)
                if isinstance(user, dict):
                    cfg = deep_merge(cfg, user)
        except Exception:
            continue

    # Env overrides
    if os.environ.get("TRACECAPTURE_ENABLED", "").lower() in ("0", "false", "no"):
        cfg["enabled"] = False
    if os.environ.get("TRACECAPTURE_ENABLED", "").lower() in ("1", "true", "yes"):
        cfg["enabled"] = True
    lvl = os.environ.get("TRACECAPTURE_CAPTURE_LEVEL")
    if lvl in ("metadata", "args", "full"):
        cfg["capture_level"] = lvl
    return cfg


def resolve_storage_dir(cfg: Dict[str, Any]) -> Tuple[Path, bool]:
    """Return (traces_root, used_fallback)."""
    explicit = (cfg.get("storage_dir") or "").strip()
    if explicit:
        return Path(os.path.expanduser(explicit)).resolve(), False
    data = plugin_data()
    used_fallback = not bool(
        os.environ.get("GROK_PLUGIN_DATA") or os.environ.get("CLAUDE_PLUGIN_DATA")
    )
    return (data / "traces").resolve(), used_fallback


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def atomic_write_json(path: Path, obj: Any) -> None:
    ensure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_jsonl_line(path: Path, obj: dict) -> None:
    """Atomically append one JSON line (O_APPEND single write)."""
    ensure_dir(path.parent)
    line = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
    data = line.encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = os.open(str(path), flags, 0o644)
    try:
        # Single write syscall for the whole line under O_APPEND is atomic up to PIPE_BUF
        # on POSIX for regular files when size is reasonable; flock for extra safety.
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError:
            pass
        os.write(fd, data)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def with_state_lock(session_dir: Path, fn):
    """Run fn(state_dict) -> new_state under exclusive lock; atomically save."""
    ensure_dir(session_dir)
    lock_path = session_dir / ".state.lock"
    state_path = session_dir / ".state.json"
    lock_fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        state: dict = {}
        if state_path.is_file():
            try:
                with open(state_path, "r", encoding="utf-8") as f:
                    state = json.load(f) or {}
            except Exception:
                state = {}
        new_state = fn(state)
        if new_state is not None:
            atomic_write_json(state_path, new_state)
        return new_state
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def first_present(d: dict, *keys: str, default=None):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def dig(d: Any, *paths: Tuple[str, ...], default=None):
    """Try several key paths; each path is a tuple of nested keys."""
    for path in paths:
        cur = d
        ok = True
        for k in path:
            if not isinstance(cur, dict) or k not in cur:
                ok = False
                break
            cur = cur[k]
        if ok and cur is not None:
            return cur
    return default


def safe_session_id(raw: Optional[str]) -> str:
    sid = (raw or "").strip() or os.environ.get("GROK_SESSION_ID") or ""
    if not sid:
        sid = "sess-%d" % int(time.time())
    # filesystem-safe
    out = []
    for ch in sid:
        if ch.isalnum() or ch in ("-", "_", "."):
            out.append(ch)
        else:
            out.append("_")
    s = "".join(out)[:128]
    return s or "sess-unknown"


def git_rev(cwd: Optional[str]) -> Optional[str]:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=cwd or None,
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if r.returncode == 0:
            return r.stdout.strip() or None
    except Exception:
        pass
    return None


def list_sessions(traces_root: Path) -> List[Path]:
    if not traces_root.is_dir():
        return []
    sessions = []
    for p in traces_root.iterdir():
        if p.is_dir() and (p / "events.jsonl").exists() or (p / "manifest.json").exists():
            sessions.append(p)
        elif p.is_dir() and not p.name.startswith("."):
            sessions.append(p)
    sessions.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    return sessions


def resolve_session(traces_root: Path, session: Optional[str]) -> Optional[Path]:
    if not session or session in ("latest", "last"):
        ss = list_sessions(traces_root)
        return ss[0] if ss else None
    direct = traces_root / session
    if direct.is_dir():
        return direct
    # prefix match
    for p in list_sessions(traces_root):
        if p.name.startswith(session):
            return p
    return None


def read_events(session_dir: Path) -> List[dict]:
    path = session_dir / "events.jsonl"
    events: List[dict] = []
    if not path.is_file():
        # also read rotated parts
        parts = sorted(session_dir.glob("events.jsonl.*"))
        for part in parts:
            _read_jsonl(part, events)
        return events
    # rotated first then current
    for part in sorted(session_dir.glob("events.jsonl.*")):
        _read_jsonl(part, events)
    _read_jsonl(path, events)
    return events


def _read_jsonl(path: Path, events: List[dict]) -> None:
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        pass


def tool_allowed(cfg: Dict[str, Any], tool: str) -> bool:
    tools = cfg.get("tools") or {}
    allow = tools.get("allow") or []
    deny = tools.get("deny") or []
    if deny and tool in deny:
        return False
    # also support simple globs via prefix*
    for d in deny:
        if isinstance(d, str) and d.endswith("*") and tool.startswith(d[:-1]):
            return False
    if allow:
        for a in allow:
            if a == tool:
                return True
            if isinstance(a, str) and a.endswith("*") and tool.startswith(a[:-1]):
                return True
        return False
    return True
