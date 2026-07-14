---
name: analyze-trace
description: >
  Methodology for reading a captured tracecapture session: reconstruct a turn,
  correlate call↔result by call_id, identify failure/loop/over-call patterns,
  and summarize tool usage honestly (flag truncated/redacted/missing fields).
---

# analyze-trace

How to read a **tracecapture** recording without over-claiming.

## Load the timeline first

```sh
ROOT="${GROK_PLUGIN_ROOT:-${CLAUDE_PLUGIN_ROOT:-}}"
python3 "$ROOT/scripts/cli.py" inspect --session latest
# or a specific id:
python3 "$ROOT/scripts/cli.py" inspect --session <id>
```

Events live at `$GROK_PLUGIN_DATA/traces/<session-id>/events.jsonl` (fallback
`~/.grok/tracecapture/traces/`).

## Reconstruct a turn

1. Find a `type: "prompt"` event — that opens `turn = N` and resets `seq`.
2. Collect subsequent `tool_call` events with the same `turn`.
3. For each `call_id`, find the matching `tool_result` or `error`.
4. A `type: "assistant"` with `turn_end: true` closes the turn (from `Stop`).

### Correlation rules

| Priority | How to match call → result |
|----------|----------------------------|
| 1 | Exact `call_id` (from payload `toolUseId` / `tool_use_id` when present) |
| 2 | Synthetic `call_id` = `turn:seq` assigned at PreToolUse |
| 3 | Recorder fallback: nearest open call of the same tool name |

If a result has no matching call (or vice versa), **say so** — do not invent.

## What "missing" means (be honest)

| Signal | Meaning |
|--------|---------|
| no `args` field | `capture_level: metadata`, or tool denied by allow/deny list |
| `result.content_present: false` | Hook payload did not include tool output (Grok may not pass results) |
| `…«truncated N bytes, sha256=…»` | Body exceeded `max_payload_bytes`; size+hash preserved |
| `«redacted:…»` | Secret/PII pattern or sensitive field name scrubbed at write time |
| only `tool_call`, no result | Tool still running, session crashed, or PostToolUse did not fire |
| `type: "error"` | From `PostToolUseFailure` (or marked failure) |

Never reconstruct secret values from redaction markers. Never claim a tool
"returned X" unless `result.content` (or equivalent) is present in the event.

## Patterns to look for

- **Failure spikes** — `result.ok == false` or `type: "error"`; group by tool.
- **Latency outliers** — high `duration_ms` vs that tool's p50 (use `/tracecapture:report`).
- **Loops** — same tool + same arg shape repeated many times in one turn.
- **Over-call** — many tools for a simple prompt; compare to the prompt text.
- **Orphan calls** — `tool_call` without a later result for that `call_id`.
- **Turns with no tools** — pure reasoning turns; not necessarily a problem.
- **Permission / deny elsewhere** — this recorder never blocks; if a tool did not
  run, look at Grok permission UI / other hooks, not tracecapture.

## Summarize for humans

Structure the write-up as:

1. **Session facts** — id, time range, model/cwd/git from `manifest.json` if present.
2. **Turn-by-turn** — one short paragraph or bullet list per turn.
3. **Tool table** — counts, errors, notable durations (or point at report).
4. **Caveats** — redaction, truncation, missing result payloads, capture_level.

## What not to do

- Do not treat traces as an eval scorecard (use toolfidelity after export).
- Do not re-run tools "to fill in" missing results unless the user asks.
- Do not upload traces anywhere; export is local and user-invoked only.
