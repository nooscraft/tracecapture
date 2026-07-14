#!/usr/bin/env python3
"""tracecapture CLI: inspect, report, export, init.

Usage:
  cli.py inspect [--session ID|latest] [--tail N] [--tool NAME] [--errors]
  cli.py report  [--session ID|latest] [--since DAYS] [--json PATH]
  cli.py export  [--session ID|latest] --to jsonl|toolfidelity [--out DIR]
  cli.py init    [--workspace PATH]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import tc_lib as lib  # noqa: E402


def _traces(cfg=None):
    cfg = cfg or lib.load_config(os.getcwd())
    root, fallback = lib.resolve_storage_dir(cfg)
    return root, fallback, cfg


def cmd_inspect(args) -> int:
    traces, fallback, cfg = _traces()
    sess = lib.resolve_session(traces, args.session)
    if sess is None:
        print("No sessions found under %s" % traces)
        if fallback:
            print("(using fallback storage; GROK_PLUGIN_DATA was unset)")
        return 0

    events = lib.read_events(sess)
    if args.tool:
        events = [e for e in events if e.get("tool") == args.tool]
    if args.errors:
        events = [
            e
            for e in events
            if e.get("type") == "error"
            or (isinstance(e.get("result"), dict) and e["result"].get("ok") is False)
        ]
    if args.tail and args.tail > 0:
        events = events[-args.tail :]

    man = {}
    mp = sess / "manifest.json"
    if mp.is_file():
        try:
            man = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            man = {}

    print("session: %s" % sess.name)
    print("path:    %s" % sess)
    if man:
        print(
            "manifest: started=%s model=%s cwd=%s git=%s"
            % (
                man.get("started_at"),
                man.get("model"),
                man.get("cwd"),
                man.get("git_rev"),
            )
        )
    print("events:  %d" % len(events))
    print("---")

    # Reconstruct timeline: group by turn
    by_turn: Dict[int, List[dict]] = defaultdict(list)
    no_turn: List[dict] = []
    for e in events:
        if "turn" in e:
            by_turn[int(e["turn"])].append(e)
        else:
            no_turn.append(e)

    def fmt_event(e: dict, indent: str = "  ") -> None:
        t = e.get("type", "?")
        ts = e.get("ts", "")
        if t == "prompt":
            prompt = e.get("prompt")
            if prompt is None and "prompt_bytes" in e:
                body = "<metadata only; %s bytes>" % e["prompt_bytes"]
            else:
                body = _short(prompt, 200)
            print("%s[%s] PROMPT  %s" % (indent, ts, body))
        elif t == "tool_call":
            args_s = ""
            if "args" in e:
                args_s = " args=" + _short(e.get("args"), 120)
            print(
                "%s[%s] CALL    %s  call_id=%s seq=%s%s"
                % (indent, ts, e.get("tool"), e.get("call_id"), e.get("seq"), args_s)
            )
        elif t in ("tool_result", "error"):
            res = e.get("result") or {}
            ok = res.get("ok")
            dur = e.get("duration_ms")
            content = res.get("content")
            extra = ""
            if content is not None:
                extra = " content=" + _short(content, 100)
            elif res.get("content_present") is False:
                extra = " content=<not in hook payload>"
            elif res.get("content_present") is True and content is None:
                extra = " content=<captured but omitted by capture_level>"
            if res.get("error"):
                extra += " error=" + _short(res.get("error"), 80)
            print(
                "%s[%s] %-7s %s  call_id=%s ok=%s duration_ms=%s%s"
                % (
                    indent,
                    ts,
                    "ERROR" if t == "error" or ok is False else "RESULT",
                    e.get("tool"),
                    e.get("call_id"),
                    ok,
                    dur,
                    extra,
                )
            )
        elif t == "assistant":
            text = e.get("text")
            if text is None and "text_bytes" in e:
                body = "<metadata only; %s bytes>" % e["text_bytes"]
            else:
                body = _short(text, 200)
            print("%s[%s] ASSIST  %s" % (indent, ts, body))
        elif t == "subagent_start":
            print(
                "%s[%s] SA_START agent_id=%s type=%s %s"
                % (
                    indent,
                    ts,
                    e.get("agent_id"),
                    e.get("agent_type"),
                    _short(e.get("description"), 80) if e.get("description") else "",
                )
            )
        elif t == "subagent_stop":
            print(
                "%s[%s] SA_STOP  agent_id=%s type=%s duration_ms=%s status=%s"
                % (
                    indent,
                    ts,
                    e.get("agent_id"),
                    e.get("agent_type"),
                    e.get("duration_ms"),
                    e.get("status"),
                )
            )
        elif t == "session_end":
            print("%s[%s] SESSION_END" % (indent, ts))
        else:
            print("%s[%s] %s  %s" % (indent, ts, t, _short(e, 120)))

    for turn in sorted(by_turn.keys()):
        print("\n== turn %d ==" % turn)
        # correlate call_id
        calls = {}
        for e in by_turn[turn]:
            if e.get("type") == "tool_call" and e.get("call_id"):
                calls[e["call_id"]] = e
        for e in by_turn[turn]:
            fmt_event(e)
            if e.get("type") in ("tool_result", "error") and e.get("call_id") in calls:
                # already sequential; correlation is by call_id print
                pass

    if no_turn:
        print("\n== unscoped ==")
        for e in no_turn:
            fmt_event(e)

    return 0


def _short(v: Any, n: int = 120) -> str:
    if v is None:
        return "∅"
    if not isinstance(v, str):
        try:
            s = json.dumps(v, ensure_ascii=False)
        except Exception:
            s = str(v)
    else:
        s = v
    s = s.replace("\n", "\\n")
    if len(s) > n:
        return s[: n - 1] + "…"
    return s


def _percentile(sorted_vals: List[float], p: float) -> Optional[float]:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    k = (len(sorted_vals) - 1) * p
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    if f == c:
        return float(sorted_vals[f])
    return float(sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f))


def _parse_ts(ts: Any) -> Optional[datetime]:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


def _ms_between(ts_a: Any, ts_b: Any) -> Optional[int]:
    da, db = _parse_ts(ts_a), _parse_ts(ts_b)
    if not da or not db:
        return None
    return max(0, int((db - da).total_seconds() * 1000))


def _task_ids_from_args(tool: str, args: Any) -> List[str]:
    if not isinstance(args, dict):
        return []
    ids: List[str] = []
    if tool in ("kill_command_or_subagent", "KillShell", "kill_shell"):
        for k in ("task_id", "taskId", "subagent_id", "subagentId", "id"):
            if args.get(k):
                ids.append(str(args[k]))
                break
    elif tool in (
        "get_command_or_subagent_output",
        "TaskOutput",
        "task_output",
        "Await",
    ):
        raw = args.get("task_ids") or args.get("taskIds")
        if raw is None:
            raw = args.get("task_id") or args.get("taskId")
        if isinstance(raw, (list, tuple)):
            ids.extend(str(x) for x in raw if x is not None)
        elif raw is not None:
            ids.append(str(raw))
    return ids


def synthesize_subagent_stops(events: List[dict]) -> List[dict]:
    """Infer subagent_stop when Grok never fires SubagentStop (common for background agents).

    Signals (parent session tools):
      - kill_command_or_subagent(task_id) → killed
      - get_command_or_subagent_output returning early vs timeout → completed
      - task_id dropped from a later poll set → completed at previous poll end
      - last poll for an id, then parent continues other work → completed at last poll end
    """
    starts: Dict[str, dict] = {}
    stopped: set = set()
    for e in events:
        t = e.get("type")
        aid = e.get("agent_id")
        if t == "subagent_start" and aid:
            starts[str(aid)] = e
        elif t == "tool_result" and e.get("tool") in ("spawn_subagent", "Task", "task") and aid:
            starts.setdefault(
                str(aid),
                {
                    "ts": e.get("ts"),
                    "agent_id": str(aid),
                    "agent_type": e.get("agent_type") or "unknown",
                    "type": "subagent_start",
                },
            )
        elif t == "subagent_stop" and aid:
            stopped.add(str(aid))

    calls_by_id: Dict[str, dict] = {}
    for e in events:
        if e.get("type") == "tool_call" and e.get("call_id"):
            calls_by_id[str(e["call_id"])] = e

    completions: Dict[str, dict] = {}  # agent_id -> {ts, status, source}
    poll_ends: List[tuple] = []  # (end_ts, set(ids), early)

    for e in events:
        if e.get("type") not in ("tool_result", "error"):
            continue
        tool = e.get("tool") or ""
        call = calls_by_id.get(str(e.get("call_id") or "")) or {}
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        tids = _task_ids_from_args(tool, args)

        if tool in ("kill_command_or_subagent", "KillShell", "kill_shell") and tids:
            for tid in tids:
                completions[tid] = {
                    "ts": e.get("ts"),
                    "status": "killed",
                    "source": "kill",
                }

        if tool in (
            "get_command_or_subagent_output",
            "TaskOutput",
            "task_output",
            "Await",
        ) and tids:
            timeout = args.get("timeout_ms")
            if timeout is None:
                timeout = args.get("timeout")
            dur = e.get("duration_ms")
            early = False
            if isinstance(timeout, (int, float)) and isinstance(dur, (int, float)) and timeout > 0:
                early = float(dur) < float(timeout) * 0.9
            poll_ends.append((e.get("ts"), set(tids), early))
            if early:
                for tid in tids:
                    completions.setdefault(
                        tid,
                        {
                            "ts": e.get("ts"),
                            "status": "completed",
                            "source": "poll_early",
                        },
                    )

    # Dropped from a subsequent poll set
    for i in range(len(poll_ends) - 1):
        ts_i, ids_i, _ = poll_ends[i]
        _ts_j, ids_j, _ = poll_ends[i + 1]
        for tid in ids_i - ids_j:
            completions.setdefault(
                tid,
                {"ts": ts_i, "status": "completed", "source": "dropped_from_poll"},
            )

    # Last poll for id, then parent kept working without that id
    last_ts_by_id: Dict[str, str] = {}
    for ts, ids, _early in poll_ends:
        if not ts:
            continue
        for tid in ids:
            last_ts_by_id[tid] = ts

    for tid, last_ts in last_ts_by_id.items():
        if tid in completions or tid in stopped:
            continue
        later_parent = False
        for e in events:
            ets = e.get("ts")
            if not ets or ets <= last_ts:
                continue
            if e.get("type") in ("tool_call", "assistant", "prompt", "session_end"):
                # ignore further polls that still include tid
                if e.get("type") == "tool_call" and e.get("tool") in (
                    "get_command_or_subagent_output",
                    "TaskOutput",
                    "task_output",
                    "Await",
                ):
                    args = e.get("args") if isinstance(e.get("args"), dict) else {}
                    if tid in _task_ids_from_args(e.get("tool") or "", args):
                        continue
                later_parent = True
                break
        if later_parent:
            completions[tid] = {
                "ts": last_ts,
                "status": "completed",
                "source": "last_poll_parent_continued",
            }

    synthetic: List[dict] = []
    for tid, comp in completions.items():
        if tid in stopped:
            continue
        start = starts.get(tid)
        if not start:
            continue
        dur = _ms_between(start.get("ts"), comp.get("ts"))
        synthetic.append(
            {
                "type": "subagent_stop",
                "ts": comp.get("ts"),
                "session_id": start.get("session_id"),
                "agent_id": tid,
                "agent_type": start.get("agent_type") or "unknown",
                "duration_ms": dur,
                "status": comp.get("status"),
                "inferred": True,
                "inferred_from": comp.get("source"),
            }
        )
    return synthetic


def cmd_report(args) -> int:
    traces, fallback, cfg = _traces()
    sessions: List[Path] = []
    if args.session:
        s = lib.resolve_session(traces, args.session)
        if s:
            sessions = [s]
    else:
        sessions = lib.list_sessions(traces)

    since = None
    if args.since is not None:
        since = datetime.now(timezone.utc) - timedelta(days=float(args.since))

    events: List[dict] = []
    for s in sessions:
        for e in lib.read_events(s):
            if since:
                ts = e.get("ts") or ""
                try:
                    # handle Z
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    if dt < since:
                        continue
                except Exception:
                    pass
            events.append(e)

    # Infer missing SubagentStop (background agents) for accurate times / still_open
    inferred_stops = synthesize_subagent_stops(events)
    if inferred_stops:
        events = list(events) + inferred_stops

    # aggregates
    tool_counts: Counter = Counter()
    tool_errors: Counter = Counter()
    tool_durations: Dict[str, List[float]] = defaultdict(list)
    arg_shapes: Dict[str, Counter] = defaultdict(Counter)
    turns_with_tools = set()
    turns_total = set()
    prompts = 0
    assistants = 0
    # subagents
    sa_starts = 0
    sa_stops = 0
    sa_inferred_stops = 0
    sa_durations: List[float] = []
    sa_by_type: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"starts": 0, "stops": 0, "durations_ms": []}
    )
    sa_open_ids: set = set()
    sa_seen_ids: set = set()
    tool_calls_by_agent: Counter = Counter()
    spawn_tool_calls = 0

    for e in events:
        t = e.get("type")
        turn_key = (e.get("session_id"), e.get("turn"))
        if t == "prompt":
            prompts += 1
            if e.get("turn") is not None:
                turns_total.add(turn_key)
        elif t == "assistant":
            assistants += 1
        elif t == "subagent_start":
            sa_starts += 1
            aid = e.get("agent_id") or "?"
            atype = e.get("agent_type") or "unknown"
            sa_seen_ids.add(aid)
            sa_open_ids.add(aid)
            sa_by_type[atype]["starts"] += 1
        elif t == "subagent_stop":
            sa_stops += 1
            if e.get("inferred"):
                sa_inferred_stops += 1
            aid = e.get("agent_id") or "?"
            atype = e.get("agent_type") or "unknown"
            sa_seen_ids.add(aid)
            sa_open_ids.discard(aid)
            sa_by_type[atype]["stops"] += 1
            dur = e.get("duration_ms")
            if isinstance(dur, (int, float)):
                sa_durations.append(float(dur))
                sa_by_type[atype]["durations_ms"].append(float(dur))
        elif t == "tool_call":
            tool = e.get("tool") or "?"
            tool_counts[tool] += 1
            if tool in ("spawn_subagent", "Task", "task"):
                spawn_tool_calls += 1
            agent_key = e.get("agent_id") or "main"
            tool_calls_by_agent[agent_key] += 1
            if e.get("turn") is not None:
                turns_with_tools.add(turn_key)
                turns_total.add(turn_key)
            call_args = e.get("args")
            if isinstance(call_args, dict):
                shape = ",".join(sorted(str(k) for k in call_args.keys()))
                arg_shapes[tool][shape or "<empty>"] += 1
            elif call_args is not None:
                arg_shapes[tool]["<non-object>"] += 1
            else:
                arg_shapes[tool]["<none>"] += 1
        elif t in ("tool_result", "error"):
            tool = e.get("tool") or "?"
            res = e.get("result") or {}
            ok = res.get("ok")
            if t == "error" or ok is False:
                tool_errors[tool] += 1
            dur = e.get("duration_ms")
            if isinstance(dur, (int, float)):
                tool_durations[tool].append(float(dur))

    turns_no_tools = len(turns_total - turns_with_tools) if turns_total else 0

    sa_durs_sorted = sorted(sa_durations)
    subagents_report: Dict[str, Any] = {
        "started": sa_starts,
        "stopped": sa_stops,
        "stopped_inferred": sa_inferred_stops,
        "unique_ids": len(sa_seen_ids),
        "still_open": len(sa_open_ids),
        "spawn_tool_calls": spawn_tool_calls,
        # Prefer lifecycle starts; fall back to parent spawn_subagent tool count
        "count": sa_starts if sa_starts else spawn_tool_calls,
        "duration_ms": {
            "count": len(sa_durs_sorted),
            "p50": _percentile(sa_durs_sorted, 0.50),
            "p95": _percentile(sa_durs_sorted, 0.95),
            "max": sa_durs_sorted[-1] if sa_durs_sorted else None,
            "sum": sum(sa_durs_sorted) if sa_durs_sorted else 0.0,
        },
        "by_type": {},
        "tool_calls_by_agent": dict(tool_calls_by_agent.most_common(20)),
        "inferred_stops": [
            {
                "agent_id": e.get("agent_id"),
                "agent_type": e.get("agent_type"),
                "duration_ms": e.get("duration_ms"),
                "status": e.get("status"),
                "inferred_from": e.get("inferred_from"),
                "ts": e.get("ts"),
            }
            for e in inferred_stops
        ],
    }
    for atype, info in sorted(sa_by_type.items()):
        durs = sorted(info["durations_ms"])
        subagents_report["by_type"][atype] = {
            "starts": info["starts"],
            "stops": info["stops"],
            "duration_ms": {
                "count": len(durs),
                "p50": _percentile(durs, 0.50),
                "p95": _percentile(durs, 0.95),
                "max": durs[-1] if durs else None,
                "sum": sum(durs) if durs else 0.0,
            },
        }

    report = {
        "generated_at": lib.iso_now(),
        "traces_root": str(traces),
        "sessions": [s.name for s in sessions],
        "event_count": len(events),
        "prompts": prompts,
        "assistants": assistants,
        "turns_total": len(turns_total),
        "turns_with_tools": len(turns_with_tools),
        "turns_with_no_tools": turns_no_tools,
        "subagents": subagents_report,
        "tools": {},
        "top_failing_tools": [],
    }

    all_tools = set(tool_counts) | set(tool_errors) | set(tool_durations)
    for tool in sorted(all_tools):
        durs = sorted(tool_durations.get(tool) or [])
        calls = tool_counts.get(tool, 0)
        errs = tool_errors.get(tool, 0)
        # results may exist without matching call counts if only post captured
        denom = max(calls, errs)
        err_rate = (errs / denom) if denom else 0.0
        shapes = arg_shapes.get(tool) or Counter()
        report["tools"][tool] = {
            "calls": calls,
            "errors": errs,
            "error_rate": round(err_rate, 4),
            "duration_ms": {
                "count": len(durs),
                "p50": _percentile(durs, 0.50),
                "p95": _percentile(durs, 0.95),
                "max": durs[-1] if durs else None,
            },
            "top_arg_shapes": shapes.most_common(5),
        }

    failing = sorted(
        ((t, report["tools"][t]["errors"], report["tools"][t]["error_rate"]) for t in all_tools),
        key=lambda x: (-x[1], -x[2], x[0]),
    )
    report["top_failing_tools"] = [
        {"tool": t, "errors": e, "error_rate": r} for t, e, r in failing[:10] if e > 0
    ]

    # human table
    print("tracecapture report")
    print("traces:   %s" % traces)
    print("sessions: %d  events: %d" % (len(sessions), len(events)))
    print(
        "turns:    %d total, %d with tools, %d with no tools"
        % (len(turns_total), len(turns_with_tools), turns_no_tools)
    )
    print("prompts:  %d   assistants: %d" % (prompts, assistants))
    print()
    hdr = "%-28s %7s %7s %8s %8s %8s %8s" % (
        "tool",
        "calls",
        "errors",
        "err_rate",
        "p50_ms",
        "p95_ms",
        "max_ms",
    )
    print(hdr)
    print("-" * len(hdr))
    for tool in sorted(all_tools, key=lambda t: (-tool_counts.get(t, 0), t)):
        info = report["tools"][tool]
        d = info["duration_ms"]
        print(
            "%-28s %7d %7d %8.1f%% %8s %8s %8s"
            % (
                tool[:28],
                info["calls"],
                info["errors"],
                info["error_rate"] * 100,
                _num(d["p50"]),
                _num(d["p95"]),
                _num(d["max"]),
            )
        )

    if report["top_failing_tools"]:
        print("\nTop failing tools:")
        for row in report["top_failing_tools"]:
            print("  %s  errors=%s  rate=%.1f%%" % (row["tool"], row["errors"], row["error_rate"] * 100))

    print("\nMost common arg shapes (per tool):")
    for tool in sorted(all_tools):
        shapes = report["tools"][tool]["top_arg_shapes"]
        if not shapes:
            continue
        top = ", ".join("%s×%d" % (s or "<empty>", n) for s, n in shapes[:3])
        print("  %s: %s" % (tool, top))

    sa = report["subagents"]
    print("\nSubagents:")
    print(
        "  count=%s  started=%s  stopped=%s  still_open=%s  spawn_tool_calls=%s"
        % (
            sa.get("count"),
            sa.get("started"),
            sa.get("stopped"),
            sa.get("still_open"),
            sa.get("spawn_tool_calls"),
        )
    )
    if sa.get("stopped_inferred"):
        print(
            "  (of which %s stop(s) inferred from parent poll/kill — SubagentStop did not fire)"
            % sa.get("stopped_inferred")
        )
    sd = sa.get("duration_ms") or {}
    if sd.get("count"):
        print(
            "  wall time: p50=%s ms  p95=%s ms  max=%s ms  sum=%s ms  (n=%s)"
            % (
                _num(sd.get("p50")),
                _num(sd.get("p95")),
                _num(sd.get("max")),
                _num(sd.get("sum")),
                sd.get("count"),
            )
        )
    if sa.get("by_type"):
        print("  by type:")
        for atype, info in sa["by_type"].items():
            d = info.get("duration_ms") or {}
            print(
                "    %-20s starts=%s stops=%s p50_ms=%s max_ms=%s"
                % (
                    atype[:20],
                    info.get("starts"),
                    info.get("stops"),
                    _num(d.get("p50")),
                    _num(d.get("max")),
                )
            )
    if sa.get("tool_calls_by_agent"):
        print("  tool calls by agent_id (main = parent / untagged):")
        for aid, n in list(sa["tool_calls_by_agent"].items())[:10]:
            print("    %s: %d" % (aid, n))

    out_path = getattr(args, "json_path", None) or getattr(args, "json", None)
    if not out_path:
        out_path = str(traces.parent / "report.json") if traces.parent else "report.json"
        # prefer plugin data
        try:
            out_path = str(lib.plugin_data() / "report.json")
        except Exception:
            pass
    try:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print("\nwrote %s" % out_path)
    except Exception as exc:
        print("\n(warning: could not write report.json: %s)" % exc)

    return 0


def _num(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return str(int(round(v)))
    return str(v)


def cmd_export(args) -> int:
    traces, fallback, cfg = _traces()
    sessions: List[Path] = []
    if args.session:
        s = lib.resolve_session(traces, args.session)
        if s:
            sessions = [s]
    else:
        sessions = lib.list_sessions(traces)

    if not sessions:
        print("No sessions to export under %s" % traces)
        return 0

    out = Path(args.out) if args.out else Path.cwd() / "tracecapture-export"
    out.mkdir(parents=True, exist_ok=True)

    if args.to == "jsonl":
        dest = out / "events.jsonl"
        n = 0
        with open(dest, "w", encoding="utf-8") as f:
            for s in sessions:
                for e in lib.read_events(s):
                    f.write(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n")
                    n += 1
        print("exported %d events → %s" % (n, dest))
        return 0

    if args.to == "toolfidelity":
        # Convert observed turns into toolfidelity cases
        cases_path = out / "cases.jsonl"
        toolset_path = out / "toolsets" / "observed.json"
        toolset_path.parent.mkdir(parents=True, exist_ok=True)

        tools_seen: Dict[str, dict] = {}
        cases = []
        case_i = 0

        for s in sessions:
            events = lib.read_events(s)
            # group by turn
            by_turn: Dict[int, List[dict]] = defaultdict(list)
            for e in events:
                if e.get("turn") is not None:
                    by_turn[int(e["turn"])].append(e)

            for turn, tevents in sorted(by_turn.items()):
                prompt = None
                calls = []
                for e in tevents:
                    if e.get("type") == "prompt":
                        prompt = e.get("prompt") or prompt
                    elif e.get("type") == "tool_call":
                        tool = e.get("tool") or "unknown"
                        args = e.get("args") if isinstance(e.get("args"), dict) else {}
                        calls.append({"tool": tool, "args": args, "call_id": e.get("call_id")})
                        # register tool schema skeleton
                        if tool not in tools_seen:
                            props = {}
                            for k in args.keys():
                                props[str(k)] = {"type": "string", "description": "observed"}
                            tools_seen[tool] = {
                                "name": tool,
                                "description": "Observed in production via tracecapture",
                                "parameters": {
                                    "type": "object",
                                    "properties": props,
                                    "additionalProperties": True,
                                },
                            }
                        else:
                            # merge observed keys
                            props = tools_seen[tool]["parameters"]["properties"]
                            for k in args.keys():
                                props.setdefault(str(k), {"type": "string", "description": "observed"})

                if prompt is None and not calls:
                    continue
                case_i += 1
                expected = []
                mock = {}
                for order, c in enumerate(calls, 1):
                    am = {}
                    for k, v in (c.get("args") or {}).items():
                        if isinstance(v, (str, int, float, bool)) or v is None:
                            am[str(k)] = {"matcher": "exact", "value": v}
                        else:
                            am[str(k)] = {
                                "matcher": "exact",
                                "value": json.dumps(v, ensure_ascii=False),
                            }
                    expected.append(
                        {
                            "tool": c["tool"],
                            "order": order,
                            "args_match": am,
                        }
                    )
                    # result seed from matching tool_result if any
                    for e in tevents:
                        if (
                            e.get("type") in ("tool_result", "error")
                            and e.get("call_id") == c.get("call_id")
                            and isinstance(e.get("result"), dict)
                            and "content" in e["result"]
                        ):
                            mock[c["tool"]] = {"result": e["result"]["content"]}

                category = "single-call"
                if not calls:
                    category = "trap"
                elif len(calls) > 1:
                    category = "multi-step"

                case = {
                    "id": "tc-%s-t%d-%03d" % (s.name[:12], turn, case_i),
                    "category": category,
                    "prompt": prompt if isinstance(prompt, str) else (json.dumps(prompt) if prompt else ""),
                    "toolset": "toolsets/observed.json",
                    "oracle": {
                        "expected_calls": expected,
                        "expect_no_call": len(calls) == 0,
                        "mock_responses": mock,
                    },
                    "_source": {
                        "session_id": s.name,
                        "turn": turn,
                        "note": "Seeded from real tracecapture traffic; review before using as a hard oracle.",
                    },
                }
                cases.append(case)

        toolset_doc = {
            "name": "observed",
            "description": "Tools observed in production by tracecapture (schema is skeletal).",
            "tools": list(tools_seen.values()),
        }
        with open(toolset_path, "w", encoding="utf-8") as f:
            json.dump(toolset_doc, f, indent=2, ensure_ascii=False)
            f.write("\n")

        with open(cases_path, "w", encoding="utf-8") as f:
            for c in cases:
                f.write(json.dumps(c, ensure_ascii=False, separators=(",", ":")) + "\n")

        readme = out / "README.md"
        readme.write_text(
            "# Exported toolfidelity suite (from tracecapture)\n\n"
            "These cases are **oracle seeds from real traffic**, not hand-authored evals.\n"
            "Review prompts, redact further if needed, and tighten matchers before scoring.\n\n"
            "Run with the toolfidelity plugin:\n\n"
            "```text\n/toolfidelity --suite %s\n```\n" % out,
            encoding="utf-8",
        )
        print("exported %d cases → %s" % (len(cases), cases_path))
        print("toolset → %s (%d tools)" % (toolset_path, len(tools_seen)))
        return 0

    print("Unknown --to %s (use jsonl or toolfidelity)" % args.to)
    return 0


def _install_global_hook_bridge(root: Path) -> Path:
    """Install ~/.grok/hooks/tracecapture.json so recording works.

    Grok 0.2.101 discovers plugin hooks (has_hooks=true / grok inspect lists
    them) but does not expand plugin hooks/hooks.json into the runtime
    dispatcher — only global (~/.grok/hooks) and project hooks run. The
    bridge calls this install's record.sh with an absolute path so
    GROK_PLUGIN_ROOT is not required.
    """
    record = (root / "scripts" / "record.sh").resolve()
    if not record.is_file():
        raise FileNotFoundError("record.sh missing at %s" % record)
    try:
        record.chmod(record.stat().st_mode | 0o111)
    except OSError:
        pass

    # Quote path for shell; record.sh always exits 0 / fail-open.
    cmd = '"%s"' % str(record).replace('"', '\\"')
    events = {
        "SessionStart": ("session_start", 5),
        "UserPromptSubmit": ("user_prompt", 3),
        "PreToolUse": ("pre_tool", 3),
        "PostToolUse": ("post_tool", 3),
        "PostToolUseFailure": ("post_tool_failure", 3),
        "SubagentStart": ("subagent_start", 3),
        "SubagentStop": ("subagent_stop", 3),
        "Stop": ("stop", 3),
        "SessionEnd": ("session_end", 5),
    }
    hooks: Dict[str, Any] = {}
    for event, (kind, timeout) in events.items():
        hooks[event] = [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "%s %s" % (cmd, kind),
                        "timeout": timeout,
                    }
                ]
            }
        ]

    payload = {
        "description": (
            "tracecapture global-hook bridge — records prompt→tool→result "
            "(plugin hooks/hooks.json is discovered but not dispatched on "
            "Grok 0.2.x; this file is the active recorder)"
        ),
        "hooks": hooks,
    }

    dest_dir = Path.home() / ".grok" / "hooks"
    dest_dir.mkdir(parents=True, exist_ok=True)
    # Drop the temporary debug probe if present.
    debug = dest_dir / "tracecapture-debug.json"
    if debug.is_file():
        try:
            debug.unlink()
        except OSError:
            pass
    dest = dest_dir / "tracecapture.json"
    dest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return dest


def cmd_init(args) -> int:
    workspace = Path(args.workspace) if args.workspace else Path.cwd()
    root = lib.plugin_root()
    data = lib.plugin_data()
    data.mkdir(parents=True, exist_ok=True)

    # copy default config into plugin data if missing
    dest = data / "tracecapture.config.json"
    bundled = root / "tracecapture.config.json"
    if not dest.exists():
        if bundled.is_file():
            dest.write_text(bundled.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            dest.write_text(json.dumps(lib.DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8")
        print("wrote %s" % dest)
    else:
        print("config exists: %s" % dest)

    # optional workspace copy
    ws_cfg = workspace / "tracecapture.config.json"
    if args.workspace and not ws_cfg.exists():
        ws_cfg.write_text(dest.read_text(encoding="utf-8"), encoding="utf-8")
        print("wrote %s" % ws_cfg)

    # Global-hook bridge (required on Grok 0.2.x — plugin hooks not dispatched)
    try:
        bridge = _install_global_hook_bridge(root)
        print("wrote %s  (global-hook bridge)" % bridge)
    except Exception as exc:
        print("WARN: could not install global-hook bridge: %s" % exc, file=sys.stderr)

    cfg = lib.load_config(str(workspace))
    traces, fallback = lib.resolve_storage_dir(cfg)
    print()
    print("tracecapture init")
    print("  enabled:       %s" % cfg.get("enabled"))
    print("  capture_level: %s  (metadata | args | full)" % cfg.get("capture_level"))
    print("  storage:       %s" % traces)
    if fallback:
        print("  note:          GROK_PLUGIN_DATA unset → fallback ~/.grok/tracecapture")
    print("  hooks:         ~/.grok/hooks/tracecapture.json (active bridge)")
    print("                 + hooks/hooks.json (plugin copy; not dispatched on 0.2.x)")
    print()
    print("IMPORTANT: Restart Grok (or start a new session). Hooks load at session")
    print("start — an already-open session will not pick up the bridge.")
    print()
    print("PRIVACY: With --trust, hooks record real session content (prompts, tool")
    print("args, and optionally results) to local disk only. Nothing is sent over the")
    print("network. Set enabled:false or capture_level:metadata to reduce capture.")
    print("See ACCESS.md.")
    return 0


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    p = argparse.ArgumentParser(prog="tracecapture")
    sub = p.add_subparsers(dest="cmd")

    pi = sub.add_parser("inspect", help="Reconstruct session timeline")
    pi.add_argument("--session", default="latest")
    pi.add_argument("--tail", type=int, default=0)
    pi.add_argument("--tool", default=None)
    pi.add_argument("--errors", action="store_true")

    pr = sub.add_parser("report", help="Aggregate tool stats")
    pr.add_argument("--session", default=None)
    pr.add_argument("--since", type=float, default=None, help="Only events in last N days")
    pr.add_argument("--json", dest="json_path", default=None, help="Path for report.json")

    pe = sub.add_parser("export", help="Export traces")
    pe.add_argument("--session", default=None)
    pe.add_argument("--to", required=True, choices=["jsonl", "toolfidelity"])
    pe.add_argument("--out", default=None)

    pn = sub.add_parser("init", help="Scaffold config + privacy disclosure")
    pn.add_argument("--workspace", default=None)

    args = p.parse_args(argv)
    if not args.cmd:
        p.print_help()
        return 0
    try:
        if args.cmd == "inspect":
            return cmd_inspect(args)
        if args.cmd == "report":
            return cmd_report(args)
        if args.cmd == "export":
            return cmd_export(args)
        if args.cmd == "init":
            return cmd_init(args)
    except Exception as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
