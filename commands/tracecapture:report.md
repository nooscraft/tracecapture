---
name: tracecapture:report
description: >
  Aggregate captured traces into per-tool call counts, error rate, p50/p95
  duration_ms, arg shapes, turns-with-no-tools, and top failing tools.
  Writes report.json and prints a human table.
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

Be honest when sample sizes are tiny (e.g. "p95 on 2 samples is not meaningful").
