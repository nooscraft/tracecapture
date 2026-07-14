# tracecapture

Passive **hook-based recorder** for real [Grok Build](https://x.ai) sessions.

It logs **prompt → tool-call → tool-result → assistant-response** activity to
local disk so you can reconstruct timelines, spot failures/latency/misuse, and
optionally export observed turns into a [toolfidelity](https://github.com/nooscraft/toolfidelity)
suite.

This is **observability of real traffic**, not an eval harness and not a gate.
It never drives the model and never blocks the app.

## 30-second quickstart

```bash
grok plugin install . --trust
grok plugin enable tracecapture   # required — trust ≠ enable
# quit Grok and start a NEW session, then:
/hooks                           # confirm tracecapture hooks are loaded
/tracecapture:init
# …use Grok normally (tool calls)…
/tracecapture --session latest
/tracecapture:report
```

Read [ACCESS.md](./ACCESS.md) before `--trust`. Hooks record real session content
**locally only**.

## What it is / is not

| Is | Is not |
|----|--------|
| Passive recorder of live hooks | An eval runner |
| Local JSONL traces | Network telemetry |
| Fail-open (never breaks tools) | A permission or quality gate |
| Redaction + capture levels | A raw unfiltered wiretap by default |

Two deliberate design choices:

1. **Fail-open, always exit 0.** A recorder must not break a real tool call.
   Capture is best-effort (a dropped event beats a broken app).
2. **Redaction + conservative defaults.** Default `capture_level` is `args`
   (redacted args, no result bodies). For solo raw capture set `full` and trim
   redaction patterns — knowing the privacy tradeoff.

## Install

`--trust` alone is **not enough**. Grok installs plugins disabled by default;
you must **enable** the plugin and **start a new session** before hooks run.

```bash
# From a clone (or: grok plugin install nooscraft/tracecapture --trust)
grok plugin install . --trust

# Required — plugins are disabled until listed in [plugins].enabled
grok plugin enable tracecapture

# Confirm
grok plugin list
grok plugin details tracecapture
grok plugin validate .
```

Then **quit Grok and start a new session** in your project (hooks load at
session start). Verify:

```bash
# In the new session:
/hooks          # look for tracecapture on PreToolUse / PostToolUse / …
/tracecapture:init
```

Read [ACCESS.md](./ACCESS.md) before `--trust`. Hooks record real session content
**locally only**.

### Screenshots (session `019f5fb9-5c8f-71e3-8a24-b1aebfdfde21`)

Captured from a live Grok session that ran `/tracecapture` and
`/tracecapture:report` against real local traces:

![`/tracecapture --session latest` timeline](docs/images/01-tracecapture-inspect.png)

![`/tracecapture:report` per-tool table](docs/images/02-tracecapture-report.png)

![Plugin install path + sparse-hook note from the same session](docs/images/03-plugin-installed.png)

> In that session, slash commands worked but only a single `tool_call` line
> was present (no prompt/result/assistant). That is the classic “plugin
> trusted/installed but hooks not fully active for this session” pattern —
> see [Troubleshooting](#troubleshooting).

## Hook contract (auditable field map)

Implemented against Grok Build's hooks reference
(`~/.grok/docs/user-guide/10-hooks.md`). Event names are Grok's; payloads are
read **defensively** (camelCase and snake_case aliases).

| Purpose | Grok event | Fields relied on (best-effort) |
|---------|------------|--------------------------------|
| Session start | `SessionStart` | `sessionId`/`session_id`, `cwd`/`workspaceRoot`, `model`, `timestamp` |
| Prompt in | `UserPromptSubmit` | `prompt` / `user_prompt` / `userPrompt` / `text` / `content` |
| Tool call | `PreToolUse` (all tools) | `toolName`/`tool_name`, `toolInput`/`tool_input`, `toolUseId`/`tool_use_id`, `toolInputTruncated` |
| Tool result | `PostToolUse` (all tools) | Same tool id fields; result probes: `toolResponse`, `tool_response`, `toolResult`, `tool_result`, `result`, `output`; `duration_ms`/`durationMs`/`duration` |
| Tool failure | `PostToolUseFailure` | Same + `error` / `errorMessage` |
| Subagent start | `SubagentStart` | `subagentId`/`agent_id`/`task_id`, `subagentType`/`agent_type`, `description`/`prompt` (aliases) |
| Subagent stop | `SubagentStop` (alias `SubagentEnd`) | same ids + `duration_ms` / `status` when present |
| Turn end | `Stop` | `last_assistant_message` / `assistant_message` / `response` / `text` / `reason` |
| Session end | `SessionEnd` | session id; updates manifest `ended_at` |

Also always accepted from the environment: `GROK_SESSION_ID`,
`GROK_WORKSPACE_ROOT`, `GROK_PLUGIN_ROOT`, `GROK_PLUGIN_DATA`, `GROK_HOOK_EVENT`,
and when set `GROK_SUBAGENT_ID` / `GROK_AGENT_ID`.

### Honesty notes

- **PreToolUse** is the only blocking event in Grok. This plugin always allows
  (`{"decision":"allow"}` + exit 0) and never emits `deny`.
- **PostToolUse** documentation emphasizes success completion; failures are
  also hooked via **PostToolUseFailure**.
- Grok's public example shows tool **input** fields clearly. **Result body**
  field names are not fully specified in the user-guide example — the recorder
  probes common aliases and, if none are present, stores
  `result.content_present: false` rather than inventing content.
- Lifecycle events (`SessionStart`, `UserPromptSubmit`, `Stop`, `SessionEnd`,
  `SubagentStart`, `SubagentStop`) reject matchers; tool events omit matcher so
  **all tools** match.
- **Subagent tool calls** are recorded only if Grok fires Pre/PostToolUse for
  the child **and** the payload (or env) carries an agent id. Parent
  `spawn_subagent` is always a normal tool_call. Report falls back to
  `spawn_tool_calls` when lifecycle hooks are empty.

## Correlation model

Per-session state: `traces/<session-id>/.state.json` (atomic update under flock).

| Hook | Effect |
|------|--------|
| `UserPromptSubmit` | emit `prompt`, `turn++`, `seq = 0` |
| `PreToolUse` | `seq++`, emit `tool_call` with `call_id` = payload id or `turn:seq`; optional `agent_id`/`agent_type` |
| `PostToolUse` / failure | emit `tool_result` / `error` matched by `call_id` (fallback: nearest open same tool); `duration_ms` from payload or wall clock since pre |
| `SubagentStart` | emit `subagent_start`, track open subagent wall clock |
| `SubagentStop` | emit `subagent_stop` with `duration_ms` (payload or wall clock) |
| `Stop` | emit `assistant` (`turn_end: true`) |
| `SessionEnd` | emit `session_end`, clear open calls |

## Storage layout

Root: `$GROK_PLUGIN_DATA/traces/`  
Fallback (if plugin data unset): `~/.grok/tracecapture/traces/` (noted on disk).

```text
traces/<session-id>/
  manifest.json      # model, cwd, git_rev, versions, timestamps
  events.jsonl       # one JSON object per line
  events.jsonl.<ts>  # rotated parts
  .state.json        # turn/seq/open_calls (internal)
```

### Event line schema

```jsonc
{
  "ts": "<iso8601>",
  "session_id": "...",
  "turn": 3,
  "seq": 2,
  "type": "prompt|tool_call|tool_result|assistant|error|session_end|subagent_start|subagent_stop",
  "tool": "read_file",
  "call_id": "3:2",
  "agent_id": "optional-subagent-or-task-id",
  "agent_type": "explore|plan|general-purpose|…",
  "args": { },
  "result": { "ok": true, "exit": 0, "content": "…" },
  "duration_ms": 41,
  "cwd": "...",
  "model": "...",
  "git_rev": "..."
}
```

Every field except `ts` / `session_id` / `type` is best-effort — omitted when
unavailable.

### Rotation / retention

| Config | Default | Behavior |
|--------|---------|----------|
| `rotate_bytes` | `10485760` (10 MiB) | Rename `events.jsonl` → `events.jsonl.<timestamp>` |
| `retention_days` | `14` | Prune session dirs older than N days (`0` = keep forever) |

## Capture levels

| Level | Writes |
|-------|--------|
| `metadata` | tool names, timings, ok flags — **no** prompt/args/result bodies |
| `args` (default) | + redacted prompts and args; result ok/timing only |
| `full` | + redacted result content when the hook payload includes it |

`record_results: false` suppresses result bodies even at `full`.  
`tools.allow` / `tools.deny` filter by tool name (suffix `*` supported).

## Redaction & truncation

Before any write:

- Sensitive **field names** (`password`, `token`, `secret`, `authorization`, …)
  → `«redacted:<field>»`
- Patterns: JWTs, `AKIA…`, `sk-…`, GitHub/Slack tokens, Bearer/Basic, emails,
  PEM private keys
- Extend via `redact.extra_patterns` / `redact.extra_fields` in config
- Payloads larger than `max_payload_bytes` end with  
  `…«truncated N bytes, sha256=…»`

## Config

`tracecapture.config.json` (shipped default; override under `$GROK_PLUGIN_DATA`
or workspace root):

```jsonc
{
  "enabled": true,
  "capture_level": "args",
  "record_results": true,
  "tools": { "allow": [], "deny": [] },
  "max_payload_bytes": 4096,
  "rotate_bytes": 10485760,
  "retention_days": 14,
  "redact": {
    "extra_patterns": [],
    "extra_fields": ["password", "token", "secret"]
  },
  "storage_dir": ""
}
```

Env overrides: `TRACECAPTURE_ENABLED`, `TRACECAPTURE_CAPTURE_LEVEL`,
`TRACECAPTURE_CONFIG`.

## Commands

| Command | Purpose |
|---------|---------|
| `/tracecapture:init` | Scaffold config, print privacy disclosure + storage path |
| `/tracecapture` | Reconstruct timeline (`--session`, `--tail`, `--tool`, `--errors`) |
| `/tracecapture:report` | Per-tool counts, error rate, p50/p95, arg shapes, subagent count/times → `report.json` |
| `/tracecapture:export` | `--to jsonl` or `--to toolfidelity` (local only) |

### Export → toolfidelity

```text
/tracecapture:export --to toolfidelity --out ./from-prod
# then, with toolfidelity installed:
/toolfidelity --suite ./from-prod
```

Cases are **oracle seeds from production**, not polished evals — review before
scoring.

## Skills

| Skill | Purpose |
|-------|---------|
| `analyze-trace` | How to read a trace honestly (correlation, missing fields, patterns) |

## Production safety (non-negotiable)

1. Every hook exits **0**; PreToolUse never denies.
2. Timeouts in `hooks/hooks.json` (3–5s); hot path is append + return.
3. Concurrent-safe: `O_APPEND` + `flock` for JSONL; locked state updates.
4. Local disk only — no egress.
5. Capture only what the payload exposes.

## Layout

```text
tracecapture/
  plugin.json
  ACCESS.md
  README.md
  LICENSE
  tracecapture.config.json
  .grok-plugin/marketplace.json
  hooks/hooks.json
  scripts/
    record.sh      # shell entry (always exit 0)
    record.py      # hot path
    redact.py      # redaction/truncation engine
    rotate.py / rotate.sh
    tc_lib.py      # config, paths, atomic IO
    cli.py         # inspect / report / export / init
  commands/
  skills/analyze-trace/
  tests/
```

## Smoke test (manual)

```bash
# Synthetic session through the hot path
export GROK_PLUGIN_ROOT="$PWD"
export GROK_PLUGIN_DATA="/tmp/tracecapture-smoke-data"
export GROK_SESSION_ID="smoke-demo"
rm -rf "$GROK_PLUGIN_DATA"
mkdir -p "$GROK_PLUGIN_DATA"

echo '{"sessionId":"smoke-demo","cwd":"'"$PWD"'","model":"test-model"}' \
  | ./scripts/record.sh session_start

echo '{"sessionId":"smoke-demo","prompt":"List files and read README"}' \
  | ./scripts/record.sh user_prompt

echo '{"sessionId":"smoke-demo","toolName":"list_dir","toolUseId":"c1","toolInput":{"target_directory":"."}}' \
  | ./scripts/record.sh pre_tool

echo '{"sessionId":"smoke-demo","toolName":"list_dir","toolUseId":"c1","toolResponse":"file1\nfile2","duration_ms":12}' \
  | ./scripts/record.sh post_tool

echo '{"sessionId":"smoke-demo","toolName":"read_file","toolUseId":"c2","toolInput":{"target_file":"README.md","api_key":"sk-aaaaaaaaaaaaaaaaaaaa"}}' \
  | ./scripts/record.sh pre_tool

echo '{"sessionId":"smoke-demo","toolName":"read_file","toolUseId":"c2","toolResult":"ok","duration_ms":5}' \
  | ./scripts/record.sh post_tool

echo '{"sessionId":"smoke-demo","last_assistant_message":"Done."}' \
  | ./scripts/record.sh stop

python3 ./scripts/cli.py inspect --session smoke-demo
python3 ./scripts/cli.py report --session smoke-demo
```

## Troubleshooting

### Report shows only 2 tool calls (or wrong session)

`/tracecapture` and `:report` read **trace files on disk**, not Grok’s
internal session transcript. If you pass `--session latest` (or omit a
session id), the CLI picks the newest directory under
`~/.grok/tracecapture/traces/` — which may be a synthetic smoke test
(`execbit-test`, `nodata-999`) written by manual `record.sh` runs, **not**
the interactive session you care about.

Example: session `019f5fb9-…` can show **28** real tools in Grok’s
`events.jsonl` (`read_file`, `web_search`, `run_terminal_command`, …) while
tracecapture has **zero** files for that id because **hooks never ran** for
it. The “2 tool calls” were unrelated 1-event synthetic sessions.

```bash
# What Grok actually did in a session:
python3 - <<'PY'
import json, collections
p = ".../sessions/.../019f5fb9-.../events.jsonl"
c = collections.Counter()
for line in open(p):
    o = json.loads(line)
    if o.get("type") == "tool_started":
        c[o["tool_name"]] += 1
print(dict(c), "total", sum(c.values()))
PY

# What tracecapture recorded (may be empty / different ids):
ls ~/.grok/tracecapture/traces/
/tracecapture --session 019f5fb9-5c8f-71e3-8a24-b1aebfdfde21
```

### Hooks never fire / no traces after install (even with `--trust`)

**Root cause on Grok 0.2.x (verified on 0.2.101):** plugin discovery sets
`has_hooks=true` and `grok inspect` lists `file plugin: tracecapture`, but
runtime hook discovery only loads **global** (`~/.grok/hooks/*.json`) and
**project** hooks. Plugin `hooks/hooks.json` is **not** expanded into the
dispatcher (`total_hooks` stays at the global count; only
`hook_name=global/...` ever completes). greenlight/toolfidelity plugin
hooks are affected the same way.

**Fix:** `/tracecapture:init` installs a **global-hook bridge** at
`~/.grok/hooks/tracecapture.json` that calls this install’s
`scripts/record.sh` with absolute paths. Then **start a new Grok session**
(hooks load at session start only).

Checklist:

| Check | How |
|-------|-----|
| 1. Installed with trust | `grok plugin install . --trust` (without `--trust`, install aborts) |
| 2. **Enabled** | `grok plugin enable tracecapture` — or add `"tracecapture"` under `[plugins] enabled` in `~/.grok/config.toml` |
| 3. **Global bridge** | `ls ~/.grok/hooks/tracecapture.json` — re-run `/tracecapture:init` if missing |
| 4. **New session** | Quit and reopen Grok (or a new headless `-p` run). Mid-session install does not attach hooks |
| 5. Hooks visible | `/hooks` (or Ctrl+L → Hooks). Look for **global/tracecapture** on SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure, SubagentStart, SubagentStop, Stop, SessionEnd |
| 6. Capture not off | Config `enabled: true` (default). Env `TRACECAPTURE_ENABLED=0` disables writes |
| 7. Traces path | `$GROK_PLUGIN_DATA/traces/` or fallback `~/.grok/tracecapture/traces/` |

```bash
# Verify enablement + bridge
grep -A20 '\[plugins\]' ~/.grok/config.toml
ls -la ~/.grok/hooks/tracecapture.json

# After a tool-using turn in a fresh session:
ls -la "${GROK_PLUGIN_DATA:-$HOME/.grok/tracecapture}/traces/"
/tracecapture --session latest
```

**`--trust` vs enable vs bridge:**  
`--trust` allows the plugin to *be eligible*.  
`grok plugin enable` loads skills/commands.  
The **global-hook bridge** is what actually records on Grok 0.2.x until
plugin hooks are dispatched by the runtime.

**Sparse traces (only `tool_call`, no prompt/result):**  
Often means only some events fired, the session started before hooks loaded,
or you are inspecting a synthetic/partial session. Fix with a full restart
after init, then run a normal multi-tool turn and re-check.

### Slash commands work but recorder writes nothing

Commands (`/tracecapture`, `:report`) only **read** existing files. They do
not activate hooks. If inspect shows “No sessions found”:

1. Hooks never wrote (see table above — especially the global bridge).
2. You are looking at a different storage root than the hooks used  
   (`GROK_PLUGIN_DATA` vs `~/.grok/tracecapture` fallback).
3. `enabled: false` or deny-list filtered every tool.
4. You asked for a session id that never produced a `traces/<id>/` dir.

### `/hooks` empty for this plugin

- Plugin not in `[plugins] enabled`.
- Session not restarted after install.
- Only the **plugin** row is empty while **global/tracecapture** is present —
  that is expected on 0.2.x; recording still works via the bridge.
- `disable_plugins = true` in `~/.grok/pager.toml` hides the UI (hooks may
  still run — check the traces dir).
- Debug:  
  `grok -p "use list_dir on ." --always-approve --debug-file /tmp/grok.log`  
  then inspect `/tmp/grok.log` for `total_hooks=` and `hook_name=global/tracecapture`.

### Hook command path / `GROK_PLUGIN_ROOT`

Plugin hooks inject `GROK_PLUGIN_ROOT` and `GROK_PLUGIN_DATA`. The bundled
`hooks/hooks.json` uses:

```text
"${GROK_PLUGIN_ROOT}/scripts/record.sh" <event>
```

If you fork the plugin and change paths, keep the command relative to the
plugin root and executable (`chmod +x scripts/record.sh`). Nested shell
defaults like `${GROK_PLUGIN_ROOT:-${CLAUDE_PLUGIN_ROOT}}` are **not** used
in `hooks.json` (Grok’s expander may not nest defaults the way bash does).

### Manual smoke (does not need a live Grok session)

```bash
export GROK_PLUGIN_ROOT="$PWD"
export GROK_PLUGIN_DATA="/tmp/tracecapture-smoke"
export GROK_SESSION_ID="manual-smoke"
./tests/smoke.sh
```

### Reinstall clean

```bash
grok plugin uninstall tracecapture --confirm
grok plugin install . --trust
grok plugin enable tracecapture
# start a brand-new Grok session, then:
/hooks
/tracecapture:init
```

## License

Apache-2.0 © nooscraft
