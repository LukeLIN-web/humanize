#!/usr/bin/env bash
#
# test-watch-job.sh -- offline tests for watch-job.py on throwaway logs under a temp dir.
# The failure lines are copied from real eval and serving logs.
#
# Run:  bash scripts/test-watch-job.sh   (exit 0 = all pass)

set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WJ="python3 -I $HERE/watch-job.py"

PASS=0 FAIL=0
_ok()  { PASS=$((PASS+1)); printf 'PASS: %s\n' "$1"; }
_bad() { FAIL=$((FAIL+1)); printf 'FAIL: %s\n' "$1"; }
eq()   { if [ "$2" = "$3" ]; then _ok "$1"; else _bad "$1 (want [$3] got [$2])"; fi; }
has()  { if grep -qF -- "$3" <<<"$2"; then _ok "$1"; else _bad "$1 (no [$3] in: $2)"; fi; }
hasnt() { if grep -qF -- "$3" <<<"$2"; then _bad "$1 ([$3] in: $2)"; else _ok "$1"; fi; }

T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
cd "$T" || exit 1
mkdir -p logs svc
HEALTHY='2026-11-27T18:51:14Z [1,070ms] [Error] [carb.glinterop.plugin] GLInteropContext::init: carb::windowing is not available'
SEGV='eval_agent.sh: line 307: 3311866 Segmentation fault      (core dumped) "${ON_CARD[@]}" "$g"'
WS='websockets.exceptions.ConnectionClosedError: sent 1011 (internal error) keepalive ping timeout; no close frame received'
IGN='GLInteropContext|svc/proxy[0-9]+\.log: (?!.*(Segmentation fault|Killed))'

# ---------------------------------------------------------------- --check
printf '%s\n' "[gpu_hold] 00:57:38 GPU 7: holding 42.75 GiB" "=== batch rc=0" "=== batch rc=1" "$SEGV" >logs/waiter.log
printf '%s\n' "$HEALTHY" "$HEALTHY" "Traceback (most recent call last):" >logs/ep.r0.log
printf '%s\n' "Traceback (most recent call last):" "RuntimeError: Grasp server returned 422" >svc/proxy0.log
out=$($WJ --check --log 'logs/*.log' --log 'svc/*.log' --log 'none/*.log')
has "check: healthy line listed before --ignore" "$out" "GLInteropContext"
has "check: glob with no files reported" "$out" "NO FILES: none/*.log"
all=$($WJ --check --ignore "$IGN" --log 'logs/*.log' --log 'svc/*.log')
out=$(sed '/^DROPPED/,$d' <<<"$all")
hasnt "check: --ignore drops the healthy line" "$out" "GLInteropContext"
hasnt "check: --ignore can name a file" "$out" "Grasp server"
has "check: failure lines that --ignore drops are listed apart" "$(sed -n '/^DROPPED/,$p' <<<"$all")" "Grasp server returned 422"
has "check: segfault listed" "$out" "Segmentation fault"
has "check: rc=1 listed" "$out" "batch rc=1"
hasnt "check: rc=0 not listed" "$out" "batch rc=0"
hasnt "check: progress not listed" "$out" "gpu_hold"
# --ignore also matches the stripped line, so ^ anchors at the line's first character, indented or not
mkdir -p anch
printf '%s\n' "    raise ValueError(\"bad\")" "ValueError: bad" "Traceback (most recent call last):" >anch/a.log
out=$($WJ --check --ignore '^raise ValueError' --log 'anch/*.log' | sed '/^DROPPED/,$d')
hasnt "check: ^-anchored --ignore drops the indented line" "$out" "raise ValueError"
has "check: ^-anchored --ignore keeps what it does not anchor to" "$out" "ValueError: bad"
out=$($WJ --check --ignore 'anch/a\.log: Traceback' --log 'anch/*.log' | sed '/^DROPPED/,$d')
hasnt "check: path-form --ignore still drops" "$out" "Traceback"
# the level in capitals is a failure; a results table whose exit code is only a column needs --match
mkdir -p lvl
printf '%s\n' "ERROR: proxy0 exited or not up after 2 min" "INFO:     Application startup complete." >lvl/a.log
out=$($WJ --check --log 'lvl/*.log')
has "check: capital ERROR listed" "$out" "ERROR: proxy0 exited"
hasnt "check: INFO line not listed" "$out" "startup complete"
printf 'task_a\t0\t266\ntask_b\t1\t3\ntask_c\t0\t12416\n' >lvl/tasks.tsv
hasnt "check: a bare number column is no failure signature" "$($WJ --check --log 'lvl/tasks.tsv')" "task_b"
out=$($WJ --check --log 'lvl/tasks.tsv' --match '^[^\t]+\t[1-9]')
has "check: --match on the exit-code column lists the failed row" "$out" "task_b"
hasnt "check: --match on the exit-code column skips rows with 0" "$out" "12416"

