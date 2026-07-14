#!/usr/bin/env python3
"""tracecapture hot-path recorder.

Reads hook JSON from stdin, maps event type, redacts, appends one JSONL line,
updates per-session state atomically. Always exits 0 (never blocks the app).

Usage: record.py <event_kind>
  event_kind: session_start | user_prompt | pre_tool | post_tool |
              post_tool_failure | stop | session_end | auto
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

# Ensure scripts/ is on path
_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import tc_lib as lib  # noqa: E402
from redact import process_payload  # noqa: E402


def _read_stdin() -> Any:
    try:
        raw = sys.stdin.read()
    except Exception:
        return {}
    if not raw or not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {"_raw": raw[:2048]}


def _event_kind_from_payload(payload: dict, forced: str) -> str:
    if forced and forced != "auto":
        return forced
    name = lib.first_present(
        payload,
        "hookEventName",
        "hook_event_name",
        "event",
        "type",
        default=os.environ.get("GROK_HOOK_EVENT", ""),
    )
    n = str(name or "").lower().replace("-", "_")
    mapping = {
        "session_start": "session_start",
        "sessionstart": "session_start",
        "user_prompt_submit": "user_prompt",
        "userpromptsubmit": "user_prompt",
        "pre_tool_use": "pre_tool",
        "pretooluse": "pre_tool",
        "post_tool_use": "post_tool",
        "posttooluse": "post_tool",
        "post_tool_use_failure": "post_tool_failure",
        "posttoolusefailure": "post_tool_failure",
        "stop": "stop",
        "stop_failure": "stop",
        "stopfailure": "stop",
        "session_end": "session_end",
        "sessionend": "session_end",
    }
    return mapping.get(n, n or "unknown")


def _extract_common(payload: dict) -> Dict[str, Any]:
    sid = lib.first_present(
        payload,
        "sessionId",
        "session_id",
        default=os.environ.get("GROK_SESSION_ID"),
    )
    cwd = lib.first_present(
        payload,
        "cwd",
        "workspaceRoot",
        "workspace_root",
        default=os.environ.get("GROK_WORKSPACE_ROOT")
        or os.environ.get("CLAUDE_PROJECT_DIR")
        or os.getcwd(),
    )
    model = lib.first_present(
        payload,
        "model",
        "modelName",
        "model_name",
        "agentModel",
    )
    # nested model
    if model is None and isinstance(payload.get("session"), dict):
        model = payload["session"].get("model")
    ts = lib.first_present(payload, "timestamp", "ts", "time", default=lib.iso_now())
    return {
        "session_id": lib.safe_session_id(str(sid) if sid else None),
        "cwd": cwd,
        "model": model,
        "ts": ts if isinstance(ts, str) else lib.iso_now(),
    }


def _extract_tool(payload: dict) -> Dict[str, Any]:
    tool = lib.first_present(payload, "toolName", "tool_name", "tool", default="")
    tool_input = lib.first_present(
        payload, "toolInput", "tool_input", "input", "arguments", "args", default=None
    )
    tool_use_id = lib.first_present(
        payload,
        "toolUseId",
        "tool_use_id",
        "toolCallId",
        "tool_call_id",
        "call_id",
        "id",
        default=None,
    )
    truncated = lib.first_present(
        payload, "toolInputTruncated", "tool_input_truncated", default=None
    )
    # Results — Grok docs document PreToolUse fields clearly; PostToolUse result
    # field names are not fully specified. Probe common aliases honestly.
    result = lib.first_present(
        payload,
        "toolResponse",
        "tool_response",
        "toolResult",
        "tool_result",
        "result",
        "output",
        "response",
        "content",
        default=None,
    )
    error = lib.first_present(
        payload, "error", "errorMessage", "error_message", "message", default=None
    )
    # Avoid treating the whole payload message as tool error when it's something else
    if error is not None and result is None:
        # keep error only if it looks like a failure field was intentional
        if "error" not in payload and "errorMessage" not in payload and "error_message" not in payload:
            # only take 'message' if no other signal
            if "message" in payload and lib.first_present(payload, "hookEventName", "hook_event_name", default=""):
                pass
    duration = lib.first_present(
        payload, "duration_ms", "durationMs", "duration", "elapsed_ms", default=None
    )
    if isinstance(duration, float):
        duration = int(duration)
    # status / exit
    exit_code = lib.first_present(payload, "exitCode", "exit_code", "exit", "status_code", default=None)
    ok = lib.first_present(payload, "ok", "success", default=None)
    return {
        "tool": str(tool) if tool else "",
        "tool_input": tool_input,
        "tool_use_id": str(tool_use_id) if tool_use_id else None,
        "tool_input_truncated": truncated,
        "result": result,
        "error": error if ("error" in payload or "errorMessage" in payload or "error_message" in payload) else None,
        "duration_ms": duration,
        "exit": exit_code,
        "ok": ok,
    }


def _extract_prompt(payload: dict) -> Optional[str]:
    p = lib.first_present(
        payload,
        "prompt",
        "user_prompt",
        "userPrompt",
        "text",
        "content",
        "message",
        default=None,
    )
    if p is None:
        return None
    if isinstance(p, (dict, list)):
        try:
            return json.dumps(p, ensure_ascii=False)
        except Exception:
            return str(p)
    return str(p)


def _extract_assistant(payload: dict) -> Optional[str]:
    a = lib.first_present(
        payload,
        "last_assistant_message",
        "lastAssistantMessage",
        "assistant_message",
        "assistantMessage",
        "response",
        "final_response",
        "finalResponse",
        "text",
        "content",
        "message",
        default=None,
    )
    if a is None:
        # sometimes nested
        a = lib.dig(
            payload,
            ("transcript", "assistant"),
            ("output", "text"),
            default=None,
        )
    if a is None:
        return None
    if isinstance(a, (dict, list)):
        try:
            return json.dumps(a, ensure_ascii=False)
        except Exception:
            return str(a)
    return str(a)


def _scrub(cfg: dict, value: Any) -> Any:
    if value is None:
        return None
    redact_cfg = cfg.get("redact") or {}
    return process_payload(
        value,
        max_bytes=int(cfg.get("max_payload_bytes") or 4096),
        extra_patterns=redact_cfg.get("extra_patterns") or [],
        extra_fields=redact_cfg.get("extra_fields") or [],
    )


def _base_event(common: dict, turn: int, seq: int, etype: str) -> dict:
    ev = {
        "ts": common["ts"] if common.get("ts") else lib.iso_now(),
        "session_id": common["session_id"],
        "turn": turn,
        "seq": seq,
        "type": etype,
    }
    if common.get("cwd"):
        ev["cwd"] = common["cwd"]
    if common.get("model"):
        ev["model"] = common["model"]
    return ev


def _maybe_rotate(session_dir: Path, cfg: dict) -> None:
    try:
        from rotate import maybe_rotate_session  # type: ignore

        maybe_rotate_session(session_dir, int(cfg.get("rotate_bytes") or 10485760))
    except Exception:
        # inline minimal rotation
        try:
            events = session_dir / "events.jsonl"
            max_b = int(cfg.get("rotate_bytes") or 10485760)
            if events.is_file() and events.stat().st_size >= max_b:
                ts = time.strftime("%Y%m%d%H%M%S")
                dest = session_dir / ("events.jsonl.%s" % ts)
                os.replace(str(events), str(dest))
        except Exception:
            pass


def handle(kind: str, payload: dict) -> None:
    common = _extract_common(payload if isinstance(payload, dict) else {})
    cwd = common.get("cwd")
    cfg = lib.load_config(str(cwd) if cwd else None)

    if not cfg.get("enabled", True):
        return

    traces_root, used_fallback = lib.resolve_storage_dir(cfg)
    try:
        lib.ensure_dir(traces_root)
    except Exception:
        return  # unwritable — fail open, drop event

    if used_fallback:
        try:
            note = lib.plugin_data() / ".using_fallback_storage"
            lib.ensure_dir(note.parent)
            if not note.exists():
                note.write_text(
                    "GROK_PLUGIN_DATA unset; using ~/.grok/tracecapture/traces\n",
                    encoding="utf-8",
                )
        except Exception:
            pass

    session_id = common["session_id"]
    session_dir = traces_root / session_id
    try:
        lib.ensure_dir(session_dir)
    except Exception:
        return

    level = str(cfg.get("capture_level") or "args").lower()
    if level not in ("metadata", "args", "full"):
        level = "args"

    # --- session_start ---
    if kind == "session_start":
        git = lib.git_rev(str(cwd) if cwd else None)
        common_model = common.get("model")
        manifest = {
            "session_id": session_id,
            "started_at": lib.iso_now(),
            "cwd": cwd,
            "model": common_model,
            "git_rev": git,
            "plugin_version": "1.0.0",
            "capture_level": level,
            "hook_event": lib.first_present(payload, "hookEventName", "hook_event_name"),
            "source": lib.first_present(payload, "source", "reason"),
            "env": {
                "grok_session_id": os.environ.get("GROK_SESSION_ID"),
                "has_plugin_data": bool(
                    os.environ.get("GROK_PLUGIN_DATA") or os.environ.get("CLAUDE_PLUGIN_DATA")
                ),
            },
        }
        # strip Nones
        manifest = {k: v for k, v in manifest.items() if v is not None}
        try:
            lib.atomic_write_json(session_dir / "manifest.json", manifest)
        except Exception:
            pass

        def init_state(st: dict) -> dict:
            st = dict(st or {})
            st.setdefault("session_id", session_id)
            st.setdefault("turn", 0)
            st.setdefault("seq", 0)
            st.setdefault("open_calls", {})
            if git:
                st["git_rev"] = git
            if cwd:
                st["cwd"] = cwd
            if common_model:
                st["model"] = common_model
            st["started_at"] = st.get("started_at") or lib.iso_now()
            return st

        try:
            lib.with_state_lock(session_dir, init_state)
        except Exception:
            pass

        # opportunistic rotate/prune (never block long)
        try:
            from rotate import prune_sessions  # type: ignore

            prune_sessions(traces_root, int(cfg.get("retention_days") or 14))
        except Exception:
            pass
        return

    # --- user_prompt ---
    if kind == "user_prompt":
        prompt_text = _extract_prompt(payload)

        def bump(st: dict) -> dict:
            st = dict(st or {})
            st["turn"] = int(st.get("turn") or 0) + 1
            st["seq"] = 0
            st["open_calls"] = {}
            st["last_prompt_ts"] = lib.iso_now()
            if common.get("model"):
                st["model"] = common["model"]
            if cwd:
                st["cwd"] = cwd
            return st

        try:
            state = lib.with_state_lock(session_dir, bump) or {}
        except Exception:
            state = {"turn": 1, "seq": 0}

        turn = int(state.get("turn") or 1)
        ev = _base_event(common, turn, 0, "prompt")
        if level != "metadata" and prompt_text is not None:
            ev["prompt"] = _scrub(cfg, prompt_text)
        elif prompt_text is not None:
            ev["prompt_bytes"] = len(prompt_text.encode("utf-8", errors="replace"))
        if state.get("git_rev"):
            ev["git_rev"] = state["git_rev"]
        try:
            lib.append_jsonl_line(session_dir / "events.jsonl", ev)
            _maybe_rotate(session_dir, cfg)
        except Exception:
            pass
        return

    # --- pre_tool ---
    if kind == "pre_tool":
        tinfo = _extract_tool(payload)
        tool = tinfo["tool"] or "unknown"
        if not lib.tool_allowed(cfg, tool):
            return

        call_id_from_payload = tinfo["tool_use_id"]

        def bump(st: dict) -> dict:
            st = dict(st or {})
            st.setdefault("turn", 1 if st.get("turn") else 1)
            if not st.get("turn"):
                st["turn"] = 1
            st["seq"] = int(st.get("seq") or 0) + 1
            turn = int(st["turn"])
            seq = int(st["seq"])
            cid = call_id_from_payload or ("%d:%d" % (turn, seq))
            open_calls = dict(st.get("open_calls") or {})
            open_calls[cid] = {
                "tool": tool,
                "ts": lib.iso_now(),
                "seq": seq,
                "turn": turn,
                "t0": time.time(),
            }
            # bound open_calls size
            if len(open_calls) > 200:
                # drop oldest
                items = sorted(open_calls.items(), key=lambda kv: kv[1].get("t0") or 0)
                open_calls = dict(items[-100:])
            st["open_calls"] = open_calls
            st["_last_call_id"] = cid
            return st

        try:
            state = lib.with_state_lock(session_dir, bump) or {}
        except Exception:
            state = {"turn": 1, "seq": 1, "_last_call_id": call_id_from_payload or "1:1"}

        turn = int(state.get("turn") or 1)
        seq = int(state.get("seq") or 1)
        call_id = state.get("_last_call_id") or call_id_from_payload or ("%d:%d" % (turn, seq))

        ev = _base_event(common, turn, seq, "tool_call")
        ev["tool"] = tool
        ev["call_id"] = call_id
        if level in ("args", "full") and tinfo["tool_input"] is not None:
            ev["args"] = _scrub(cfg, tinfo["tool_input"])
        if tinfo.get("tool_input_truncated") is not None:
            ev["tool_input_truncated"] = tinfo["tool_input_truncated"]
        if state.get("git_rev"):
            ev["git_rev"] = state["git_rev"]
        try:
            lib.append_jsonl_line(session_dir / "events.jsonl", ev)
            _maybe_rotate(session_dir, cfg)
        except Exception:
            pass
        return

    # --- post_tool / post_tool_failure ---
    if kind in ("post_tool", "post_tool_failure"):
        tinfo = _extract_tool(payload)
        tool = tinfo["tool"] or "unknown"
        if not lib.tool_allowed(cfg, tool):
            return

        call_id_from_payload = tinfo["tool_use_id"]
        is_failure = kind == "post_tool_failure"

        matched: Dict[str, Any] = {}

        def resolve(st: dict) -> dict:
            nonlocal matched
            st = dict(st or {})
            open_calls = dict(st.get("open_calls") or {})
            cid = call_id_from_payload
            if cid and cid in open_calls:
                matched = dict(open_calls.pop(cid))
                matched["call_id"] = cid
            else:
                # fallback: nearest open call of same tool (most recent)
                candidates = [
                    (k, v)
                    for k, v in open_calls.items()
                    if (v.get("tool") or "") == tool
                ]
                if not candidates and open_calls:
                    # last resort: most recent any
                    candidates = list(open_calls.items())
                if candidates:
                    candidates.sort(key=lambda kv: kv[1].get("t0") or 0, reverse=True)
                    cid, info = candidates[0]
                    matched = dict(info)
                    matched["call_id"] = cid
                    open_calls.pop(cid, None)
                else:
                    # no open call — still emit with synthetic id
                    turn = int(st.get("turn") or 1)
                    seq = int(st.get("seq") or 0)
                    cid = call_id_from_payload or ("%d:%d" % (turn, max(seq, 1)))
                    matched = {
                        "call_id": cid,
                        "tool": tool,
                        "turn": turn,
                        "seq": seq,
                        "t0": None,
                    }
            st["open_calls"] = open_calls
            return st

        try:
            state = lib.with_state_lock(session_dir, resolve) or {}
        except Exception:
            state = {"turn": 1, "seq": 0}
            matched = {
                "call_id": call_id_from_payload or "1:1",
                "tool": tool,
                "turn": 1,
                "seq": 0,
                "t0": None,
            }

        turn = int(matched.get("turn") or state.get("turn") or 1)
        seq = int(matched.get("seq") or state.get("seq") or 0)
        call_id = matched.get("call_id") or call_id_from_payload or ("%d:%d" % (turn, seq))

        duration_ms = tinfo.get("duration_ms")
        if duration_ms is None and matched.get("t0") is not None:
            try:
                duration_ms = int((time.time() - float(matched["t0"])) * 1000)
            except Exception:
                duration_ms = None

        record_results = bool(cfg.get("record_results", True))
        etype = "tool_result" if not is_failure else "error"
        ev = _base_event(common, turn, seq, etype)
        ev["tool"] = tool
        ev["call_id"] = call_id
        if duration_ms is not None:
            ev["duration_ms"] = duration_ms

        result_obj: Dict[str, Any] = {}
        ok = tinfo.get("ok")
        if ok is None:
            ok = not is_failure
        result_obj["ok"] = bool(ok)
        if tinfo.get("exit") is not None:
            result_obj["exit"] = tinfo["exit"]
        if is_failure:
            result_obj["ok"] = False

        if level == "full" and record_results:
            if tinfo.get("result") is not None:
                result_obj["content"] = _scrub(cfg, tinfo["result"])
            elif tinfo.get("error") is not None:
                result_obj["content"] = _scrub(cfg, tinfo["error"])
            else:
                # Honest: Grok may not pass tool results to PostToolUse.
                result_obj["content_present"] = False
        elif level == "args":
            # timings + ok, no body
            result_obj["content_present"] = tinfo.get("result") is not None or tinfo.get("error") is not None
        # metadata: no result body

        if level in ("args", "full") or is_failure:
            ev["result"] = result_obj
        elif level == "metadata":
            ev["result"] = {"ok": result_obj["ok"]}
            if duration_ms is not None:
                ev["duration_ms"] = duration_ms

        if is_failure and tinfo.get("error") is not None and level != "metadata":
            ev.setdefault("result", {})["error"] = _scrub(cfg, tinfo["error"])

        if state.get("git_rev"):
            ev["git_rev"] = state["git_rev"]

        try:
            lib.append_jsonl_line(session_dir / "events.jsonl", ev)
            _maybe_rotate(session_dir, cfg)
        except Exception:
            pass
        return

    # --- stop ---
    if kind == "stop":
        assistant = _extract_assistant(payload)
        reason = lib.first_present(payload, "reason", "stop_reason", "stopReason", default=None)

        def read_st(st: dict) -> dict:
            return dict(st or {})

        try:
            state = lib.with_state_lock(session_dir, read_st) or {}
        except Exception:
            state = {"turn": 1, "seq": 0}

        turn = int(state.get("turn") or 1)
        seq = int(state.get("seq") or 0)
        ev = _base_event(common, turn, seq, "assistant")
        if reason is not None:
            ev["reason"] = reason
        if level != "metadata" and assistant is not None:
            ev["text"] = _scrub(cfg, assistant)
        elif assistant is not None:
            ev["text_bytes"] = len(assistant.encode("utf-8", errors="replace"))
        # also emit turn_end marker as same event type field alt
        ev["turn_end"] = True
        if state.get("git_rev"):
            ev["git_rev"] = state["git_rev"]
        try:
            lib.append_jsonl_line(session_dir / "events.jsonl", ev)
            _maybe_rotate(session_dir, cfg)
        except Exception:
            pass
        return

    # --- session_end ---
    if kind == "session_end":
        def close(st: dict) -> dict:
            st = dict(st or {})
            st["ended_at"] = lib.iso_now()
            st["open_calls"] = {}
            return st

        try:
            state = lib.with_state_lock(session_dir, close) or {}
        except Exception:
            state = {}

        # update manifest
        man_path = session_dir / "manifest.json"
        try:
            man = {}
            if man_path.is_file():
                with open(man_path, "r", encoding="utf-8") as f:
                    man = json.load(f) or {}
            man["ended_at"] = lib.iso_now()
            man["session_id"] = session_id
            lib.atomic_write_json(man_path, man)
        except Exception:
            pass

        turn = int(state.get("turn") or 0)
        seq = int(state.get("seq") or 0)
        ev = _base_event(common, turn, seq, "session_end")
        try:
            lib.append_jsonl_line(session_dir / "events.jsonl", ev)
        except Exception:
            pass
        # prune on end
        try:
            from rotate import prune_sessions  # type: ignore

            prune_sessions(traces_root, int(cfg.get("retention_days") or 14))
        except Exception:
            pass
        return

    # unknown kind — best-effort raw note
    try:
        ev = {
            "ts": lib.iso_now(),
            "session_id": session_id,
            "type": "unknown",
            "kind": kind,
        }
        lib.append_jsonl_line(session_dir / "events.jsonl", ev)
    except Exception:
        pass


def main(argv) -> int:
    kind_arg = argv[0] if argv else "auto"
    payload = _read_stdin()
    if not isinstance(payload, dict):
        payload = {"_raw": payload}
    kind = _event_kind_from_payload(payload, kind_arg)
    try:
        handle(kind, payload)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit as e:
        # force 0
        code = e.code if isinstance(e.code, int) else 0
        raise SystemExit(0 if code is None else 0)
    except Exception:
        raise SystemExit(0)
