#!/usr/bin/env bash
#
# test-launch-head.sh -- offline tests for launch-head.sh: launch scripts that source it, in a temp dir.
#
# Run:  bash scripts/test-launch-head.sh   (exit 0 = all pass)

set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PASS=0 FAIL=0
_ok()  { PASS=$((PASS+1)); printf 'PASS: %s\n' "$1"; }
_bad() { FAIL=$((FAIL+1)); printf 'FAIL: %s\n' "$1"; }
eq()   { if [ "$2" = "$3" ]; then _ok "$1"; else _bad "$1 (want [$3] got [$2])"; fi; }
has()  { if grep -qE -- "$3" <<<"$2"; then _ok "$1"; else _bad "$1 (no [$3] in: $2)"; fi; }
hasnt() { if grep -qE -- "$3" <<<"$2"; then _bad "$1 ([$3] in: $2)"; else _ok "$1"; fi; }

T=$(cd "$(mktemp -d)" && pwd); trap 'rm -rf "$T"' EXIT
unset MODE
H=$(hostname -s)
L="$T/a launch"; mkdir "$L"; cp "$HERE/launch-head.sh" "$L"

# script <name> <lines after the source line> [lines before it]: a launch script as run.sh writes it
script() { printf '%s\n' '#!/usr/bin/env bash' 'set -euo pipefail' "${3:-}" 'source "$(dirname "$0")/launch-head.sh"' "$2" >"$L/$1"; }

# ---------------------------------------------------------------- a run that ends well, started from elsewhere by a relative path
script run.sh 'cd /; echo out; echo err >&2; echo "here=$HERE ev=$EV log=$LOG"'
out=$(cd "$T" && bash "a launch/run.sh" x y 2>&1); eq "ok: exit code" "$?" 0
eq "ok: nothing on the terminal" "$out" ""
log=$(cat "$L/logs/run.$H.log")
has "ok: START first, with host, pgid and arguments" "$(head -1 <<<"$log")" "^START .* host=$H pgid=[0-9]+ pid=[0-9]+ mode=- args=x y$"
has "ok: stdout and stderr in the log" "$(tr '\n' ' ' <<<"$log")" "out err "
has "ok: HERE and EV are the script's directory, absolute, after a cd" "$log" "^here=$L ev=$L log=$L/logs/run.$H.log$"
has "ok: EXITED last in the log" "$(tail -1 <<<"$log")" "^EXITED rc=0 "
has "ok: EXITED in the mark" "$(cat "$L/logs/run.$H.EXITED")" "^EXITED rc=0 "

# ---------------------------------------------------------------- a resume appends, and does not read as done
script run.sh 'cp "$MARK" "$HERE/mark.while.running"; exit 3'
bash "$L/run.sh"; eq "resume: the script's own exit code" "$?" 3
eq "resume: the mark is empty while it runs" "$(wc -c <"$L/mark.while.running")" 0
eq "resume: the log keeps the first run" "$(grep -c '^START ' "$L/logs/run.$H.log")" 2
has "resume: rc=3 in the mark" "$(cat "$L/logs/run.$H.EXITED")" "^EXITED rc=3 "

# ---------------------------------------------------------------- failures: set -e, set -u, a signal to the group
script run.sh 'false; echo not reached'
bash "$L/run.sh"; has "set -e: rc=1" "$(cat "$L/logs/run.$H.EXITED")" "^EXITED rc=1 "
script run.sh 'echo "$no_such_variable"'
bash "$L/run.sh"; hasnt "set -u: not rc=0" "$(cat "$L/logs/run.$H.EXITED")" "rc=0"
script run.sh 'touch "$HERE/up"; sleep 30'
for sig in TERM:143 INT:130 HUP:129; do
  # a script's background jobs start with SIGINT ignored, which bash cannot undo with trap
  rm -f "$L/up"; setsid env --default-signal=INT bash "$L/run.sh" & P=$!
  for _ in $(seq 50); do [ -e "$L/up" ] && break; sleep 0.1; done
  pg=$(tail -1 "$L/logs/run.$H.log" | sed 's/.* pgid=\([0-9]*\) .*/\1/')
  kill -"${sig%:*}" -- "-$pg"; wait $P; rc=$?
  eq "$sig: exit code" "$rc" "${sig#*:}"
  has "$sig: the mark has it, not rc=0" "$(cat "$L/logs/run.$H.EXITED")" "^EXITED rc=${sig#*:} "