# a healthy vLLM start: the allocator's warning is no failure, the error a request dies of is; --match can still ask for it
mkdir -p vllm
WARN='[rank0]:[W1212 03:24:41.120 CUDACachingAllocator.cpp:3934] memory allocation failed with OOM on device 0 while trying to allocate 5320474624 bytes (free: 1, total: 2)'
WARN2='[rank0]:[W1211 00:41:52.279 CUDACachingAllocator.cpp:528] expandable_segments: memory mapping failed with OOM on device 0 while trying to map 20971520 bytes (free: 1, total: 2)'
KVNOTE="(EngineCore pid=1234) INFO 12-25 17:59:51 [gpu_worker.py:429] Initial free memory 39.8 GiB, reserved 8.0 GiB memory for KV Cache as specified by kv_cache_memory_bytes config and skipped memory profiling. This does not respect the gpu_memory_utilization config. Only use kv_cache_memory_bytes config when you want manual control of KV cache memory size. If OOM'ed, check the difference of initial free memory between the current run and the previous run where kv_cache_memory_bytes is suggested and update it correspondingly."
printf '%s\n' "$WARN" "$WARN2" "$KVNOTE" "Application startup complete." "torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.00 GiB" >vllm/serve.log
out=$($WJ --check --log 'vllm/*.log')
hasnt "check: the allocator's OOM warning does not wake" "$out" "CUDACachingAllocator"
hasnt "check: vLLM's start-up note on kv_cache_memory_bytes does not wake" "$out" "kv_cache_memory_bytes"
has "check: an out-of-memory error still wakes" "$out" "torch.OutOfMemoryError"
has "check: --match on the allocator's warning lists it" "$($WJ --check --log 'vllm/*.log' --match 'failed with OOM')" "CUDACachingAllocator"
# vLLM's frontend prints the same line after a planned stop as after a crash: only the crash wakes
mkdir -p stop
eng() { echo "(EngineCore pid=$1) INFO 12-29 03:37:43 [core.py:1737] $2"; }
TERMED='[shutdown] EngineCore: trigger received signal=SIGTERM'
GONE=$'\e[0;36m(RustFrontend pid=9)\e[0m \e[31mERROR\e[0m \e[90m12-29 03:37:50\e[0m process failed with error: LLM became permanently unhealthy'
{ eng 11 "init engine"; eng 11 "$TERMED"; echo "10.0.0.1 POST /v1/chat/completions 200"; eng 11 "exiting busy loop"; echo "$GONE"; } >stop/planned.log
{ eng 12 "init engine"; echo "$GONE"; } >stop/crash.log
{ eng 13 "$TERMED"; echo "$GONE"; eng 14 "init engine"; echo "${GONE/03:37:50/04:00:00}"; } >stop/again.log   # started again in the same log, then died
out=$($WJ --check --log 'stop/planned.log')
hasnt "check: a vLLM engine that got SIGTERM: its frontend's last line does not wake" "$(sed '/^DROPPED/,$d' <<<"$out")" "unhealthy"
has "check: and is listed as dropped" "$(sed -n '/^DROPPED/,$p' <<<"$out")" "unhealthy"
has "check: an engine that died: it wakes" "$($WJ --check --log 'stop/crash.log' | sed '/^DROPPED/,$d')" "unhealthy"
has "check: an earlier engine's SIGTERM does not count for a later one" "$($WJ --check --log 'stop/again.log' | sed '/^DROPPED/,$d')" "04:00:00"
# The Python frontend says it in its own words: an error line per line of a traceback. From a real log, \r as there.
front() { printf '(APIServer pid=9) ERROR 12-31 18:24:24 [async_llm.py:975] %s\r\n' "AsyncLLM output_handler failed." "Traceback (most recent call last):" \
  '  File "/venv/vllm/v1/engine/async_llm.py", line 907, in output_handler' "    outputs = await engine_core.get_output_async()" \
  '  File "/venv/vllm/v1/engine/core_client.py", line 1320, in get_output_async' "    raise self._format_exception(outputs) from None" \
  "vllm.v1.engine.exceptions.EngineDeadError: EngineCore encountered an issue. See stack trace (above) for the root cause."; }
