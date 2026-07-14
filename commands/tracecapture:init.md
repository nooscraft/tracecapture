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

1. Confirm hooks are loaded: `/hooks` or `Ctrl+L` → Hooks tab. Look for
   **tracecapture** handlers on `SessionStart`, `UserPromptSubmit`, `PreToolUse`,
   `PostToolUse`, `PostToolUseFailure`, `Stop`, `SessionEnd`.
2. If hooks are missing, reinstall with trust:
   `grok plugin install . --trust` then `grok plugin enable tracecapture`.
3. Privacy one-liner (always print):

   > **Privacy:** tracecapture records real session content (prompts, tool args,
   > optionally results) to **local disk only**. Nothing is sent over the network.
   > Set `enabled: false` or `capture_level: "metadata"` to reduce capture. See ACCESS.md.

4. Point the user at config:
   - `$GROK_PLUGIN_DATA/tracecapture.config.json`
   - or workspace `tracecapture.config.json`

Default `capture_level` is **`args`** (redacted args, no result bodies).
