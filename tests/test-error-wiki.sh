#!/usr/bin/env bash
# error-wiki.py: a matching tool result gets its page once per session; anything else gets nothing.
set -euo pipefail
H="$(cd "$(dirname "$0")/.." && pwd)/hooks/error-wiki.py"
export XDG_CACHE_HOME=$(mktemp -d); trap 'rm -rf "$XDG_CACHE_HOME"' EXIT
fail=0
check() { # name, expected substring ('' = no output), hook input
  out=$(printf '%s' "$3" | python3 "$H")
  if [ -z "$2" ] && [ -n "$out" ] || [ -n "$2" ] && ! grep -qF "$2" <<<"$out"; then echo "FAIL $1: $out"; fail=1; else echo "PASS $1"; fi
}
miss='{"session_id":"s1","hook_event_name":"PostToolUseFailure","error":"Exit code 1\nModuleNotFoundError: No module named '"'"'numpy'"'"'"}'
check "missing numpy" "error-wiki/python-missing-module" "$miss"
check "same page twice in a session" "" "$miss"
check "argparse error on exit 0" "error-wiki/cli-usage-error" '{"session_id":"s1","hook_event_name":"PostToolUse","tool_response":{"stdout":"usage: x.py [-h] mode\nx.py: error: the following arguments are required: mode\n"}}'
check "sed script error" "" '{"session_id":"s2","hook_event_name":"PostToolUseFailure","error":"sed: -e expression #1, char 1: unknown command: `,'"'"'"}'
check "plain success" "" '{"session_id":"s3","hook_event_name":"PostToolUse","tool_response":{"stdout":"ok"}}'
check "bad input" "" 'not json'
exit $fail