SHUT='(APIServer pid=9) WARNING 12-31 18:24:24 [core_client.py:879] [shutdown] MPClient: engine core exited unexpectedly; starting cleanup'
mkdir -p py
{ eng 31 "init engine"; eng 31 "$TERMED"; eng 31 "[shutdown] EngineCore: exiting busy loop"; echo "$SHUT"; front; } >py/planned.log
{ eng 32 "init engine"; echo "$SHUT"; front; } >py/crash.log
{ eng 33 "init engine"; front; eng 33 "$TERMED"; } >py/late.log                                # died, then a stop
{ eng 34 "init engine"; eng 34 "$TERMED"; front; eng 35 "init engine"; front | sed 's/18:24:24/19:00:00/'; } >py/again.log
wakes() { $WJ --check --log "$1" | sed '/^DROPPED/,$d'; }
has "check: a planned stop, the Python frontend's traceback: no line of it wakes" "$(wakes py/planned.log)" " 0 kinds of line would wake you"
has "check: and all of it is listed as dropped" "$($WJ --check --log py/planned.log)" "planned stop: 7 kinds"
for l in "AsyncLLM output_handler failed" "Traceback (most" "EngineDeadError"; do
  has "check: an engine that died, the Python frontend: [$l] wakes" "$(wakes py/crash.log)" "$l"
