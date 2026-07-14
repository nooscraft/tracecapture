#!/bin/sh
# End-to-end smoke: synthetic session, redaction, fail-open, concurrency, report.
set -e
ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
export GROK_PLUGIN_ROOT="$ROOT"
export GROK_PLUGIN_DATA="${TMPDIR:-/tmp}/tracecapture-smoke-$$"
export GROK_SESSION_ID="smoke-demo"
rm -rf "$GROK_PLUGIN_DATA"
mkdir -p "$GROK_PLUGIN_DATA"

echo "== unit: redact =="
python3 "$ROOT/tests/test_redact.py"

echo "== synthetic session =="
printf '%s' '{"sessionId":"smoke-demo","cwd":"'"$ROOT"'","model":"test-model","timestamp":"2026-07-14T12:00:00Z"}' \
  | "$ROOT/scripts/record.sh" session_start

printf '%s' '{"sessionId":"smoke-demo","prompt":"List files; read README; secret sk-abcdefghijklmnopqrstuvwxyz012345"}' \
  | "$ROOT/scripts/record.sh" user_prompt

printf '%s' '{"sessionId":"smoke-demo","toolName":"list_dir","toolUseId":"c1","toolInput":{"target_directory":"."},"timestamp":"2026-07-14T12:00:01Z"}' \
  | "$ROOT/scripts/record.sh" pre_tool

printf '%s' '{"sessionId":"smoke-demo","toolName":"list_dir","toolUseId":"c1","toolResponse":"ACCESS.md\nREADME.md\n","duration_ms":12}' \
  | "$ROOT/scripts/record.sh" post_tool

printf '%s' '{"sessionId":"smoke-demo","toolName":"read_file","toolUseId":"c2","toolInput":{"target_file":"README.md","api_key":"sk-abcdefghijklmnopqrstuvwxyz012345","password":"hunter2"}}' \
  | "$ROOT/scripts/record.sh" pre_tool

# oversized result at full level — switch via env for this one event by writing temp config
# Use capture_level full for result content test via TRACECAPTURE_CAPTURE_LEVEL
printf '%s' '{"sessionId":"smoke-demo","toolName":"read_file","toolUseId":"c2","toolResult":"'"$(python3 -c 'print("Z"*5000)')"'","duration_ms":40}' \
  | TRACECAPTURE_CAPTURE_LEVEL=full "$ROOT/scripts/record.sh" post_tool

printf '%s' '{"sessionId":"smoke-demo","toolName":"run_terminal_command","toolUseId":"c3","toolInput":{"command":"false"}}' \
  | "$ROOT/scripts/record.sh" pre_tool

printf '%s' '{"sessionId":"smoke-demo","toolName":"run_terminal_command","toolUseId":"c3","error":"exit 1","errorMessage":"exit 1","duration_ms":3}' \
  | "$ROOT/scripts/record.sh" post_tool_failure

# subagent lifecycle + tagged tool call
printf '%s' '{"sessionId":"smoke-demo","subagentId":"sa-explore-1","subagentType":"explore","description":"find hooks"}' \
  | "$ROOT/scripts/record.sh" subagent_start

printf '%s' '{"sessionId":"smoke-demo","subagentId":"sa-explore-1","toolName":"grep","toolUseId":"c4","toolInput":{"pattern":"SubagentStart"}}' \
  | "$ROOT/scripts/record.sh" pre_tool

printf '%s' '{"sessionId":"smoke-demo","subagentId":"sa-explore-1","toolName":"grep","toolUseId":"c4","toolResponse":"ok","duration_ms":8}' \
  | "$ROOT/scripts/record.sh" post_tool

printf '%s' '{"sessionId":"smoke-demo","subagentId":"sa-explore-1","subagentType":"explore","status":"completed","duration_ms":120}' \
  | "$ROOT/scripts/record.sh" subagent_stop

# parent spawn_subagent tool (secondary count signal)
printf '%s' '{"sessionId":"smoke-demo","toolName":"spawn_subagent","toolUseId":"c5","toolInput":{"subagent_type":"plan","description":"design fix","prompt":"plan it"}}' \
  | "$ROOT/scripts/record.sh" pre_tool

printf '%s' '{"sessionId":"smoke-demo","toolName":"spawn_subagent","toolUseId":"c5","toolResponse":"subagent_id=019f5fb9-5c8f-71e3-8a24-b1aebfdfde99","duration_ms":5}' \
  | "$ROOT/scripts/record.sh" post_tool

printf '%s' '{"sessionId":"smoke-demo","last_assistant_message":"Listed files and read README."}' \
  | "$ROOT/scripts/record.sh" stop

printf '%s' '{"sessionId":"smoke-demo"}' \
  | "$ROOT/scripts/record.sh" session_end

EVENTS="$GROK_PLUGIN_DATA/traces/smoke-demo/events.jsonl"
echo "== events.jsonl =="
cat "$EVENTS"
echo

echo "== checks: redaction =="
grep -q '«redacted:' "$EVENTS"
# raw sk- key must not appear in args
if grep -q 'sk-abcdefghijklmnopqrstuvwxyz012345' "$EVENTS"; then
  echo "FAIL: secret not redacted" >&2
  exit 1
fi
grep -q '«redacted:password»\|«redacted:api_key»\|«redacted:openai_key»' "$EVENTS"

