---
name: tracecapture:init
description: >
  Scaffold tracecapture.config.json, confirm hook registration, and print a
  one-line privacy disclosure plus where traces will be written.
---

# /tracecapture:init — scaffold config

## Resolve plugin paths

```sh
ROOT="${GROK_PLUGIN_ROOT:-${CLAUDE_PLUGIN_ROOT:-}}"
DATA="${GROK_PLUGIN_DATA:-${CLAUDE_PLUGIN_DATA:-}}"
```

## Run

```sh
python3 "$ROOT/scripts/cli.py" init --workspace "$(pwd)"
```

## After init

`init` writes config **and** installs a **global-hook bridge** at
`~/.grok/hooks/tracecapture.json`. On Grok 0.2.x, plugin `hooks/hooks.json` is
discovered (`has_hooks=true`) but **not** dispatched at runtime — only global
and project hooks run. The bridge is required for recording.

1. Confirm the bridge file exists: `ls ~/.grok/hooks/tracecapture.json`.
2. **Start a new Grok session** (hooks load only at session start).
3. Confirm hooks are loaded: `/hooks` or `Ctrl+L` → Hooks tab. Look for
   **global/tracecapture** on `SessionStart`, `UserPromptSubmit`, `PreToolUse`,
   `PostToolUse`, `PostToolUseFailure`, `SubagentStart`, `SubagentStop`,
   `Stop`, `SessionEnd`.
4. If still missing: `grok plugin install . --trust` then
   `grok plugin enable tracecapture`, re-run `/tracecapture:init`, restart.
5. Privacy one-liner (always print):

   > **Privacy:** tracecapture records real session content (prompts, tool args,
   > optionally results) to **local disk only**. Nothing is sent over the network.
   > Set `enabled: false` or `capture_level: "metadata"` to reduce capture. See ACCESS.md.

6. Point the user at config:
   - `$GROK_PLUGIN_DATA/tracecapture.config.json`
   - or workspace `tracecapture.config.json`

Default `capture_level` is **`args`** (redacted args, no result bodies).

**Cannot backfill** an old session that never fired hooks — only new sessions
after the bridge + restart will appear under
`~/.grok/tracecapture/traces/<session-id>/`.
