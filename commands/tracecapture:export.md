---
name: tracecapture:export
description: >
  Export captured real traffic to jsonl (flat dump) or toolfidelity cases
  (prompt + observed calls as oracle seeds). Explicit user-invoked only.
---

# /tracecapture:export — export real traffic

Export is **user-invoked only**. Hooks never export and never open a network
connection. Exports contain whatever was already recorded (redacted/truncated
per capture level at write time).

## Resolve plugin paths

```sh
ROOT="${GROK_PLUGIN_ROOT:-${CLAUDE_PLUGIN_ROOT:-}}"
```

## Parse args

| Flag | Required | Meaning |
|------|----------|---------|
| `--to jsonl` | one of | Flat redacted event dump |
| `--to toolfidelity` | one of | Cases + skeletal toolset for toolfidelity |
| `--session <id\|latest>` | no | Limit to one session (default: all) |
| `--out <dir>` | no | Output directory (default: `./tracecapture-export`) |

## Run

```sh
python3 "$ROOT/scripts/cli.py" export \
  --to "$TO" \
  ${SESSION:+--session "$SESSION"} \
  ${OUT:+--out "$OUT"}
```

### `--to jsonl`

Writes `events.jsonl` — one event object per line, already redacted as stored.

### `--to toolfidelity`

Writes:

- `cases.jsonl` — one case per observed turn (prompt + expected_calls from real calls)
- `toolsets/observed.json` — skeletal schemas from observed arg keys
- `README.md` — reminder that these are oracle **seeds**, not polished evals

Tell the user to review before scoring:

```text
/toolfidelity --suite <out-dir>
```

## Constraints

- Do not re-fetch anything from the network.
- Do not strip the `_source` note that cases came from production traces.
- If capture_level was `metadata`, args will be empty — say so; do not fabricate.
