#!/usr/bin/env bash
#
# test-supervise.sh -- offline tests for supervise.py on stand-in servers and jobs, no GPU.
#
# The stand-in frontend behaves as vLLM's does: when it gets TERM, and when it sees its engine leaving, it sends
# KILL to an engine that is still there. An engine that could finish says `engine: ended by itself`.
#
# Run:  bash scripts/test-supervise.sh   (exit 0 = all pass)

set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PASS=0 FAIL=0
_ok()  { PASS=$((PASS+1)); printf 'PASS: %s\n' "$1"; }
_bad() { FAIL=$((FAIL+1)); printf 'FAIL: %s\n' "$1"; }
eq()   { if [ "$2" = "$3" ]; then _ok "$1"; else _bad "$1 (want [$3] got [$2])"; fi; }
has()  { if grep -qE -- "$3" <<<"$2"; then _ok "$1"; else _bad "$1 (no [$3] in: $2)"; fi; }
hasnt() { if grep -qE -- "$3" <<<"$2"; then _bad "$1 ([$3] in: $2)"; else _ok "$1"; fi; }

T=$(cd "$(mktemp -d)" && pwd)
# every stand-in has $T on its command line: whatever a failed case left is stopped here
pids() { grep -lF "$T/$1" /proc/[0-9]*/cmdline 2>/dev/null | cut -d/ -f3; }   # <what follows $T/ on the command line>
trap 'kill -KILL $(pids "") 2>/dev/null; rm -rf "$T"' EXIT
cat >"$T/engine.py" <<'E'
import ctypes, signal, sys, time          # engine.py <seconds until it has its name> <seconds from TERM to its end | never> [gpu: has the GPU open from the start]
def term(*_):
    print("engine: TERM", flush=True)
    if sys.argv[2] != "never":
        time.sleep(float(sys.argv[2])); print("engine: ended by itself", flush=True); sys.exit(0)
if sys.argv[3:] == ["gpu"]: gpu = open("/dev/nvidiactl"); signal.signal(signal.SIGTERM, term); print("engine: on the GPU", flush=True)
time.sleep(float(sys.argv[1]))
signal.signal(signal.SIGTERM, term)
ctypes.CDLL(None).prctl(15, b"VLLM::EngineCore", 0, 0, 0)   # PR_SET_NAME
print("engine: up", flush=True)
while True: time.sleep(.1)
E
cat >"$T/front.py" <<'E'
import os, signal, subprocess, sys, time  # front.py <what is below it, in words> [engine.py's arguments]
D = os.path.dirname(os.path.abspath(__file__)); kids = sys.argv[1].split(","); engine = None
def term(*_):
    print("frontend: TERM", flush=True)
    if engine and engine.poll() is None: print("frontend: KILL to the engine", flush=True); engine.kill()
    sys.exit(0)
signal.signal(signal.SIGTERM, term)
if "tracker" in kids:                     # as multiprocessing's: ignores TERM, ends when its parent has
    subprocess.Popen([sys.executable, "-c", "import signal,sys; signal.signal(15, signal.SIG_IGN); sys.stdin.read()", D], stdin=subprocess.PIPE)
if "engine" in kids: engine = subprocess.Popen([sys.executable, D + "/engine.py", *sys.argv[2:]])
print("frontend: up", flush=True)
while True:
    time.sleep(.05)
    if engine and engine.poll() is not None:
        print("frontend: engine is gone", flush=True); engine = None
E
left() { for p in $(pids ""); do ps -o pid=,stat=,args= "$p"; done | grep -v " Z"; }
until_line() { for _ in $(seq 150); do grep -qE -- "$1" "$T/log" 2>/dev/null && return; sleep 0.1; done; _bad "$2: waited for [$1] in: $(cat "$T/log")"; }
# start <serve|job> <command...>: in the background, P its pid, output in $T/log
start() { : >"$T/log"; python3 -I "$HERE/supervise.py" "$1" "$T/grace" "${@:2}" >>"$T/log" 2>&1 & P=$!; }
# ended <name> <seconds at most>: waits for $P; RC its code, LOG its output
ended() {
  local t0=$SECONDS; for _ in $(seq $(($2 * 10))); do kill -0 $P 2>/dev/null || break; sleep 0.1; done
  if kill -0 $P 2>/dev/null; then _bad "$1: over within $2 s: $(cat "$T/log")"; kill -KILL $P; else _ok "$1: over within $2 s ($((SECONDS - t0)) s)"; fi
  wait $P 2>/dev/null; RC=$?; LOG=$(cat "$T/log"); eq "$1: nothing left" "$(left)" ""
}
order() { has "$1" "$(tr '\n' '|' <<<"$2")" "$3"; }
rm -f "$T/grace"

