#!/usr/bin/env python3
"""tracecapture hot-path recorder.

Reads hook JSON from stdin, maps event type, redacts, appends one JSONL line,
updates per-session state atomically. Always exits 0 (never blocks the app).

Usage: record.py <event_kind>
  event_kind: session_start | user_prompt | pre_tool | post_tool |
              post_tool_failure | subagent_start | subagent_stop |
              stop | session_end | auto
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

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
        "subagent_start": "subagent_start",
        "subagentstart": "subagent_start",
        "subagent_stop": "subagent_stop",
        "subagentstop": "subagent_stop",
        "subagent_end": "subagent_stop",
        "subagentend": "subagent_stop",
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


def _extract_agent_context(payload: dict) -> Dict[str, Any]:
    """Best-effort agent/subagent identity from hook stdin + env.

    Grok documents SubagentStart/Stop events but does not fully publish the
    payload schema. Probe common aliases (Grok + Claude/Cursor-style).
    """
    if not isinstance(payload, dict):
        return {}

    nested = {}
    for key in ("agent", "subagent", "task", "child"):
        v = payload.get(key)
        if isinstance(v, dict):
            nested.update(v)

    agent_id = lib.first_present(
        payload,
        "subagentId",
        "subagent_id",
        "agentId",
        "agent_id",
        "taskId",
        "task_id",
        "childSessionId",
        "child_session_id",
        default=None,
    )
    if agent_id is None:
        agent_id = lib.first_present(
            nested,
            "id",
            "subagentId",
            "subagent_id",
            "agentId",
            "agent_id",
            "taskId",
            "task_id",
            default=None,
        )
    if agent_id is None:
        agent_id = os.environ.get("GROK_SUBAGENT_ID") or os.environ.get("GROK_AGENT_ID")

    agent_type = lib.first_present(
        payload,
        "subagentType",
        "subagent_type",
        "agentType",
        "agent_type",
        "agentName",
        "agent_name",
        "role",
        default=None,
    )
    if agent_type is None:
        agent_type = lib.first_present(
            nested,
            "type",
            "subagentType",
            "subagent_type",
            "name",
            "role",
            default=None,
        )

    parent_sid = lib.first_present(
        payload,
        "parentSessionId",
        "parent_session_id",
        "parentId",
        "parent_id",
        default=None,
    )
    if parent_sid is None and isinstance(payload.get("parent"), dict):
        parent_sid = lib.first_present(
            payload["parent"], "sessionId", "session_id", "id", default=None
        )

    description = lib.first_present(
        payload,
        "description",
        "prompt",
        "task",
        "summary",
        default=None,
    )
    if description is None:
        description = lib.first_present(nested, "description", "prompt", "summary", default=None)

    status = lib.first_present(
        payload, "status", "result", "outcome", "stopReason", "stop_reason", default=None
    )
    duration = lib.first_present(
        payload, "duration_ms", "durationMs", "duration", "elapsed_ms", default=None
    )
    if isinstance(duration, float):
        duration = int(duration)

    out: Dict[str, Any] = {}
    if agent_id is not None and str(agent_id).strip():
        out["agent_id"] = str(agent_id).strip()
    if agent_type is not None and str(agent_type).strip():
        out["agent_type"] = str(agent_type).strip()
    if parent_sid is not None and str(parent_sid).strip():
        out["parent_session_id"] = lib.safe_session_id(str(parent_sid))
    if description is not None:
        # keep short; full prompt may be huge
        if isinstance(description, str) and len(description) > 240:
            out["description"] = description[:239] + "…"
        else:
            out["description"] = description
    if status is not None:
        out["status"] = status
    if duration is not None:
        out["duration_ms"] = duration
    return out


_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def _agent_id_from_spawn_result(result: Any) -> Optional[str]:
    """Pull a subagent_id out of spawn_subagent PostToolUse result text/json."""
    if result is None:
        return None
    if isinstance(result, dict):
        for k in ("subagent_id", "subagentId", "task_id", "taskId", "id", "agent_id"):
            if result.get(k):
                return str(result[k])
        # nested
        for v in result.values():
            found = _agent_id_from_spawn_result(v)
            if found:
                return found
        try:
            result = json.dumps(result)
        except Exception:
            result = str(result)
    text = str(result)
    # prefer explicit key patterns
    m = re.search(
        r"(?:subagent_id|task_id|agent_id)[\"'\s:=]+([0-9a-fA-F-]{36})",
        text,
        re.I,
    )
    if m:
        return m.group(1)
    m = _UUID_RE.search(text)
    return m.group(0) if m else None


def _attach_agent_fields(ev: dict, agent: dict) -> None:
    for k in ("agent_id", "agent_type", "parent_session_id"):
        if agent.get(k) is not None:
            ev[k] = agent[k]


def _task_ids_from_tool_input(tool: str, tool_input: Any) -> List[str]:
    """Parent-side task ids for poll/kill tools (background subagents)."""
    if not isinstance(tool_input, dict):
        return []
    ids: List[str] = []
    if tool in ("kill_command_or_subagent", "KillShell", "kill_shell"):
        for k in ("task_id", "taskId", "subagent_id", "subagentId", "id"):
            if tool_input.get(k):
                ids.append(str(tool_input[k]))
                break
    elif tool in (
        "get_command_or_subagent_output",
        "TaskOutput",
        "task_output",
        "Await",
    ):
        raw = tool_input.get("task_ids") or tool_input.get("taskIds")
        if raw is None:
            raw = tool_input.get("task_id") or tool_input.get("taskId")
        if isinstance(raw, (list, tuple)):
            ids.extend(str(x) for x in raw if x is not None)
        elif raw is not None:
            ids.append(str(raw))
    return ids


def _emit_subagent_stop_for_ids(
    session_dir: Path,
    common: dict,
    cfg: dict,
    agent_ids: List[str],
    *,
    status: str,
    end_t0: Optional[float] = None,
    duration_hint_ms: Optional[int] = None,
) -> None:
    """Close open subagents and append subagent_stop events (fail-open)."""
    if not agent_ids:
        return
    end_t0 = end_t0 if end_t0 is not None else time.time()
    _ = cfg  # reserved for future capture_level gating

    for aid in agent_ids:
        matched_sa: Dict[str, Any] = {}

        def close_one(st: dict, _aid: str = aid) -> dict:
            nonlocal matched_sa
            st = dict(st or {})
            open_sa = dict(st.get("open_subagents") or {})
            if _aid in open_sa:
                matched_sa = dict(open_sa.pop(_aid))
            st["open_subagents"] = open_sa
            if matched_sa:
                st["subagent_stops"] = int(st.get("subagent_stops") or 0) + 1
            return st

        try:
            state = lib.with_state_lock(session_dir, close_one) or {}
        except Exception:
            state = {}
            matched_sa = {}

        if not matched_sa and not aid:
            continue
        # Only emit if we had it open (avoid duplicate stops for re-polls)
        if not matched_sa:
            continue

        duration_ms = duration_hint_ms
        if duration_ms is None and matched_sa.get("t0") is not None:
            try:
                duration_ms = int((end_t0 - float(matched_sa["t0"])) * 1000)
            except Exception:
                duration_ms = None

        turn = int(matched_sa.get("turn") or state.get("turn") or 1)
        seq = int(matched_sa.get("seq") or state.get("seq") or 0)
        ev = _base_event(common, turn, seq, "subagent_stop")
        ev["agent_id"] = aid
        if matched_sa.get("agent_type"):
            ev["agent_type"] = matched_sa["agent_type"]
        if duration_ms is not None:
            ev["duration_ms"] = max(0, int(duration_ms))
        ev["status"] = status
        ev["inferred"] = True
        ev["inferred_from"] = "parent_tool"
        if state.get("git_rev"):
            ev["git_rev"] = state["git_rev"]
        try:
            lib.append_jsonl_line(session_dir / "events.jsonl", ev)
            _maybe_rotate(session_dir, cfg)
        except Exception:
            pass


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
            "plugin_version": "1.1.0",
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

    # --- subagent_start ---
    if kind == "subagent_start":
        agent = _extract_agent_context(payload)
        agent_id = agent.get("agent_id") or ("anon-%d" % int(time.time() * 1000))

        def bump(st: dict) -> dict:
            st = dict(st or {})
            st.setdefault("turn", 1)
            if not st.get("turn"):
                st["turn"] = 1
            st["seq"] = int(st.get("seq") or 0) + 1
            open_sa = dict(st.get("open_subagents") or {})
            open_sa[agent_id] = {
                "agent_id": agent_id,
                "agent_type": agent.get("agent_type"),
                "description": agent.get("description"),
                "t0": time.time(),
                "ts": lib.iso_now(),
                "turn": int(st["turn"]),
                "seq": int(st["seq"]),
            }
            if len(open_sa) > 100:
                items = sorted(open_sa.items(), key=lambda kv: kv[1].get("t0") or 0)
                open_sa = dict(items[-50:])
            st["open_subagents"] = open_sa
            st["subagent_starts"] = int(st.get("subagent_starts") or 0) + 1
            return st

        try:
            state = lib.with_state_lock(session_dir, bump) or {}
        except Exception:
            state = {"turn": 1, "seq": 1}

        turn = int(state.get("turn") or 1)
        seq = int(state.get("seq") or 1)
        ev = _base_event(common, turn, seq, "subagent_start")
        _attach_agent_fields(ev, agent)
        ev["agent_id"] = agent_id
        if agent.get("description") is not None and level != "metadata":
            ev["description"] = _scrub(cfg, agent["description"])
        if state.get("git_rev"):
            ev["git_rev"] = state["git_rev"]
        try:
            lib.append_jsonl_line(session_dir / "events.jsonl", ev)
            _maybe_rotate(session_dir, cfg)
        except Exception:
            pass
        return

    # --- subagent_stop ---
    if kind == "subagent_stop":
        agent = _extract_agent_context(payload)
        agent_id = agent.get("agent_id")
        matched_sa: Dict[str, Any] = {}

        def resolve(st: dict) -> dict:
            nonlocal matched_sa, agent_id
            st = dict(st or {})
            open_sa = dict(st.get("open_subagents") or {})
            if agent_id and agent_id in open_sa:
                matched_sa = dict(open_sa.pop(agent_id))
            elif open_sa:
                # most recent open subagent
                items = sorted(open_sa.items(), key=lambda kv: kv[1].get("t0") or 0, reverse=True)
                aid, info = items[0]
                matched_sa = dict(info)
                agent_id = aid
                open_sa.pop(aid, None)
            st["open_subagents"] = open_sa
            st["subagent_stops"] = int(st.get("subagent_stops") or 0) + 1
            return st

        try:
            state = lib.with_state_lock(session_dir, resolve) or {}
        except Exception:
            state = {"turn": 1, "seq": 0}

        if not agent_id:
            agent_id = matched_sa.get("agent_id") or "unknown"
        turn = int(matched_sa.get("turn") or state.get("turn") or 1)
        seq = int(matched_sa.get("seq") or state.get("seq") or 0)

        duration_ms = agent.get("duration_ms")
        if duration_ms is None and matched_sa.get("t0") is not None:
            try:
                duration_ms = int((time.time() - float(matched_sa["t0"])) * 1000)
            except Exception:
                duration_ms = None

        ev = _base_event(common, turn, seq, "subagent_stop")
        _attach_agent_fields(ev, agent)
        ev["agent_id"] = agent_id
        if not ev.get("agent_type") and matched_sa.get("agent_type"):
            ev["agent_type"] = matched_sa["agent_type"]
        if duration_ms is not None:
            ev["duration_ms"] = duration_ms
        if agent.get("status") is not None:
            ev["status"] = agent["status"]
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
        agent = _extract_agent_context(payload)
        # Infer agent_type from spawn_subagent args when present
        spawn_type = None
        spawn_desc = None
        if tool in ("spawn_subagent", "Task", "task") and isinstance(tinfo.get("tool_input"), dict):
            tin = tinfo["tool_input"]
            spawn_type = tin.get("subagent_type") or tin.get("subagentType") or tin.get("agent")
            spawn_desc = tin.get("description")
            if spawn_type and not agent.get("agent_type"):
                agent["agent_type"] = str(spawn_type)
            if spawn_desc and not agent.get("description"):
                agent["description"] = str(spawn_desc)[:240]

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
            entry: Dict[str, Any] = {
                "tool": tool,
                "ts": lib.iso_now(),
                "seq": seq,
                "turn": turn,
                "t0": time.time(),
                "agent_id": agent.get("agent_id"),
                "agent_type": agent.get("agent_type"),
            }
            # Parent poll/kill carry task ids used to close open subagents later
            if isinstance(tinfo.get("tool_input"), dict):
                tin = tinfo["tool_input"]
                tids = _task_ids_from_tool_input(tool, tin)
                if tids:
                    entry["task_ids"] = tids
                to = tin.get("timeout_ms") if isinstance(tin, dict) else None
                if to is None and isinstance(tin, dict):
                    to = tin.get("timeout")
                if isinstance(to, (int, float)):
                    entry["timeout_ms"] = int(to)
            open_calls[cid] = entry
            # bound open_calls size
            if len(open_calls) > 200:
                # drop oldest
                items = sorted(open_calls.items(), key=lambda kv: kv[1].get("t0") or 0)
                open_calls = dict(items[-100:])
            st["open_calls"] = open_calls
            st["_last_call_id"] = cid
            # Secondary signal: parent spawn counts (lifecycle hooks may also fire)
            if tool in ("spawn_subagent", "Task", "task"):
                st["spawn_subagent_calls"] = int(st.get("spawn_subagent_calls") or 0) + 1
            return st

        try:
            state = lib.with_state_lock(session_dir, bump) or {}
        except Exception:
            state = {"turn": 1, "seq": 1, "_last_call_id": call_id_from_payload or "1:1"}

        turn = int(state.get("turn") or 1)
        seq = int(state.get("seq") or 1)
        call_id = state.get("_last_call_id") or call_id_from_payload or ("%d:%d" % (turn, seq))

        # If a new poll omits a previously polled task_id, that subagent finished
        # (parent stopped waiting on it) — close it now even when SubagentStop is silent.
        try:
            if tool in (
                "get_command_or_subagent_output",
                "TaskOutput",
                "task_output",
                "Await",
            ):
                curr_ids = set(
                    _task_ids_from_tool_input(tool, tinfo.get("tool_input") or {})
                )
                prev_ids = set(state.get("last_poll_task_ids") or [])
                dropped = [i for i in prev_ids if i not in curr_ids]
                if dropped:
                    _emit_subagent_stop_for_ids(
                        session_dir,
                        common,
                        cfg,
                        dropped,
                        status="completed",
                    )

                def save_poll(st: dict) -> dict:
                    st = dict(st or {})
                    st["last_poll_task_ids"] = sorted(curr_ids)
                    return st

                try:
                    lib.with_state_lock(session_dir, save_poll)
                except Exception:
                    pass
        except Exception:
            pass

        ev = _base_event(common, turn, seq, "tool_call")
        ev["tool"] = tool
        ev["call_id"] = call_id
        _attach_agent_fields(ev, agent)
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
        agent = _extract_agent_context(payload)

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

        # Carry agent from pre_tool open_call if post payload lacks it
        if not agent.get("agent_id") and matched.get("agent_id"):
            agent["agent_id"] = matched["agent_id"]
        if not agent.get("agent_type") and matched.get("agent_type"):
            agent["agent_type"] = matched["agent_type"]

        # spawn_subagent result often embeds subagent_id — promote to agent_id
        if tool in ("spawn_subagent", "Task", "task") and not is_failure:
            sid_from_result = _agent_id_from_spawn_result(tinfo.get("result"))
            if sid_from_result and not agent.get("agent_id"):
                agent["agent_id"] = sid_from_result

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
        _attach_agent_fields(ev, agent)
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

        # Background subagents often never get SubagentStop. Infer completion from
        # parent poll/kill tools so duration + still_open stay accurate.
        try:
            task_ids = list(matched.get("task_ids") or [])
            if not task_ids and isinstance(tinfo.get("tool_input"), dict):
                task_ids = _task_ids_from_tool_input(tool, tinfo["tool_input"])
            # Also probe current payload input aliases
            if not task_ids:
                task_ids = _task_ids_from_tool_input(tool, payload.get("toolInput") or payload.get("tool_input") or {})

            if tool in ("kill_command_or_subagent", "KillShell", "kill_shell") and task_ids:
                _emit_subagent_stop_for_ids(
                    session_dir,
                    common,
                    cfg,
                    task_ids,
                    status="killed",
                )
            elif tool in (
                "get_command_or_subagent_output",
                "TaskOutput",
                "task_output",
                "Await",
            ) and task_ids and not is_failure:
                timeout_ms = matched.get("timeout_ms")
                # Early return vs timeout: duration << timeout ⇒ finished
                early = False
                if (
                    isinstance(timeout_ms, (int, float))
                    and isinstance(duration_ms, (int, float))
                    and float(timeout_ms) > 0
                ):
                    early = float(duration_ms) < float(timeout_ms) * 0.9
                if early:
                    _emit_subagent_stop_for_ids(
                        session_dir,
                        common,
                        cfg,
                        task_ids,
                        status="completed",
                    )
                # else: still waiting — leave open_subagents until kill/early poll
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
