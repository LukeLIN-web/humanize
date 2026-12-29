#!/usr/bin/env bash
# The checks CI runs on a push, on the committed HEAD, for push-shared-main.sh --gate:
#
#   bash skills/todo-dispatch/scripts/push-shared-main.sh --gate 'bash tests/push-gate.sh'
#
# They run in a clone, not in the worktree the gate starts in: in a linked worktree the hooks take the
# worktree for the project (hooks/lib/project-root.sh), and the suites that set CLAUDE_PROJECT_DIR fail.
set -uo pipefail

main=$(cd "$(git rev-parse --git-common-dir)/.." && pwd)   # the checkout that has node_modules
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git clone -q "$main" "$tmp/repo" && git -C "$tmp/repo" checkout -q --detach "$(git rev-parse HEAD)" || exit 1
cd "$tmp/repo" || exit 1
ln -s "$main/node_modules" node_modules

(npm run -s typecheck && npm test) >"$tmp/node.log" 2>&1 &
node=$!
rc=0
find . -name '*.sh' -type f -print0 | xargs -0 -n1 bash -n || rc=1
./tests/run-all-tests.sh >"$tmp/shell.log" 2>&1 || { rc=1; grep -a 'FAILED:\|FAIL' "$tmp/shell.log" | tail -n 30; }
wait "$node" || { rc=1; tail -n 30 "$tmp/node.log"; }
exit $rc
