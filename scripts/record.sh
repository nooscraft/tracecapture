#!/bin/sh
# record.sh — tracecapture hot path. ALWAYS exits 0. Never blocks the app.
#
# Usage: record.sh <event_kind>
# Reads hook JSON from stdin.
#
# For PreToolUse, emits {"decision":"allow"} so we never deny by accident.
# Production safety: every failure path exits 0.

set +e
# Do not use set -u / set -e — fail-open is the contract.

EVENT_KIND="${1:-auto}"
ROOT="${GROK_PLUGIN_ROOT:-${CLAUDE_PLUGIN_ROOT:-}}"
if [ -z "$ROOT" ]; then
  ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
fi

# PreToolUse: always allow (emit before any work so a crash still allowed...
# actually stdout after crash is fine since Grok fail-opens; still emit allow).
emit_allow_if_needed() {
  case "$EVENT_KIND" in
    pre_tool|pre_tool_use|PreToolUse)
      printf '%s\n' '{"decision":"allow"}'
      ;;
  esac
}

# Read stdin fully (may be empty)
INPUT=$(cat 2>/dev/null)
# Keep a copy for python via env is unsafe for large payloads; use temp file.
TMP=
cleanup() {
  [ -n "$TMP" ] && [ -f "$TMP" ] && rm -f "$TMP" 2>/dev/null
}
# trap may fail in weird shells — ignore
trap cleanup EXIT HUP INT TERM 2>/dev/null

if command -v python3 >/dev/null 2>&1; then
  TMP=$(mktemp 2>/dev/null || echo "/tmp/tracecapture.$$.$EVENT_KIND.in")
  # Write input atomically-ish
  printf '%s' "$INPUT" > "$TMP" 2>/dev/null
  python3 "$ROOT/scripts/record.py" "$EVENT_KIND" < "$TMP" 2>/dev/null
  RC=$?
  # ignore RC — always 0 out
  emit_allow_if_needed
  exit 0
fi

# --- python3 absent: minimal raw record (no redaction engine) ---
DATA="${GROK_PLUGIN_DATA:-${CLAUDE_PLUGIN_DATA:-}}"
if [ -z "$DATA" ]; then
  DATA="${HOME}/.grok/tracecapture"
fi
TRACES="${DATA}/traces"
SID="${GROK_SESSION_ID:-unknown}"
# sanitize session id roughly
SID=$(printf '%s' "$SID" | tr -c 'A-Za-z0-9._-' '_' | cut -c1-128)
DIR="${TRACES}/${SID}"
mkdir -p "$DIR" 2>/dev/null || {
  emit_allow_if_needed
  exit 0
}
TS=$(date -u +"%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || date)
# Single-line append; strip newlines from raw to keep JSONL well-formed-ish
RAW=$(printf '%s' "$INPUT" | tr '\n' ' ' | cut -c1-2048)
# Escape quotes minimally
RAW_ESC=$(printf '%s' "$RAW" | sed 's/\\/\\\\/g; s/"/\\"/g')
printf '{"ts":"%s","session_id":"%s","type":"raw","kind":"%s","raw":"%s","note":"python3 absent; minimal capture"}\n' \
  "$TS" "$SID" "$EVENT_KIND" "$RAW_ESC" >> "$DIR/events.jsonl" 2>/dev/null

emit_allow_if_needed
exit 0