done
has "check: a SIGTERM after the error does not make it a planned stop" "$(wakes py/late.log)" "EngineDeadError"
has "check: a second engine that died, the Python frontend: it wakes" "$(wakes py/again.log)" "19:00:00 [async_llm.py:975] AsyncLLM"
hasnt "check: and the first one's planned stop does not" "$(wakes py/again.log)" "18:24:24"
# An older vLLM: the engine does not say that it got SIGTERM, supervise.py's ENGINE_TERM in the same log does
old() { printf '\e[0;36m(EngineCore_DP0 pid=%s)\e[0;0m INFO 12-30 22:34:52 [vllm.py:624] Asynchronous scheduling is enabled.\n' "$1"; }
DIED='ERROR 12-31 00:13:50 [core_client.py:605] Engine core proc EngineCore_DP0 died unexpectedly, shutting down client.'
{ old 41; echo "ENGINE_TERM 41(VLLM::EngineCor) frontend 9"; echo "INFO:     Shutting down"; echo "$DIED"; } >py/old-planned.log
{ old 42; echo "$DIED"; } >py/old-crash.log
{ old 43; echo "$DIED"; echo "ENGINE_TERM 43(VLLM::EngineCor) frontend 9"; } >py/old-late.log
{ old 44; echo "ENGINE_TERM 44(VLLM::EngineCor) frontend 9"; old 45; echo "$DIED"; } >py/old-again.log
{ old 46; echo "ENGINE_TERM no engine; below the frontend: 47(python3); frontend 9"; echo "$DIED"; } >py/old-none.log
hasnt "check: an older vLLM that supervise.py stopped: does not wake" "$(wakes py/old-planned.log)" "died unexpectedly"
has "check: an older vLLM whose engine died: it wakes" "$(wakes py/old-crash.log)" "died unexpectedly"
has "check: ENGINE_TERM after it died: it wakes" "$(wakes py/old-late.log)" "died unexpectedly"
has "check: ENGINE_TERM for the engine before it: it wakes" "$(wakes py/old-again.log)" "died unexpectedly"
has "check: supervise.py found no engine to stop: it wakes" "$(wakes py/old-none.log)" "died unexpectedly"
mkdir -p stop2; eng 21 "init engine" | tee stop2/a.log >stop2/b.log
$WJ --log 'stop2/*.log' --every 0.2 --for 0 --state stop.json >/dev/null 2>&1
eng 21 "$TERMED" >>stop2/a.log; eng 21 "step" >>stop2/b.log
$WJ --log 'stop2/*.log' --every 0.2 --for 0 --state stop.json >/dev/null 2>&1
{ echo "$GONE"; front; } | tee -a stop2/a.log >>stop2/b.log
out=$($WJ --log 'stop2/*.log' --every 0.2 --for 0 --state stop.json 2>&1)
hasnt "watch: SIGTERM read in an earlier round still makes it a planned stop" "$out" "stop2/a.log"
has "watch: a crash wakes" "$out" "stop2/b.log: "
# .log files under --alive that no --log reads: a worker's is told, a per-item audit.log is not
mkdir -p items/a items/b; echo "ValueError: in the item's program" | tee items/a/audit.log >items/b/audit.log
hasnt "check: per-item audit.log files are not NOT IN --log" "$($WJ --check --log 'vllm/*.log' --alive 'items/**')" "NOT IN --log"
echo "step 1" >items/b/worker.log
has "check: another unread .log is NOT IN --log" "$($WJ --check --log 'vllm/*.log' --alive 'items/**')" "NOT IN --log: 1 .log files under --alive, e.g. items/b/worker.log"

# ---------------------------------------------------------------- watch: no replay, only actionable lines
$WJ --log 'logs/*.log' --log 'svc/*.log' --ignore "$IGN" --every 0.2 --for 3 --state st.json >o1 2>e1 &
P=$!; sleep 0.6
echo "[gpu_hold] 06:29:56 GPU 7: holding 42.75 GiB" >>logs/waiter.log
echo "$HEALTHY" >>logs/ep.r0.log
echo "$WS" >>logs/ep.r0.log
printf '%s\n' "$HEALTHY" "[eval] attempt 1 exited rc=1" >logs/ep.r1.log   # appears later: read from its start
echo "[eval] attempt 1 exited rc=1" >>logs/ep.r0.log                      # same text, other file: still printed
echo "Traceback (most recent call last):" >>svc/proxy0.log
echo "$SEGV" >>svc/proxy0.log
wait $P; eq "watch: --for elapsed exits 1" "$?" 1
has "first arm: CHECK block lists what already would wake" "$(grep -c '^would wake: ' o1)" 3
has "first arm: CHECK block lists what --ignore drops" "$(grep '^dropped: ' o1)" "Grasp server"
has "expiry: EXPIRED line on stdout says to re-arm" "$(tail -1 o1)" "EXPIRED after 0 min (+8 log lines"
out=$(grep -vE '^(CHECK on first arm|would wake: |dropped: |EXPIRED )' o1)
hasnt "watch: existing lines not replayed" "$out" "batch rc=1"
hasnt "watch: progress not printed" "$out" "gpu_hold"
hasnt "watch: ignored healthy line not printed" "$out" "GLInteropContext"
has "watch: websocket failure printed" "$out" "ConnectionClosedError"
has "watch: new file read from its start" "$out" "logs/ep.r1.log: [eval] attempt 1 exited rc=1"
has "watch: same line in another file printed" "$out" "logs/ep.r0.log: [eval] attempt 1 exited rc=1"
hasnt "watch: ignored file's traceback not printed" "$out" "svc/proxy0.log: Traceback"
has "watch: crash in ignored file still printed" "$out" "svc/proxy0.log: eval_agent.sh"
eq "watch: nothing else printed" "$(wc -l <<<"$out")" 4
eq "watch: nothing on stderr" "$(cat e1)" ""

