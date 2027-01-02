#!/usr/bin/env bash
#
# test-rrun.sh -- offline tests for rrun.sh and ropen.sh: the remote is a local bash that a stand-in ssh starts,
# in a tmux server of its own (TMUX_TMPDIR points into the temp directory).
#
# Run:  bash scripts/test-rrun.sh   (exit 0 = all pass)

set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PASS=0 FAIL=0
_ok()  { PASS=$((PASS+1)); printf 'PASS: %s\n' "$1"; }
_bad() { FAIL=$((FAIL+1)); printf 'FAIL: %s\n' "$1"; }
eq()   { if [ "$2" = "$3" ]; then _ok "$1"; else _bad "$1 (want [$3] got [$2])"; fi; }
has()  { if grep -qF -- "$3" <<<"$2"; then _ok "$1"; else _bad "$1 (no [$3] in: $2)"; fi; }

T=$(mktemp -d); export TMUX_TMPDIR=$T; unset TMUX
trap 'tmux -L t kill-server 2>/dev/null; rm -rf "$T"' EXIT
mkdir "$T/bin"; printf '#!/bin/sh\nexec bash --norc --noprofile\n' >"$T/bin/ssh"; chmod +x "$T/bin/ssh"
export PATH="$T/bin:$PATH"
H=$(hostname -s)
rrun() { "$HERE/rrun.sh" "$@"; }

"$HERE/ropen.sh" t S "$H"; eq "ropen: returns once the shell answers" $? 0
"$HERE/ropen.sh" t S "$H" 2>/dev/null; eq "ropen: refuses a name that exists" $? 2

# ---------------------------------------------------------------- the command as an argument
out=$(rrun t S "$H" 20 "echo \"a 'b' !\"; exit 7" </dev/null); eq "argument: output and status" "$?:$out" "7:a 'b' !"
rrun t S elsewhere 20 true 2>/dev/null; eq "argument: the pane is on another host" $? 3
rrun t none "$H" 20 true 2>/dev/null; eq "argument: no such session" $? 2

# ---------------------------------------------------------------- the command on stdin
cat >"$T/s.sh" <<'E'
x="it's"
cat <<'I'
$x "q" !
I
echo "$x"; exit 5
E
want=$'5:$x "q" !\nit\'s'
out=$(rrun t S "$H" 20 <"$T/s.sh"); eq "stdin: a file, with quotes and a heredoc inside" "$?:$out" "$want"
out=$(rrun t S "$H" 20 <<<"$(cat "$T/s.sh")"); eq "stdin: a heredoc" "$?:$out" "$want"
out=$(cat "$T/s.sh" | rrun t S "$H" 20); eq "stdin: a pipe" "$?:$out" "$want"

usage() { # <name> <most seconds> <rc> <output>
  eq "$1: exit 2" "$3" 2; has "$1: says so" "$4" "rrun: no command"
  if [ "$SECONDS" -le "$2" ]; then _ok "$1: within $2 s"; else _bad "$1: took $SECONDS s"; fi
}
SECONDS=0; out=$(rrun t S "$H" 20 2>&1 </dev/null); usage "stdin /dev/null" 2 $? "$out"
mkfifo "$T/p"; exec 9<>"$T/p"
SECONDS=0; out=$(rrun t S "$H" 20 2>&1 <&9); usage "stdin a pipe nobody writes to" 8 $? "$out"
echo 'echo half' >&9
SECONDS=0; out=$(rrun t S "$H" 20 2>&1 <&9); usage "stdin a pipe left open after a line" 8 $? "$out"
exec 9>&-
SECONDS=0; out=$(rrun t S "$H" uptime 2>&1 <"$T/s.sh"); usage "a command where the timeout belongs" 2 $? "$out"
SECONDS=0; tmux -L t new-session -d -s tty "'$HERE/rrun.sh' t S $H 20 2>'$T/tty'; echo \$? >'$T/rc'"
until [ -s "$T/rc" ] || [ "$SECONDS" -gt 5 ]; do sleep 0.2; done
usage "stdin a terminal" 2 "$(cat "$T/rc")" "$(cat "$T/tty")"

# ---------------------------------------------------------------- two arguments: the pane
rrun t S "$H" 20 'seq 101 130' >/dev/null
out=$(rrun t S); eq "pane: 20 lines, exit 0" "$?:$(wc -l <<<"$out")" 0:20
has "pane: its last lines" "$out" 130
eq "pane: none blank" "$(grep -c '^ *$' <<<"$out")" 0
out=$(rrun t none 2>&1); eq "pane: no such session" "$?:$out" "2:rrun: no tmux session =none: on socket t"
rrun >/dev/null 2>&1; eq "no arguments: usage" $? 2
rrun t S "$H" >/dev/null 2>&1; eq "three arguments: usage" $? 2

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