# ---------------------------------------------------------------- serve
start serve python3 "$T/front.py" tracker,engine 0 1; until_line '^engine: up' up; sleep 0.5; kill -TERM $P
ended "engine up" 20
order "engine up: the engine ends by itself before the frontend gets TERM" "$LOG" 'ENGINE_TERM .*engine: TERM\|.*engine: ended by itself\|.*frontend: TERM\|'
hasnt "engine up: no KILL" "$LOG" "KILL to the engine|STILL_RUNNING"; eq "engine up: exit code" "$RC" 0

start serve python3 "$T/front.py" engine 3 0; until_line '^frontend: up' late; kill -TERM $P
ended "engine that has no name yet" 20
order "engine that has no name yet: waited for, then ends by itself" "$LOG" 'engine: up\|.*ENGINE_TERM .*engine: ended by itself\|.*frontend: TERM\|'
hasnt "engine that has no name yet: no KILL" "$LOG" "KILL to the engine"

start serve python3 "$T/front.py" nothing; until_line '^frontend: up' none; kill -TERM $P
ended "no engine ever, nothing below the frontend: ENGINE_LATE_S is not waited for" 5
has "no engine ever: said so" "$LOG" "ENGINE_TERM no engine; below the frontend: nothing"

export ENGINE_LATE_S=2
start serve python3 "$T/front.py" tracker; until_line '^frontend: up' tracker; kill -INT $P
ended "no engine ever, another process below: ends after ENGINE_LATE_S although that one ignores TERM" 10
start serve python3 "$T/front.py" engine 60 0; until_line '^frontend: up' unnamed; kill -TERM $P
ended "a start that hangs before the engine has its name: ends after ENGINE_LATE_S" 10
if [ -r /dev/nvidiactl ]; then
  start serve python3 "$T/front.py" tracker,engine 60 2 gpu; until_line '^engine: on the GPU' unnamed; kill -TERM $P
  ended "a process without the name that has the GPU open" 15
  order "a process without the name that has the GPU open: ends by itself before the frontend gets TERM" "$LOG" 'engine: TERM\|.*engine: ended by itself\|.*frontend: TERM\|'
else echo "SKIP: a process without the name that has the GPU open (no /dev/nvidiactl here)"; fi
unset ENGINE_LATE_S

start serve python3 "$T/front.py" tracker,engine 0 0; until_line '^engine: up' died; sleep 1; pids engine.py | xargs kill -KILL 2>/dev/null   # grep, gone by now, is among them
until_line '^frontend: engine is gone' died; kill -TERM $P
ended "engine died before the stop: ENGINE_LATE_S is not waited for" 5

echo 1 >"$T/grace"
start serve python3 "$T/front.py" engine 0 never; until_line '^engine: up' stubborn; kill -TERM $P
until_line STILL_RUNNING stubborn; sleep 1; LOG=$(cat "$T/log")
has "engine that ignores TERM: named in one ERROR line" "$(grep -c STILL_RUNNING <<<"$LOG"):$LOG" '^1:'
has "engine that ignores TERM: with its pid" "$LOG" 'ERROR STILL_RUNNING .*[0-9]+\(VLLM::EngineCor\)'
has "engine that ignores TERM: the line says what to do about one that loads weights" "$LOG" 'ERROR STILL_RUNNING .*still loading weights leaves minutes after TERM; keep the card.*Before any KILL or MPS command'
hasnt "engine that ignores TERM: the frontend has not got TERM" "$LOG" "frontend: TERM"
eq "engine that ignores TERM: the card stays held" "$(kill -0 $P && echo waiting)" waiting
pids engine.py | xargs kill -KILL 2>/dev/null   # grep, gone by now, is among them
ended "engine that ignores TERM: once it is gone the rest ends" 10
rm "$T/grace"