# ---------------------------------------------------------------- re-arm with --state: gap lines once, no replay
echo "OSError: written between two runs" >>logs/ep.r0.log
$WJ --log 'logs/*.log' --log 'svc/*.log' --ignore "$IGN" --every 0.2 --for 1 --state st.json >o2 2>/dev/null
out=$(grep -v '^EXPIRED ' o2)
hasnt "re-arm: no CHECK block on a state that exists" "$(cat o2)" "CHECK on first arm"
eq "re-arm: only the line written in the gap" "$out" "logs/ep.r0.log: OSError: written between two runs"

# ---------------------------------------------------------------- expiries in a row: from the second, hand off
mkdir -p ex; echo "step 1" >ex/a.log
ex() { $WJ --log 'ex/*.log' --every 0.2 --for 0 "$@" 2>/dev/null; }
out=$(ex --state ex.json)
has "expiry 1: re-arm" "$out" "re-arm the same command with the same --state"
out=$(ex --state ex.json)
has "expiry 2 in a row: says how many" "$out" "2 in a row on this --state"
has "expiry 2 in a row: points to the handoff" "$out" "references/handoff.md"
hasnt "expiry 2 in a row: no re-arm" "$out" "re-arm the same command"
has "expiry 3 in a row: still counted" "$(ex --state ex.json)" "3 in a row"
echo "OSError: between two expiries" >>ex/a.log
out=$(ex --state ex.json)
has "a printed line resets the count: line printed" "$out" "OSError: between two expiries"
has "a printed line resets the count: re-arm" "$out" "re-arm the same command"
has "count starts again after the reset" "$(ex --state ex.json)" "2 in a row"
ex >/dev/null
hasnt "no --state: nothing to count, always re-arm" "$(ex)" "in a row"
touch ex/done.flag; ex --state ex.json --done 'test -f ex/done.flag' >/dev/null; rm ex/done.flag
has "DONE resets the count" "$(ex --state ex.json)" "re-arm the same command"
ex --state ex.json >/dev/null
sleep 1 & SP=$!
ex --state ex.json --pid $SP --for 5 >/dev/null
has "EXITED resets the count" "$(ex --state ex.json)" "re-arm the same command"
# a --state written on another host (a relay resuming a session's watch): its --pid is not here
elsewhere() { python3 -c 'import json, sys; s = json.load(open(sys.argv[1])); s["host"] = "elsewhere"; json.dump(s, open(sys.argv[1], "w"))' "$1"; }
elsewhere ex.json
out=$(ex --state ex.json --pid $$); eq "state from another host with --pid: exit 2" "$?" 2
has "state from another host with --pid: NO_PID says why" "$out" "NO_PID: --state was written on elsewhere"
hasnt "state from another host without --pid: watched as usual" "$(ex --state ex.json)" "NO_PID"

