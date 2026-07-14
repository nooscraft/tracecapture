---
name: tracecapture:report
description: >
  Aggregate captured traces into per-tool call counts, error rate, p50/p95
  duration_ms, arg shapes, turns-with-no-tools, top failing tools, and
  subagent counts/durations. Writes report.json and prints a human table.
---

# /tracecapture:report — aggregate stats

Summarize real captured traffic over a session set or time window.

## Resolve plugin paths

```sh
ROOT="${GROK_PLUGIN_ROOT:-${CLAUDE_PLUGIN_ROOT:-}}"
DATA="${GROK_PLUGIN_DATA:-${CLAUDE_PLUGIN_DATA:-}}"
```

## Parse args

| Flag | Default | Meaning |
|------|---------|---------|
| `--session <id\|latest>` | all sessions | Limit to one session |
| `--since <days>` | all time | Only events in the last N days |
| `--json <path>` | `$GROK_PLUGIN_DATA/report.json` | Output path for machine-readable report |

## Run

```sh
python3 "$ROOT/scripts/cli.py" report \
  ${SESSION:+--session "$SESSION"} \
  ${SINCE:+--since "$SINCE"} \
  ${JSON:+--json "$JSON"}
```

Show the human table to the user, and note where `report.json` was written.

## What the numbers mean

- **calls** — `tool_call` events
- **errors** — `error` events or `tool_result` with `result.ok == false`
- **p50/p95** — from `duration_ms` on result events (missing durations excluded)
- **turns with no tools** — turns that had a `prompt` but no `tool_call`
- **arg shapes** — sorted key sets of redacted args (not values)
- **subagents.count / started / stopped** — from `SubagentStart`/`SubagentStop`
  (falls back to parent `spawn_subagent` tool_call count if lifecycle hooks
  did not fire)
- **subagents.duration_ms** — wall time on `subagent_stop` events (p50/p95/max/sum)
- **subagents.by_type** — same stats grouped by `agent_type` (e.g. explore, plan)
- **tool_calls_by_agent** — tool_call counts keyed by `agent_id` (`main` = parent
  or untagged). Inner subagent tools only appear if Pre/PostToolUse fired with
  an agent id on the payload.

Be honest when sample sizes are tiny (e.g. "p95 on 2 samples is not meaningful").
Note if subagent lifecycle is empty while `spawn_tool_calls > 0` — Grok may not
have dispatched `SubagentStart`/`Stop` for that session.
