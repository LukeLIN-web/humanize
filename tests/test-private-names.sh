#!/usr/bin/env bash
#
# Tests for .githooks/private-names.py through the two hooks that run it, in a throwaway repo.
#
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PASS=0 FAIL=0
_ok()  { PASS=$((PASS+1)); printf 'PASS: %s\n' "$1"; }
_bad() { FAIL=$((FAIL+1)); printf 'FAIL: %s\n' "$1"; }
eq()   { if [ "$2" = "$3" ]; then _ok "$1"; else _bad "$1 (want [$3] got [$2])"; fi; }
has()  { if grep -qF -- "$3" <<<"$2"; then _ok "$1"; else _bad "$1 (no [$3] in: $2)"; fi; }

T=$(cd "$(mktemp -d)" && pwd); trap 'rm -rf "$T"' EXIT
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE
cd "$T" && git init -q . && git config user.name t && git config user.email t@example.com || exit 2
git config core.hooksPath "$ROOT/.githooks"
try() { git add -A; out=$(git commit -qm "$1" 2>&1); rc=$?; }   # <message>: commit everything

echo "secretproj on box7" >old.txt; try "from secretproj"; eq "a clone with no list checks nothing" "$rc:$out" "0:"

printf '# names\nsecretproj\nre:box[0-9]+\n' >.git/info/private-patterns
echo "a line" >a.txt; try "a plain change"; eq "clean: passes and says nothing" "$rc:$out" "0:"
try_msg() { git commit -q --allow-empty -m "$1" >/dev/null 2>&1; echo $?; }
eq "a name in the message" "$(try_msg "fix (secretproj-w12)")" 1
eq "  in capitals" "$(try_msg "fix SecretProj")" 1
eq "  right against Chinese" "$(try_msg "在secretproj里、用box7跑")" 1
eq "  on a later line that starts with #" "$(try_msg $'fix\n\n#12 of secretproj')" 1
eq "  inside a longer word: not the name" "$(try_msg "secretprojector")" 0
eq "  a placeholder instead" "$(try_msg "fix (<project>-w12) on <host>")" 0
out=$(git commit --allow-empty -m $'fix\n\nseen on box7' 2>&1); has "  says which line and which name" "$out" "commit message line 3: box7"

echo "用box7跑" >>a.txt; try x; eq "a name in an added line" "$rc" 1; has "  says where" "$out" "a.txt:2: box7"
git reset -q; echo ok >b.txt; git add b.txt; git commit -qm b -- b.txt; eq "  in the work tree only: another file still commits" "$?" 0
git checkout -q a.txt; : >old.txt; try "drop it"; eq "a line that takes the name out passes" "$rc" 0
echo x >secretproj.md; try x; eq "a new file named so" "$rc" 1; has "  says so" "$out" "file name secretproj.md: secretproj"; git reset -q; rm secretproj.md

echo othername >"$T.list"; ln -s "$T.list" .git/info/private-patterns-shared
eq "a second list counts too" "$(try_msg "about othername")" 1
rm "$T.list"; eq "a list whose file is gone stops the commit" "$(try_msg "a plain change")" 1

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
