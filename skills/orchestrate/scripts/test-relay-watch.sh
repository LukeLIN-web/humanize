#!/usr/bin/env bash
#
# test-relay-watch.sh -- offline tests for relay-watch.sh with a fake watch.sh and a fake board.
#
# Run:  bash scripts/test-relay-watch.sh   (exit 0 = all pass)

set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RELAY="$HERE/relay-watch.sh"

PASS=0 FAIL=0
_ok()  { PASS=$((PASS+1)); printf 'PASS: %s\n' "$1"; }
_bad() { FAIL=$((FAIL+1)); printf 'FAIL: %s\n' "$1"; }
eq()   { if [ "$2" = "$3" ]; then _ok "$1"; else _bad "$1 (want [$3] got [$2])"; fi; }
has()  { if grep -qF -- "$3" <<<"$2"; then _ok "$1"; else _bad "$1 (no [$3] in: $2)"; fi; }
hasnt() { if grep -qF -- "$3" <<<"$2"; then _bad "$1 ([$3] in: $2)"; else _ok "$1"; fi; }

T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$T/board/scripts"
# the fake board-send.py records "<card>|<text>" per send
cat >"$T/board/scripts/board-send.py" <<EOF
import sys
open("$T/sent", "a").write(sys.argv[1] + "|" + sys.stdin.read().strip() + "\n")
EOF
export CLAUDE_BOARD_DIR="$T/board"

# a fake watch.sh that plays one canned round per run: rounds/<n> holds the output, rounds/<n>.rc the exit code
launch() {   # launch <dir> <round output>... ; each argument is "<rc>:<text>"
  local d=$1 n=0; shift
  rm -rf "$d"; mkdir -p "$d/rounds"
  for r in "$@"; do n=$((n+1)); printf '%b\n' "${r#*:}" >"$d/rounds/$n"; echo "${r%%:*}" >"$d/rounds/$n.rc"; done
  cat >"$d/watch.sh" <<'EOF'
D=$(dirname "$(readlink -f "$0")"); n=$(( $(cat "$D/runs" 2>/dev/null || echo 0) + 1 )); echo $n >"$D/runs"
echo "$*" >>"$D/args"
cat "$D/rounds/$n"; exit "$(cat "$D/rounds/$n.rc")"
EOF
}

# ---------------------------------------------------------------- a whole relay: alerts, EXPIRED, repeat, DONE
L=$T/job
launch "$L" '1:ALERT a\nEXPIRED after 10 min' '1:EXPIRED after 10 min' '1:ALERT b\nEXPIRED after 10 min' \
  '1:ALERT b\nEXPIRED after 10 min' '0:DONE: test -f x'
: >"$T/sent"
(cd "$L" && timeout 20 bash "$RELAY" watch.sh dispatcher '[job k]' full); rc=$?
eq "done: relay exits 0" "$rc" "0"
eq "done: watch.sh ran once per round, EXPIRED rounds again at once" "$(cat "$L/runs")" "5"
eq "done: phase argument first, --for 600 last" "$(head -1 "$L/args")" "full --for 600"
sent=$(cat "$T/sent")
eq "done: three sends (repeated text sent once)" "$(grep -c . <<<"$sent")" "3"
has "done: alert sent to the card after the title" "$sent" "dispatcher|[job k] ALERT a"
has "done: DONE line sent" "$sent" "dispatcher|[job k] DONE: test -f x"
hasnt "done: EXPIRED never sent" "$sent" "EXPIRED"
log=$(cat "$L"/relay.*.log)
has "done: log ends with RELAY_END" "$log" "RELAY_END done"
[ -s "$L/relay.pgid" ] && _ok "done: relay.pgid written" || _bad "done: relay.pgid written"

