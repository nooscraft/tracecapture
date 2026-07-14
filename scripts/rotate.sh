#!/bin/sh
# rotate.sh — opportunistic size rotation + retention prune. Always exits 0.
set +e
ROOT="${GROK_PLUGIN_ROOT:-${CLAUDE_PLUGIN_ROOT:-}}"
if [ -z "$ROOT" ]; then
  ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
fi
if command -v python3 >/dev/null 2>&1; then
  python3 "$ROOT/scripts/rotate.py" "$@" 2>/dev/null
fi
exit 0