done

# ---------------------------------------------------------------- on_exit
# (sleep 0.3: a TERM in the first instant of a bash child, still with its parent's traps, is lost)
script run.sh 'sleep 30 & S=$!; echo $S >"$HERE/child"; sleep 0.3; exit 4' 'on_exit() { echo "on_exit $1"; kill $S; false; echo "after a failing command"; }'
bash "$L/run.sh"; eq "on_exit: exit code unchanged" "$?" 4
log=$(tail -3 "$L/logs/run.$H.log")
has "on_exit: called with the exit code" "$log" "^on_exit 4$"
has "on_exit: a failing command does not cut it short" "$log" "^after a failing command$"
has "on_exit: EXITED comes after it" "$(tail -1 <<<"$log")" "^EXITED rc=4 "
for _ in $(seq 50); do kill -0 "$(cat "$L/child")" 2>/dev/null || break; sleep 0.1; done   # until init reaps it
kill -0 "$(cat "$L/child")" 2>/dev/null; eq "on_exit: the child it stops is gone" "$?" 1
script run.sh 'touch "$HERE/up2"; sleep 30' 'on_exit() { touch "$HERE/leaving"; sleep 1; echo "cleaned up"; }'
setsid bash "$L/run.sh" & P=$!
for _ in $(seq 50); do [ -e "$L/up2" ] && break; sleep 0.1; done
pg=$(tail -1 "$L/logs/run.$H.log" | sed 's/.* pgid=\([0-9]*\) .*/\1/')
kill -TERM -- "-$pg"
for _ in $(seq 50); do [ -e "$L/leaving" ] && break; sleep 0.1; done
kill -TERM "$pg"; wait $P
has "on_exit: a second TERM does not cut it short" "$(tail -2 "$L/logs/run.$H.log" | tr '\n' ' ')" "^cleaned up EXITED rc=143 "

# ---------------------------------------------------------------- a second start while the first runs; after a KILL; exec of itself
script two.sh 'touch "$HERE/up3"; sleep 3; echo first done' 'on_exit() { touch "$HERE/exit_ran.$$"; }'
bash "$L/two.sh" & P=$!
for _ in $(seq 50); do [ -e "$L/up3" ] && break; sleep 0.1; done
out=$(cd "$L" && bash two.sh 2>&1); eq "second start: refused" "$?" 3
has "second start: names the first" "$out" "pid $P of this script still runs"
eq "second start: the first one's mark is still empty" "$(wc -c <"$L/logs/two.$H.EXITED")" 0
eq "second start: one START in the log" "$(grep -c '^START ' "$L/logs/two.$H.log")" 1
eq "second start: on_exit is not called" "$(find "$L" -maxdepth 1 -name "exit_ran*" | wc -l)" 0
wait $P; has "second start: the first writes its mark at its own end" "$(cat "$L/logs/two.$H.EXITED")" "^EXITED rc=0 "
bash "$L/two.sh"; eq "second start: once the first is done it runs" "$?" 0
rm -f "$L/up3"; bash "$L/two.sh" 2>/dev/null & P=$!
for _ in $(seq 50); do [ -e "$L/up3" ] && break; sleep 0.1; done
kill -KILL $P; wait $P 2>/dev/null
out=$(bash "$L/two.sh" 2>&1); eq "after a KILL (empty mark, no process): runs" "$?:$out" "0:"
script again.sh 'if [ -z "${AGAIN:-}" ]; then AGAIN=1 exec bash "$HERE/again.sh"; fi; echo second time'
bash "$L/again.sh"; eq "a script that execs itself after sourcing: runs" "$?" 0
eq "a script that execs itself after sourcing: two STARTs" "$(grep -c '^START ' "$L/logs/again.$H.log")" 2