start serve bash -c "python3 '$T/front.py' tracker,engine 0 1; echo not exec" ; until_line '^engine: up' shell; sleep 0.5; kill -TERM $P
ended "a shell around the server" 20
hasnt "a shell around the server: its frontend sends no KILL either" "$LOG" "KILL to the engine"
has "a shell around the server: the engine ended by itself" "$LOG" "engine: ended by itself"

# ---------------------------------------------------------------- job
cat >"$T/child.sh" <<'E'
trap 'echo "$1: TERM"; exit' TERM; echo "$1: up"; while :; do sleep 0.1; done
E
start job bash -c "setsid bash '$T/child.sh' own-session & sleep 1; exit 7"
ended "job that ends by itself" 10; eq "job that ends by itself: its exit code" "$RC" 7
has "job that ends by itself: the child it left in a session of its own gets TERM" "$LOG" "^own-session: TERM"

start job bash -c "trap 'echo leader: TERM; exit 3' TERM; setsid bash '$T/child.sh' own-session & echo leader: up; while :; do sleep 0.1; done"
until_line '^own-session: up' job; kill -HUP $P
ended "job that is stopped" 10; eq "job that is stopped: its exit code" "$RC" 3
order "job that is stopped: the leader first, what it left after it" "$LOG" 'leader: TERM\|.*LEFTOVER TERM .*own-session: TERM\|'

echo 30 >"$T/grace"
start job bash -c "trap 'sleep 2; echo leader: ends; exit 3' TERM; bash '$T/child.sh' child & echo leader: up; while :; do sleep 0.1; done"
until_line '^child: up' tree; kill -TERM $P
ended "job, with a grace file" 10
order "job, with a grace file: the whole tree gets TERM at once" "$LOG" 'child: TERM\|.*leader: ends\|'
rm "$T/grace"

start job bash -c 'kill -KILL $$'; ended "job ended by a signal" 5; eq "job ended by a signal: 128+n" "$RC" 137

start job bash -c "for i in 1 2 3; do (setsid sleep 0.1 &); done; sleep 2; ps -o stat= --ppid \$PPID | grep -c Z"
ended "orphans that end while the job goes on" 10; eq "orphans that end while the job goes on: no zombies kept" "$LOG" 0

: >"$T/log"; bash -c "python3 -I '$HERE/supervise.py' job '$T/grace' bash '$T/child.sh' child >>'$T/log' 2>&1 & echo \$! >'$T/pid'; wait" & B=$!
until_line '^child: up' starter; kill -KILL $B; wait $B 2>/dev/null
P=$(cat "$T/pid"); ended "the process that started it is KILLed" 10; has "the process that started it is KILLed: the job gets TERM" "$LOG" "^child: TERM"

out=$(python3 -I "$HERE/supervise.py" service "$T/grace" true 2>&1); eq "a wrong kind: refused" "$?" 1; has "a wrong kind: usage" "$out" "^usage: "

# ---------------------------------------------------------------- the dry-run server's engine (DRY_ENGINE)
mkdir "$T/copy"; cp "$HERE/supervise.py" "$T/copy"; cd "$T/copy" || exit 2
cat >serve.sh <<'E'
python3 supervise.py serve grace python3 "$GPU_TOOLS/fake-openai.py" --port "$DRY_PORT" & S=$!
until curl -sf "127.0.0.1:$DRY_PORT/v1/models" >/dev/null; do sleep 0.2; done
kill -TERM $S; wait $S; echo "stopped rc=$?"
E
out=$(DRY_ENGINE=1 DRY_LINGER=2 "$HERE/dryrun-bin/run" stop -- bash serve.sh 2>&1); eq "dry run: nothing left" "$?" 0
has "dry run: the engine got TERM first" "$(cat dryrun/stop/out)" "ENGINE_TERM [0-9]+\(VLLM::EngineCor\)"
has "dry run: the server is stopped" "$(cat dryrun/stop/out)" "^stopped rc="

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
