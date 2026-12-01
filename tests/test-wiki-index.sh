#!/usr/bin/env bash
# wiki-index.py: a tool call gets one pointer line per doc it touches, once per session; never the doc's text.
set -euo pipefail
H="$(cd "$(dirname "$0")/.." && pwd)/hooks/wiki-index.py"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export XDG_CACHE_HOME=$T/cache HOME=$T/home
mkdir -p "$T/proj/.claude/skills/demo/scripts" "$T/proj/.claude/skills/demo/references" "$HOME"
printf 'x\nrun `scripts/go.py`\n' > "$T/proj/.claude/skills/demo/SKILL.md"
printf 'a\nb\ngo.py prints the table\n' > "$T/proj/.claude/skills/demo/references/out.md"
touch "$T/proj/.claude/skills/demo/scripts/go.py"
fail=0
check() { # name, expected substring ('' = no output), hook input
  out=$(printf '%s' "$3" | python3 "$H")
  if [ -z "$2" ] && [ -n "$out" ] || [ -n "$2" ] && ! grep -qF -- "$2" <<<"$out"; then echo "FAIL $1: $out"; fail=1; else echo "PASS $1"; fi
}
go='{"session_id":"s0","hook_event_name":"PostToolUse","cwd":"'$T/proj'","tool_input":{"command":"S=.claude/skills/demo/scripts; python3 $S/go.py x"},"tool_response":{"stdout":"ok"}}'
check "skill script -> its doc lines" "SKILL.md:2; $T/proj/.claude/skills/demo/references/out.md:3" "$go"
check "same script again in the session" "" "$go"
miss='{"session_id":"s1","hook_event_name":"PostToolUseFailure","tool_input":{"command":"python3 -c 1"},"error":"Exit code 1\nModuleNotFoundError: No module named '"'"'numpy'"'"'"}'
check "missing numpy -> page path only" "wiki/python-missing-module.md" "$miss"
out=$(printf '%s' "${miss/s1/s9}" | python3 "$H"); grep -q "venv" <<<"$out" && { echo "FAIL page text injected: $out"; fail=1; } || echo "PASS page text not injected"
check "argparse error on exit 0" "wiki/cli-usage-error.md" '{"session_id":"s1","hook_event_name":"PostToolUse","tool_input":{"command":"x.py"},"tool_response":{"stdout":"usage: x.py [-h] mode\nx.py: error: the following arguments are required: mode\n"}}'
check "sed script error" "" '{"session_id":"s2","hook_event_name":"PostToolUseFailure","tool_input":{"command":"sed -e ,"},"error":"sed: -e expression #1, char 1: unknown command: `,'"'"'"}'
mkdir -p "$T/projects/k/memory"
printf -- "---\nname: disk-full\nmetadata:\n  type: project\n  match: 'No space left on device|^Exit code 125$'\n---\nbody\n" > "$T/projects/k/memory/disk-full.md"
printf -- "- [x](disk-full.md) match: anything\n" > "$T/projects/k/memory/MEMORY.md"
check "memory file's match key -> that file" "$T/projects/k/memory/disk-full.md" '{"session_id":"s4","hook_event_name":"PostToolUseFailure","transcript_path":"'$T/projects/k/s4.jsonl'","tool_input":{"command":"cp a b"},"error":"Exit code 1\ncp: error writing b: No space left on device"}'
check "memory without a transcript path" "" '{"session_id":"s5","hook_event_name":"PostToolUseFailure","tool_input":{"command":"cp a b"},"error":"cp: error writing b: No space left on device"}'
check "plain success" "" '{"session_id":"s3","hook_event_name":"PostToolUse","tool_input":{"command":"echo ok"},"tool_response":{"stdout":"ok"}}'
check "bad input" "" 'not json'
exit $fail
