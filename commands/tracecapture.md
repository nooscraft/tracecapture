---
name: tracecapture
description: >
  Reconstruct and print a captured session timeline (prompt → each call+result →
  response), or tail recent events. Read-only; never modifies traces.
  Usage: /tracecapture [--session <id|latest>] [--tail N] [--tool <name>] [--errors]
---

# /tracecapture — inspect captured traces

Read-only timeline of real recorded traffic. Does **not** drive the model, does
not modify traces, and does not phone home.

## Resolve plugin paths

```sh
ROOT="${GROK_PLUGIN_ROOT:-${CLAUDE_PLUGIN_ROOT:-}}"
DATA="${GROK_PLUGIN_DATA:-${CLAUDE_PLUGIN_DATA:-}}"
```

If `ROOT` is empty, locate the installed `tracecapture` plugin directory (the one
containing `scripts/cli.py`).

## Parse args

From the user invocation, accept:

| Flag | Default | Meaning |
|------|---------|---------|
| `--session <id\|latest>` | `latest` | Session directory name or prefix |
| `--tail N` | all | Last N events only |
| `--tool <name>` | — | Filter to one tool |
| `--errors` | off | Only failed tool results |

## Run

```sh
python3 "$ROOT/scripts/cli.py" inspect \
  --session "${SESSION:-latest}" \
  ${TAIL:+--tail "$TAIL"} \
  ${TOOL:+--tool "$TOOL"} \
  ${ERRORS:+--errors}
```

Print the command output to the user. If no sessions exist, explain:

1. Plugin may not be installed with `--trust` (hooks need trust).
2. `enabled: false` in config.
3. No session has run since install — storage is under
   `$GROK_PLUGIN_DATA/traces/` (fallback `~/.grok/tracecapture/traces/`).

## Constraints

- Read-only. Never delete, redact-after-the-fact, or rewrite events.
- Do not invent missing fields. If a result has `content_present: false`, say
  the hook payload did not include the tool result.
- Prefer the **analyze-trace** skill when the user asks for interpretation
  beyond a raw timeline.