# ---------------------------------------------------------------- RELAY_START gives the command that starts it again
launch "$L" '0:DONE: first' '0:DONE: again'
: >"$T/sent"
(cd "$L" && timeout 20 bash "$RELAY" watch.sh dispatcher '[job k] a title' full)
cmd=$(grep -o 'restart: .*' "$L"/relay.*.log | head -1); cmd=${cmd#restart: }
has "restart: starts in the launch dir" "$cmd" "cd $L;"
has "restart: carries the board it found" "$cmd" "CLAUDE_BOARD_DIR=$CLAUDE_BOARD_DIR setsid"
(cd / && bash -c "$cmd")
for _ in $(seq 50); do grep -q again "$T/sent" && break; sleep 0.2; done
eq "restart: the same watch.sh arguments" "$(sed -n 2p "$L/args")" "full --for 600"
has "restart: the same card and title" "$(cat "$T/sent")" "dispatcher|[job k] a title DONE: again"

# ---------------------------------------------------------------- exit 2: send and stop
launch "$L" '2:NO_PID: 123 not running on this host'
: >"$T/sent"
(cd "$L" && timeout 20 bash "$RELAY" watch.sh dispatcher '[job k]'); rc=$?
eq "exit 2: relay exits 2" "$rc" "2"
has "exit 2: the line is sent" "$(cat "$T/sent")" "NO_PID: 123"

# ---------------------------------------------------------------- what watch.sh is given; the real watch-job.py with a --pid of another host
mkdir -p "$T/real"; echo "step 1" >"$T/real/job.log"
echo '{"host": "elsewhere", "offsets": {"job.log": 7}}' >"$T/real/watch.state"
cat >"$T/real/watch.sh" <<'EOF'
cd "$(dirname "$0")" || exit 2
echo "$WATCH_RELAY $WATCH_JOB" >>env
[ "$(wc -l <env)" -lt 3 ] || touch finished
exec python3 -I "${WATCH_JOB:-/no/such/watch-job.py}" --log '*.log' --pid 1 --state watch.state --done 'test -f finished' --every 0.2 "$@" --for 0
EOF
: >"$T/sent"
(cd "$T/real" && timeout 60 bash "$RELAY" watch.sh dispatcher '[job k]'); rc=$?
eq "relay env: WATCH_RELAY and the watch-job.py next to the relay" "$(sort -u "$T/real/env")" "1 $HERE/watch-job.py"
eq "foreign --pid: the relay goes on until --done" "$rc" "0"
eq "foreign --pid: only DONE is sent" "$(cat "$T/sent")" "dispatcher|[job k] DONE: test -f finished"
eq "foreign --pid: the log says once that it is ignored" "$(grep -c '^PID_IGNORED: 1 not on' "$T/real"/relay.*.log)" "1"

# ---------------------------------------------------------------- a crash (no EXPIRED): no immediate relaunch
launch "$L" '1:Traceback (most recent call last):' '1:Traceback (most recent call last):'
: >"$T/sent"
(cd "$L" && timeout 3 bash "$RELAY" watch.sh dispatcher '[job k]'); rc=$?
eq "crash: still waiting to retry when stopped" "$rc" "124"
eq "crash: watch.sh not relaunched within the pause" "$(cat "$L/runs")" "1"
has "crash: the traceback is sent" "$(cat "$T/sent")" "Traceback"

# ---------------------------------------------------------------- a send the board refuses: board-send's exit code logged
mkdir -p "$T/badboard/scripts"; printf 'import sys\nopen("%s/tries", "a").write("x")\nsys.exit(2)\n' "$T" >"$T/badboard/scripts/board-send.py"
launch "$L" '0:DONE: ok'
(cd "$L" && RELAY_RETRY_S=0 CLAUDE_BOARD_DIR="$T/badboard" timeout 20 bash "$RELAY" watch.sh dispatcher t)
has "send refused: board-send's exit code logged" "$(cat "$L"/relay.*.log)" "SEND_FAILED rc=2"
eq "send refused: five tries" "$(cat "$T/tries")" "xxxxx"

# ---------------------------------------------------------------- a send that fails once goes out on the second try
mkdir -p "$T/flaky/scripts"
cat >"$T/flaky/scripts/board-send.py" <<EOF
import os, sys
if not os.path.exists("$T/failed-once"):
    open("$T/failed-once", "w").close(); sys.exit(2)
open("$T/sent", "a").write(sys.argv[1] + "|" + sys.stdin.read().strip() + "\n")
EOF
launch "$L" '0:DONE: ok'
: >"$T/sent"
(cd "$L" && RELAY_RETRY_S=0 CLAUDE_BOARD_DIR="$T/flaky" timeout 20 bash "$RELAY" watch.sh dispatcher t)
eq "send fails once: sent once on the second try" "$(cat "$T/sent")" "dispatcher|t DONE: ok"
hasnt "send fails once: not logged as failed" "$(cat "$L"/relay.*.log)" "SEND_FAILED"

# ---------------------------------------------------------------- a second relay in the same directory is refused
mkdir -p "$T/two"; printf 'sleep 30; echo DONE: late; exit 0\n' >"$T/two/watch.sh"
(cd "$T/two" && setsid bash "$RELAY" watch.sh dispatcher first </dev/null >/dev/null 2>&1 &)
for _ in $(seq 50); do [ -s "$T/two/relay.pgid" ] && break; sleep 0.2; done
first=$(cat "$T/two/relay.pgid")
(cd "$T/two" && timeout 20 bash "$RELAY" watch.sh dispatcher second other); rc=$?
eq "second relay: exits 2" "$rc" "2"
eq "second relay: relay.pgid still the first's" "$(cat "$T/two/relay.pgid")" "$first"
has "second relay: the log says why and what to do" "$(cat "$T/two"/relay.*.log)" "RELAY_REFUSED: relay $first still watches"
kill -TERM -- "-$first" 2>/dev/null
for _ in $(seq 50); do grep -q RELAY_END "$T/two"/relay.*.log && break; sleep 0.2; done
has "stopped by TERM: the log says so" "$(tail -1 "$T/two"/relay.*.log)" "RELAY_END stopped by TERM"

# ---------------------------------------------------------------- board-send.py from the fleet config; none found
launch "$L" '0:DONE: ok'
printf 'board:\n  dir: %s\n' "$T/board" >"$T/fleet.yaml"
: >"$T/sent"
if python3 -c 'import yaml' 2>/dev/null; then
  (cd "$L" && CLAUDE_BOARD_DIR= HUMANIZE_FLEET_CONFIG="$T/fleet.yaml" timeout 20 bash "$RELAY" watch.sh dispatcher t); rc=$?
  eq "fleet config: relay finds board-send.py" "$rc" "0"
  has "fleet config: sent" "$(cat "$T/sent")" "dispatcher|t DONE: ok"
fi
out=$(cd "$L" && CLAUDE_BOARD_DIR="$T/none" timeout 20 bash "$RELAY" watch.sh dispatcher t 2>&1); rc=$?
eq "no board: exits 2" "$rc" "2"
has "no board: says what to set" "$out" "CLAUDE_BOARD_DIR"
out=$(timeout 20 bash "$RELAY" watch.sh 2>&1); rc=$?
eq "usage: too few arguments exit 2" "$rc" "2"
has "usage: names --help" "$out" "--help"
out=$(timeout 20 bash "$RELAY" --help 2>/dev/null); eq "--help: exit 0" "$?" "0"
has "--help: how to start it" "$out" "setsid nohup bash"
has "--help: the last line of what it does" "$out" "SEND_FAILED"
hasnt "--help: none of the code" "$out" "set -u"

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