# ---------------------------------------------------------------- under a relay: a --pid of another host is dropped, not fatal
host_of() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["host"])' "$1"; }
relay() { WATCH_RELAY=1 $WJ --log 'ex/*.log' --every 0.2 --for 0 "$@" 2>/dev/null; }
elsewhere ex.json
out=$(relay --state ex.json --pid $$); eq "relay, state from another host: watched to its expiry" "$?" 1
eq "relay, state from another host: one PID_IGNORED line" "$(grep -c '^PID_IGNORED: ' <<<"$out")" 1
hasnt "relay, state from another host: no NO_PID" "$out" "NO_PID"
eq "relay: the --state still names the job's host" "$(host_of ex.json)" "elsewhere"
hasnt "relay, next round: no EXITED for a pid that is not here" "$(relay --state ex.json --pid $$)" "EXITED"
echo "OSError: seen by the relay" >>ex/a.log
has "relay: failure lines still printed" "$(relay --state ex.json --pid $$)" "OSError: seen by the relay"
touch ex/done.flag; out=$(relay --state ex.json --pid $$ --done 'test -f ex/done.flag'); eq "relay: --done still ends it" "$?" 0
rm ex/done.flag
gone=$(python3 -c 'import os; print(os.getpid())')
out=$(relay --state fresh.json --pid $gone); eq "relay, no state yet, pid not here: watched to its expiry" "$?" 1
has "relay, no state yet, pid not here: says so" "$out" "PID_IGNORED: $gone not on"
hasnt "relay, no state yet, next round: no EXITED" "$(relay --state fresh.json --pid $gone)" "EXITED"
out=$(ex --state fresh.json --pid $$); eq "back on the job's host after the relay: --pid counts again" "$?" 1
hasnt "back on the job's host after the relay: no NO_PID" "$out" "NO_PID"
sleep 1 & SP=$!
out=$(relay --state here.json --pid $SP --for 5); eq "relay on the job's own host: exit 2 when the pid goes" "$?" 2
has "relay on the job's own host: EXITED" "$out" "EXITED: pid $SP gone"
out=$(WATCH_RELAY=1 $WJ --done 'false' --pid $gone --every 0.2 --for 5); eq "relay, neither --log nor --alive: exit 2" "$?" 2
has "relay, neither --log nor --alive: NO_PID as before" "$out" "NO_PID: $gone not running on"

