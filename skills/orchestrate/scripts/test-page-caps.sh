#!/usr/bin/env bash
#
# test-page-caps.sh -- offline tests for .githooks/pre-commit: the pages as they are now pass, one over its cap does not.
#
# Run:  bash scripts/test-page-caps.sh   (exit 0 = all pass)

set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
REF=skills/orchestrate/references

PASS=0 FAIL=0
_ok()  { PASS=$((PASS+1)); printf 'PASS: %s\n' "$1"; }
_bad() { FAIL=$((FAIL+1)); printf 'FAIL: %s\n' "$1"; }
eq()   { if [ "$2" = "$3" ]; then _ok "$1"; else _bad "$1 (want [$3] got [$2])"; fi; }
has()  { if grep -qE -- "$3" <<<"$2"; then _ok "$1"; else _bad "$1 (no [$3] in: $2)"; fi; }

T=$(cd "$(mktemp -d)" && pwd); trap 'rm -rf "$T"' EXIT
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE
cd "$T" && git init -q . && git config user.name t && git config user.email t@example.com || exit 2
git config core.hooksPath "$ROOT/.githooks"
mkdir -p "$REF" && echo base >other.txt && git add . && git commit -qm base || exit 2
grow() { head -c "$2" /dev/zero | tr '\0' x >"$REF/$1"; }   # <page> <bytes>

[ -x "$ROOT/.githooks/pre-commit" ] && _ok "the hook is executable" || _bad "the hook is executable"
pages=$(sed -n "s|^\(caps='\)\{0,1\}$REF/\([^ ]*\) [0-9]*'\{0,1\}\$|\2|p" "$ROOT/.githooks/pre-commit")
eq "every page it caps is there" "$(cd "$ROOT/$REF" && ls $pages 2>/dev/null | wc -l)" 4
(cd "$ROOT/$REF" && cp $pages "$T/$REF/")
git add . && out=$(git commit -qm "the pages as they are" 2>&1); eq "the pages as they are now fit" "$?:$out" "0:"

grow launch-kit.md 12800; out=$(git commit -qm x -- "$REF/launch-kit.md" 2>&1); eq "at the cap: passes" "$?" 0
grow launch-kit.md 12950; out=$(git commit -qm x -- "$REF/launch-kit.md" 2>&1); eq "over the cap, commit by path: refused" "$?" 1
has "over the cap: says by how much" "$out" "launch-kit.md is 12950 bytes, 150 over its cap of 12800"
echo more >>other.txt; git commit -qm x -- other.txt; eq "a page over its cap in the work tree only does not stop another file" "$?" 0
git add "$REF/launch-kit.md"; git commit -qm x >/dev/null 2>&1; eq "over the cap, staged: refused" "$?" 1
git reset -q; git rm -qf --cached "$REF/launch-kit.md"; git commit -qm x; eq "a page that is deleted passes" "$?" 0

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
