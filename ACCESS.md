# ACCESS.md — what tracecapture reads, writes, and runs

This document is the trust boundary for the **tracecapture** Grok Build plugin.
Install with `grok plugin install ./tracecapture --trust` only after you accept it.

## Plain disclosure (read this)

With `--trust`, tracecapture installs **lifecycle hooks** that **record real
session content to local disk**:

- User prompts (`UserPromptSubmit`)
- Tool names and arguments (`PreToolUse`)
- Tool outcomes / results when the hook payload includes them (`PostToolUse`,
  `PostToolUseFailure`)
- Turn-end assistant text when present (`Stop`)
- Session metadata (`SessionStart` / `SessionEnd`)

**Nothing is sent over the network.** There is no telemetry, no analytics, and
no automatic export. Export commands write local files only when you run them.

Default capture is privacy-conservative:

| Setting | Default | Effect |
|---------|---------|--------|
| `enabled` | `true` | Set `false` to fully disable (zero writes) |
| `capture_level` | `args` | `metadata` = names/timings only; `args` = + redacted args; `full` = + redacted results |
| redaction | on | Secrets/PII scrubbed to `«redacted:<kind>»` before write |
| truncation | 4096 bytes | Oversized payloads get a size+sha256 tail marker |

## Never (hard guarantees)

tracecapture **never**:

- Blocks a tool call or returns a deny decision (PreToolUse always allows)
- Exits nonzero because of its own errors (fail-open; capture is best-effort)
- Opens network connections or phones home
- Uploads traces to any service
- Drives the model or injects prompts
- Requires credentials
- Runs destructive shell commands against your repo

## Reads

| Target | Why |
|--------|-----|
| Hook stdin JSON (session id, cwd, tool name, args, optional results) | Record the event |
| `tracecapture.config.json` (bundled, `$GROK_PLUGIN_DATA`, workspace) | Capture level, redaction, storage |
| `$GROK_PLUGIN_DATA/traces/**` | Inspect / report / export |
| `git rev-parse` (optional, best-effort) | Manifest `git_rev` |
| Environment: `GROK_PLUGIN_ROOT`, `GROK_PLUGIN_DATA`, `GROK_SESSION_ID`, `GROK_WORKSPACE_ROOT` | Paths and correlation |

## Writes

| Target | Why |
|--------|-----|
| `$GROK_PLUGIN_DATA/traces/<session-id>/events.jsonl` | Append-only event log |
| `$GROK_PLUGIN_DATA/traces/<session-id>/manifest.json` | Session metadata |
| `$GROK_PLUGIN_DATA/traces/<session-id>/.state.json` | Turn/seq/open-call correlation |
| Rotated `events.jsonl.<timestamp>` | Size rotation |
| `$GROK_PLUGIN_DATA/tracecapture.config.json` | Created by `/tracecapture:init` |
| `$GROK_PLUGIN_DATA/report.json` | Written by `/tracecapture:report` |
| User-chosen `--out` dir | Only for explicit `/tracecapture:export` |

If `GROK_PLUGIN_DATA` is unset, storage falls back to
`~/.grok/tracecapture/traces/` and a note file is written.

## Runs

| When | What |
|------|------|
| Every hooked lifecycle event | `scripts/record.sh` → `record.py` (redact, append, state update) |
| SessionStart / SessionEnd (opportunistic) | Rotation + retention prune |
| `/tracecapture`, `:report`, `:export`, `:init` | Read-only analysis or explicit local export/scaffold |

## Production safety

- Hooks are time-bounded (`timeout` in `hooks/hooks.json`, typically 3–5s).
- Hot path targets negligible local work; failures are swallowed.
- Concurrent hooks use `flock` + `O_APPEND` so JSONL lines do not interleave.
- Pointing storage at a read-only directory drops events; the session continues.

## Environment variables

| Variable | Purpose |
|----------|---------|
| `GROK_PLUGIN_ROOT` / `CLAUDE_PLUGIN_ROOT` | Plugin install path |
| `GROK_PLUGIN_DATA` / `CLAUDE_PLUGIN_DATA` | Writable data dir |
| `GROK_SESSION_ID` | Session correlation |
| `GROK_WORKSPACE_ROOT` / `CLAUDE_PROJECT_DIR` | Workspace cwd |
| `TRACECAPTURE_CONFIG` | Override config file path |
| `TRACECAPTURE_ENABLED` | `0`/`false` disables; `1`/`true` enables |
| `TRACECAPTURE_CAPTURE_LEVEL` | `metadata` \| `args` \| `full` |

## Summary

Passive local recorder of real prompts and tool traffic. Trust means hooks may
write session content under the plugin data directory. Disable with
`enabled: false`. No network egress, ever.