# ---------------------------------------------------------------- LAUNCH_ONCE
script once.sh '[ -e "$HERE/ok" ]; echo worked' 'LAUNCH_ONCE=1'
bash "$L/once.sh"; eq "once: the first start runs" "$?" 1
touch "$L/ok"; bash "$L/once.sh"; eq "once: after an end that was not rc=0 it runs again" "$?" 0
cp "$L/logs/once.$H.EXITED" "$T/mark.before"; cp "$L/logs/once.$H.log" "$T/log.before"
out=$(bash "$L/once.sh" 2>&1); eq "once: after rc=0 refused" "$?" 3
has "once: says why" "$out" "already ended with rc=0"
cmp -s "$T/mark.before" "$L/logs/once.$H.EXITED"; eq "once: the mark is as it was" "$?" 0
cmp -s "$T/log.before" "$L/logs/once.$H.log"; eq "once: the log is as it was" "$?" 0

# ---------------------------------------------------------------- ended <log>: is the launch over?
over() { printf "$1" >"$T/x.log"; bash "$HERE/launch-head.sh" ended "$T/x.log"; eq "ended: $2" "$?" "$3"; }
over 'LAUNCH_START a t\nLAUNCH_END rc=0 t\n' "LAUNCH_END" 0
over 'START a pid=1 t\nEXITED rc=1 t\n' "EXITED, whatever the code" 0
over 'START a pid=1 t\nEXITED rc=0 t\n[gpu_hold] 09:40:00 GPU 5: holding\n' "a line of gpu_hold.py after the end" 0
over 'LAUNCH_START a t\nLAUNCH_END rc=1 t\nLAUNCH_START a t\nstep 1\n' "launched again, still running" 1
over 'START a pid=1 t\nEXITED rc=0 t\nLAUNCH next.sh\n' "handed over to the next script" 1
over 'START a pid=1 t\nLAUNCH_ENDED early\n' "a word that only begins like a mark" 1
over '' "an empty log" 1
bash "$HERE/launch-head.sh" ended "$T/none.log" 2>/dev/null; [ $? -ne 0 ] && _ok "ended: no such log is not done" || _bad "ended: no such log is not done"

# ---------------------------------------------------------------- --help, only when run
out=$(bash "$HERE/launch-head.sh" --help 2>/dev/null); eq "--help: exit 0" "$?" 0
has "--help: what it sets" "$out" "MARK  .*EXITED"; has "--help: to its last paragraph" "$out" "launch-head.sh ended <log>"
hasnt "--help: none of the code" "$out" "BASH_SOURCE|shellcheck"
script run.sh 'echo body'
bash "$L/run.sh" --help >/dev/null; has "a launch script that gets --help itself still runs" "$(tail -2 "$L/logs/run.$H.log")" "^body$"

# ---------------------------------------------------------------- MODE
script run.sh 'echo sample >"$EV/cpu.txt"' 'MODE=$1'
bash "$L/run.sh" smoke; bash "$L/run.sh" full
for m in smoke full; do
  has "MODE=$m: log and mark under $m/" "$(cat "$L/$m/logs/run.$H.EXITED")" "^EXITED rc=0 "
  has "MODE=$m: named in START" "$(head -1 "$L/$m/logs/run.$H.log")" " mode=$m "
  [ -s "$L/$m/cpu.txt" ] && _ok "MODE=$m: EV is $m/" || _bad "MODE=$m: EV is $m/"
done
out=$(bash "$L/run.sh" smoek 2>&1); eq "MODE: a typo stops it" "$?" 2
has "MODE: and says so" "$out" "MODE=smoek"
[ ! -e "$L/smoek" ] && _ok "MODE: no directory for the typo" || _bad "MODE: no directory for the typo"

# ---------------------------------------------------------------- two scripts of one launch; a chain; watch-job.py reads the mark
script serve.sh 'sleep 3'
script chain.sh 'bash "$HERE/row.sh" && bash "$HERE/eval.sh"'
script row.sh 'echo row'
script eval.sh 'exit 5'
bash "$L/serve.sh" & P=$!
bash "$L/chain.sh"; eq "chain: the failing part's code" "$?" 5
eq "chain: another script still running keeps its own mark empty" "$(wc -c <"$L/logs/serve.$H.EXITED")" 0
has "chain: the chain's mark" "$(cat "$L/logs/chain.$H.EXITED")" "^EXITED rc=5 "
wait $P
out=$(python3 -I "$HERE/watch-job.py" --log "$L/logs/chain.*.log" --done "test -s '$L/logs/chain.$H.EXITED'" --every 0.2 --for 5)
eq "watch-job: --done on the mark" "$?" 0
has "watch-job: DONE" "$out" "^DONE: "

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