# ---------------------------------------------------------------- truncation; STALL is per job, not per glob
: >logs/waiter.log; echo "=== batch rc=2" >>logs/waiter.log
touch -d '-10 sec' svc/proxy0.log
$WJ --log 'logs/*.log' --log 'svc/*.log' --stall 5 --every 0.2 --for 1 --state st.json >o3 2>/dev/null
out=$(cat o3)
has "truncated file read again from 0" "$out" "batch rc=2"
hasnt "a quiet glob is no stall while another glob grows" "$out" "STALL"
touch -d '-10 sec' logs/*.log svc/*.log
mkdir -p out; touch out/ep0.json
out=$($WJ --log 'logs/*.log' --log 'svc/*.log' --alive 'out/*.json' --stall 5 --every 0.2 --for 1 --state st.json 2>/dev/null)
hasnt "quiet logs are no stall while a product under --alive is fresh" "$out" "STALL"
touch -d '-10 sec' out/ep0.json
out=$($WJ --log 'logs/*.log' --log 'svc/*.log' --alive 'out/*.json' --stall 5 --every 0.2 --for 1 --state st.json 2>/dev/null)
has "every log and product quiet: STALL" "$out" "STALL: no sign of life for 0 min: no --log file grew, nothing under --alive changed"
eq "STALL printed once" "$(grep -c STALL <<<"$out")" 1
out=$($WJ --log 'logs/*.log' --log 'svc/*.log' --alive 'out/*.json' --stall 5 --every 0.2 --for 1 --state st.json 2>/dev/null)
hasnt "stall not reported twice across re-arms" "$out" "STALL"
echo "back" >>svc/proxy0.log
$WJ --log 'logs/*.log' --log 'svc/*.log' --stall 5 --every 0.2 --for 1 --state st.json >/dev/null 2>&1
touch -d '-10 sec' svc/proxy0.log
out=$($WJ --log 'logs/*.log' --log 'svc/*.log' --stall 5 --every 0.2 --for 1 --state st.json 2>/dev/null)
has "stall reported again after something moved" "$out" "STALL: no sign of life"
echo '{"offsets": {}, "seen": [], "stalled": ["svc/*.log"]}' >old.json   # state written before STALL was per job
out=$($WJ --log 'svc/*.log' --stall 5 --every 0.2 --for 1 --state old.json 2>/dev/null)
hasnt "a stall already reported in an older state file is not repeated" "$out" "STALL"

# ---------------------------------------------------------------- CPU under --pid: silent but working vs hung
touch -d '-10 sec' logs/*.log svc/*.log
setsid bash -c 'python3 -c "while True: pass" & wait' >/dev/null 2>&1 &   # writes nothing, its child burns CPU
BUSY=$!
setsid sleep 60 >/dev/null 2>&1 &                                         # writes nothing, uses no CPU
HUNG=$!
sleep 0.3
$WJ --log 'logs/*.log' --pid $BUSY --stall 2 --every 0.5 --for 5 --state cpu1.json >o6 2>/dev/null &
$WJ --log 'logs/*.log' --pid $HUNG --stall 2 --every 0.5 --for 5 --state cpu2.json >o7 2>/dev/null
wait $!
hasnt "silent job whose child uses CPU: no STALL" "$(cat o6)" "STALL"
has "silent job that uses no CPU: STALL" "$(cat o7)" "STALL: no sign of life for 0 min: no --log file grew, the --pid processes used under 5% of a core"
eq "hung job: STALL once in ten rounds" "$(grep -c STALL o7)" 1
out=$($WJ --log 'logs/*.log' --pid $BUSY --stall 2 --every 0.5 --for 1 --state cpu1.json 2>/dev/null)
hasnt "silent working job: still no STALL after a re-arm" "$out" "STALL"
kill -- -$BUSY -$HUNG 2>/dev/null

touch done.flag
out=$($WJ --log 'logs/*.log' --done 'test -f done.flag' --every 0.2 --for 5); eq "done: exit 0" "$?" 0
eq "done: DONE line and nothing else" "$out" "DONE: test -f done.flag"
SP=$(python3 -c 'import os; print(os.getpid())')   # a pid that is already gone
out=$($WJ --log 'logs/*.log' --pid $SP --every 0.2 --for 5); eq "pid gone at start: exit 2" "$?" 2
has "pid gone at start: NO_PID line" "$out" "NO_PID: $SP not running on"
sleep 1 & SP=$!   # a pid alive at the first arm that goes during the watch
out=$($WJ --log 'logs/*.log' --pid $SP --every 0.2 --for 5); eq "pid gone later: exit 2" "$?" 2
has "pid gone later: EXITED line" "$out" "EXITED: pid $SP gone"

# ---------------------------------------------------------------- caps
$WJ --log 'logs/*.log' --every 0.2 --for 0 --state st5.json >/dev/null 2>&1   # all of it lands in one round below
for i in $(seq 1 12); do echo "OSError: number $i" >>logs/ep.r1.log; done
for f in a b c d; do for i in $(seq 1 5); do echo "OSError: $f $i" >>logs/cap.$f.log; done; done
$WJ --log 'logs/*.log' --every 0.2 --for 0 --state st5.json >o5 2>/dev/null
eq "caps: ROUND_MAX lines plus one summary" "$(grep -vc '^EXPIRED ' o5)" 21
eq "caps: PER_FILE lines of one file" "$(grep -c 'cap.a.log' o5)" 5
has "caps: summary names what was held back" "$(cat o5)" "more lines in"

# ---------------------------------------------------------------- state in a directory the job has not made yet
out=$($WJ --log 'logs/*.log' --every 0.2 --for 0 --state notyet/watch.state 2>&1); eq "state dir missing: exit 2 at start" "$?" 2
has "state dir missing: says so" "$out" "its directory does not exist"

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