echo "== checks: correlation =="
grep -q '"type":"prompt"' "$EVENTS"
grep -q '"type":"tool_call".*"call_id":"c1"\|"call_id":"c1".*"type":"tool_call"' "$EVENTS" || grep -q '"call_id":"c1"' "$EVENTS"
grep -q '"type":"tool_result"\|"type":"error"' "$EVENTS"
grep -q '"type":"assistant"' "$EVENTS"

echo "== checks: subagents =="
grep -q '"type":"subagent_start"' "$EVENTS"
grep -q '"type":"subagent_stop"' "$EVENTS"
grep -q '"agent_id":"sa-explore-1"' "$EVENTS"
grep -q '"agent_type":"explore"' "$EVENTS"
python3 "$ROOT/scripts/cli.py" report --session smoke-demo | tee /tmp/tc-smoke-report.txt
grep -q 'Subagents:' /tmp/tc-smoke-report.txt
grep -Eq 'started=1|count=1' /tmp/tc-smoke-report.txt
grep -q 'explore' /tmp/tc-smoke-report.txt

echo "== checks: fail-open on read-only storage =="
RO="${GROK_PLUGIN_DATA}/readonly-traces"
mkdir -p "$RO"
chmod a-w "$RO"
# point storage_dir at read-only
printf '%s\n' '{"enabled":true,"capture_level":"args","storage_dir":"'"$RO"'"}' > "$GROK_PLUGIN_DATA/tracecapture.config.json"
# must exit 0
printf '%s' '{"sessionId":"ro-test","toolName":"list_dir","toolInput":{}}' \
  | "$ROOT/scripts/record.sh" pre_tool
echo "fail-open ok (exit $?)"
chmod u+w "$RO"

# restore default config (no storage_dir override)
rm -f "$GROK_PLUGIN_DATA/tracecapture.config.json"

echo "== checks: enabled false =="
printf '%s\n' '{"enabled":false}' > "$GROK_PLUGIN_DATA/tracecapture.config.json"
BEFORE=$(wc -c < "$EVENTS")
printf '%s' '{"sessionId":"smoke-demo","prompt":"should not record"}' \
  | "$ROOT/scripts/record.sh" user_prompt
AFTER=$(wc -c < "$EVENTS")
if [ "$BEFORE" != "$AFTER" ]; then
  echo "FAIL: enabled:false still wrote" >&2
  exit 1
fi
echo "enabled:false ok"
rm -f "$GROK_PLUGIN_DATA/tracecapture.config.json"

echo "== checks: metadata level omits args =="
printf '%s\n' '{"enabled":true,"capture_level":"metadata"}' > "$GROK_PLUGIN_DATA/tracecapture.config.json"
export GROK_SESSION_ID="meta-demo"
printf '%s' '{"sessionId":"meta-demo","prompt":"secret text"}' | "$ROOT/scripts/record.sh" user_prompt
printf '%s' '{"sessionId":"meta-demo","toolName":"read_file","toolUseId":"m1","toolInput":{"target_file":"x"}}' \
  | "$ROOT/scripts/record.sh" pre_tool
META="$GROK_PLUGIN_DATA/traces/meta-demo/events.jsonl"
if grep -q '"args"' "$META"; then
  echo "FAIL: metadata level wrote args" >&2
  exit 1
fi
if grep -q 'secret text' "$META"; then
  echo "FAIL: metadata level wrote prompt body" >&2
  exit 1
fi
echo "metadata level ok"
rm -f "$GROK_PLUGIN_DATA/tracecapture.config.json"
export GROK_SESSION_ID="smoke-demo"

echo "== concurrency =="
export GROK_SESSION_ID="concurrent-demo"
i=0
while [ $i -lt 20 ]; do
  printf '%s' '{"sessionId":"concurrent-demo","toolName":"read_file","toolUseId":"p'"$i"'","toolInput":{"n":'"$i"'}}' \
    | "$ROOT/scripts/record.sh" pre_tool &
  i=$((i + 1))
done
wait
CONC="$GROK_PLUGIN_DATA/traces/concurrent-demo/events.jsonl"
# every line must be valid JSON
python3 -c '
import json,sys
p=sys.argv[1]
n=0
with open(p) as f:
    for line in f:
        line=line.strip()
        if not line: continue
        json.loads(line)
        n+=1
print("concurrent lines ok:", n)
assert n >= 20
' "$CONC"

echo "== inspect =="
python3 "$ROOT/scripts/cli.py" inspect --session smoke-demo

echo "== report =="
python3 "$ROOT/scripts/cli.py" report --session smoke-demo --json "$GROK_PLUGIN_DATA/report.json"

echo "== export toolfidelity =="
python3 "$ROOT/scripts/cli.py" export --session smoke-demo --to toolfidelity --out "$GROK_PLUGIN_DATA/export-tf"
test -f "$GROK_PLUGIN_DATA/export-tf/cases.jsonl"
python3 -c 'import json,sys; json.loads(open(sys.argv[1]).readline())' "$GROK_PLUGIN_DATA/export-tf/cases.jsonl"
echo "export ok"

echo
echo "SMOKE PASS"
echo "events: $EVENTS"
echo "report: $GROK_PLUGIN_DATA/report.json"
echo "data:   $GROK_PLUGIN_DATA"
