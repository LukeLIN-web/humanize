#!/usr/bin/env bash
#
# test-dryrun-bin.sh -- offline tests for dryrun-bin/: small launches run through `run` in a temp dir.
#
# Run:  bash scripts/test-dryrun-bin.sh   (exit 0 = all pass)

set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="$HERE/dryrun-bin"

PASS=0 FAIL=0
_ok()  { PASS=$((PASS+1)); printf 'PASS: %s\n' "$1"; }
_bad() { FAIL=$((FAIL+1)); printf 'FAIL: %s\n' "$1"; }
eq()   { if [ "$2" = "$3" ]; then _ok "$1"; else _bad "$1 (want [$3] got [$2])"; fi; }
has()  { if grep -qE -- "$3" <<<"$2"; then _ok "$1"; else _bad "$1 (no [$3] in: $2)"; fi; }
hasnt() { if grep -qE -- "$3" <<<"$2"; then _bad "$1 ([$3] in: $2)"; else _ok "$1"; fi; }

T=$(cd "$(mktemp -d)" && pwd); trap 'rm -rf "$T"' EXIT
unset $(compgen -v DRY_)
L="$T/a copy"; mkdir "$L"; cd "$L" || exit 2
cp "$HERE/launch-head.sh" .

# ---------------------------------------------------------------- a whole launch: head, claim, hold, server, requests, clean end
cat >run.sh <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
MODE=${1:?}
[ "$(hostname -s)" = boxa ] || { echo "only on boxa"; exit 2; }
if [ -z "${CUDA_VISIBLE_DEVICES:-}" ]; then
  exec python3 "$GPU_TOOLS/gpu_busy.py" register job -- python3 "$GPU_TOOLS/gpu_wait.py" --need-gb 40 --hold --exclude 100 -- bash "$0" "$@"
fi
on_exit() { kill "$SP" 2>/dev/null; wait "$SP" 2>/dev/null; }
source "$(dirname "$0")/launch-head.sh"
nvidia-smi --query-gpu=index,memory.free --format=csv,noheader,nounits -i "$CUDA_VISIBLE_DEVICES"
python3 "$GPU_TOOLS/gpu_hold.py" use "$CUDA_VISIBLE_DEVICES" -- python3 "$GPU_TOOLS/fake-openai.py" serve /models/m1 --dtype bfloat16 & SP=$!
for _ in $(seq 100); do PORT=$(sed -n 's/^PORT //p' "$LOG"); [ -n "$PORT" ] && break; sleep 0.1; done
[ -n "$PORT" ] || { echo "server never came up"; exit 7; }
for i in 1 2 3; do curl -sf "http://127.0.0.1:$PORT/v1/chat/completions" -d '{"model": "m1"}' >"$EV/$i.json" || { echo "request $i failed"; exit 8; }; done
EOF
rm -rf smoke; out=$(DRY_HOST=boxa.lan "$BIN/run" ok -- bash run.sh smoke); eq "ok: exit code" "$?" 0
has "ok: the summary counts what was called" "$out" "^DRY ok rc=0 gpu_wait=1 gpu_hold=1 requests=3 left=0 "
D=dryrun/ok
eq "ok: rc file" "$(cat $D/rc)" 0
has "ok: cmd has the settings" "$(cat $D/cmd)" "^DRY_HOST=boxa.lan$"
has "ok: cmd has the launch line" "$(cat $D/cmd)" "^bash run.sh smoke"
has "ok: register traced" "$(cat $D/trace)" "^gpu_busy register job$"
has "ok: gpu_wait traced with its options and the card, --exclude kept" "$(cat $D/trace)" "^gpu_wait --need-gb 40 --hold --exclude 100 -> 101$"
has "ok: gpu_hold traced, then ran the command" "$(cat $D/trace)" "^gpu_hold use 101 -- python3 .*/fake-openai.py serve"
has "ok: the message kits grep for" "$(cat $D/out)" "^\[gpu_wait\] claimed \+ running on GPU 101$"
has "ok: --hold holds the card again, after the job's last line" "$(tail -n 1 $D/out)" "^\[gpu_hold\] [0-9:]{8} GPU 101: holding "
has "ok: the time stands on a line of its own above it" "$(grep -B1 'claimed + running' $D/out)" "^\[gpu_wait [0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8}[+-][0-9:]{5}\]$"
has "ok: nvidia-smi answers for the card" "$(cat smoke/logs/run.boxa.log)" "^101, 100000$"
has "ok: the mark of launch-head.sh" "$(cat smoke/logs/run.boxa.EXITED)" "^EXITED rc=0 "
eq "ok: the answer is chat-shaped" "$(python3 -c 'import json; r = json.load(open("smoke/2.json")); print(r["model"], r["choices"][0]["message"]["content"])')" "m1 ok"

"$BIN/run" ok -- true >/dev/null 2>&1; eq "a scenario directory is never overwritten" "$?" 2
out=$("$BIN/run" other-host -- bash run.sh smoke); eq "without DRY_HOST the launch sees this host" "$?" 2
rm -rf smoke; out=$(DRY_HOST=boxa DRY_FAIL_AT=2 "$BIN/run" fail2 -- bash run.sh smoke); eq "DRY_FAIL_AT=2: the launch's own code comes back" "$?" 8
eq "DRY_FAIL_AT=2: second request 500" "$(sed -n 's/^request //p' dryrun/fail2/trace | tr '\n' ';')" "1 /v1/chat/completions 200;2 /v1/chat/completions 500;"
has "DRY_FAIL_AT=2: the server went with the launch" "$out" " left=0 "
rm -rf smoke; out=$(DRY_HOST=boxa DRY_READY_AFTER=never "$BIN/run" never -- bash run.sh smoke); eq "DRY_READY_AFTER=never: the launch gives up" "$?" 7
has "DRY_READY_AFTER=never: no request, nothing left" "$out" "rc=7 gpu_wait=1 gpu_hold=1 requests=0 left=0 "
rm -rf smoke; out=$(DRY_HOST=boxa DRY_CARDS='' "$BIN/run" nocard -- bash run.sh smoke); eq "no card free: gpu_wait's exit code" "$?" 2
has "no card free: gpu_wait's message" "$(cat dryrun/nocard/out)" "timed out after 1440 min . no 1 free card"
rm -rf smoke; out=$(DRY_HOST=boxa DRY_READY_AFTER=never DRY_TIMEOUT=2 "$BIN/run" stopped -- bash run.sh smoke); eq "stopped from outside: 143" "$?" 143
has "stopped from outside: said in the summary" "$out" "^DRY stopped rc=143 TERM after [2-4] s .* left=0 "
has "stopped from outside: the mark is there" "$(cat smoke/logs/run.boxa.EXITED)" "^EXITED rc=143 "

# ---------------------------------------------------------------- processes left behind
cat >leaky.sh <<'EOF'
sleep 61 & setsid sleep 62 & echo done
EOF
out=$(DRY_LINGER=1 "$BIN/run" leaky -- bash leaky.sh); eq "left behind: 97, not the launch's 0" "$?" 97
has "left behind: both counted" "$out" "rc=0 .* left=2 "
has "left behind: the one in the group is named" "$out" "^LEFT .*sleep 61"
has "left behind: the one in its own session too" "$out" "^LEFT .*sleep 62"
eq "left behind: stopped" "$(ps -eo args= | grep -cE '^sleep 6[12]$')" 0
echo 'setsid nohup bash -c "sleep 2; echo rc=0 >job.rc" >job.log 2>&1 </dev/null & echo launched' >detach.sh
out=$(DRY_LINGER=30 "$BIN/run" detach -- bash detach.sh); eq "a line that detaches its job, DRY_LINGER: waited for" "$?" 0
eq "a line that detaches its job, DRY_LINGER: the job ended by itself" "$(cat job.rc)" "rc=0"

# ---------------------------------------------------------------- the path to the real tools written out
mkdir real; echo 'GT=/x/claude-board/scripts; python3 $GT/gpu_wait.py -- true' >real/claim.sh
out=$("$BIN/run" real -- bash real/claim.sh 2>&1); eq "real path: not run" "$?" 2
has "real path: the line is shown" "$out" "real/claim.sh:1:GT=/x/claude-board/scripts"
[ ! -e dryrun/real ] && _ok "real path: nothing left on disk" || _bad "real path: nothing left on disk"
cat >real/claim.sh <<'EOF'
# claude-board/scripts has the tools
GT=${GPU_TOOLS:-/x/claude-board/scripts}; CB=${CLAUDE_BOARD_DIR:-/x/claude-board}/scripts
python3 "$GT/gpu_wait.py" -- true && python3 "$CB/gpu_wait.py" -- true
EOF
out=$("$BIN/run" default-path -- bash real/claim.sh); has "path as a default only: runs, on the stubs" "$out" "rc=0 gpu_wait=2 "

# ---------------------------------------------------------------- cards: two jobs at once, slots, several cards, one that frees up
cat >cards.sh <<'EOF'
W="python3 $GPU_TOOLS/gpu_wait.py"
$W --num-gpus 2 -- bash -c 'echo "a $CUDA_VISIBLE_DEVICES"; touch up; sleep 1.5' &
while [ ! -e up ]; do sleep 0.1; done
python3 "$GPU_TOOLS/gpu_busy.py" cards
$W --timeout-min 0 -- true; echo "full rc=$?"
$W --timeout-min 1 -- bash -c 'echo "b $CUDA_VISIBLE_DEVICES"'
wait
$W --slots 2 -- bash -c 'echo "s1 $CUDA_VISIBLE_DEVICES"; sleep 1' & sleep 0.5
$W --slots 2 -- bash -c 'echo "s2 $CUDA_VISIBLE_DEVICES"'
wait
$W --num-gpus 3 -- true; echo "too many rc=$?"
python3 "$GPU_TOOLS/gpu_hold.py" use 5 -- echo held; echo "hold rc=$?"
$W --no-such-option 1 -- true; echo "typo rc=$?"
python3 -c 'import os, sys; sys.path.insert(0, os.environ["GPU_TOOLS"]); from gpu_wait import cuda_uuids, visible_uuids; print("uuids", cuda_uuids()[5][-3:], len(visible_uuids()))'
EOF
DRY_CARDS=5,6 "$BIN/run" cards -- bash cards.sh >/dev/null; out=$(cat dryrun/cards/out)
has "cards: two for one job" "$out" "^a 5,6$"
has "cards: none free meanwhile" "$out" "^- 5,6$"
has "cards: a full box times out with 2" "$out" "^full rc=2$"
has "cards: the next job waits and gets the freed one" "$out" "^b 5$"
eq "cards: --slots 2 lets two share a card" "$(grep -cE '^s[12] 5$' <<<"$out")" 2
has "cards: more than there are: 2 at once" "$out" "^too many rc=2$"
has "cards: gpu_hold on a card nobody claimed is refused" "$out" "^hold rc=1$"
has "cards: an option gpu_wait does not have fails" "$out" "^typo rc=2$"
has "cards: UUID helpers import" "$out" "^uuids 005 2$"

# ---------------------------------------------------------------- the server: delay, failures from the n-th on, stream, reply text
cat >serve.sh <<'EOF'
ln -s "$GPU_TOOLS/fake-openai.py" vllm
./vllm serve /models/m1 --served-model-name big --host 127.0.0.1 --port "$1" --max-model-len 4096 >server.log & SP=$!
curl -s "127.0.0.1:$1/health"; echo "early rc=$?"
for _ in $(seq 100); do curl -sf "127.0.0.1:$1/health" >/dev/null && break; sleep 0.1; done
curl -s "127.0.0.1:$1/v1/models"; echo
curl -s "127.0.0.1:$1/v1/chat/completions" -d '{"stream": true}'
curl -s "127.0.0.1:$1/v1/completions" -d '{}'; echo
for _ in 3 4; do curl -s -o /dev/null -w 'code %{http_code}\n' "127.0.0.1:$1/v1/completions" -d '{}'; done
kill $SP; cat server.log
EOF
echo '{"action": "stop"}' >reply.json
port=$(python3 -c 'import socket
for p in range(21000, 32768):
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", p)): print(p); break')
DRY_READY_AFTER=2 DRY_FAIL_AT=3- DRY_REPLY=$PWD/reply.json "$BIN/run" serve -- bash serve.sh "$port" >/dev/null; out=$(cat dryrun/serve/out)
has "server: refuses connections until ready" "$out" "^early rc=7$"
has "server: --served-model-name in /v1/models" "$out" '"id": "big"'
has "server: stream" "$out" '^data: .*"delta": .*action.*stop'
has "server: stream ends" "$out" '^data: \[DONE\]$'
has "server: DRY_REPLY is the text" "$out" '"text": "\{\\"action\\": \\"stop\\"\}'
eq "server: DRY_FAIL_AT=3- fails the third and the fourth" "$(grep -c '^code 500$' <<<"$out")" 2
has "server: vLLM's ready line" "$out" "^Application startup complete.$"

# ---------------------------------------------------------------- nvidia-smi, hostname, usage
export DRY_DIR=$T DRY_CARDS=5,6 DRY_GPU_NAME="Card X"
eq "nvidia-smi: by index, with units" "$("$BIN/nvidia-smi" --query-gpu=index,name,memory.total,utilization.gpu --format=csv,noheader -i 6)" "6, Card X, 100000 MiB, 0 %"
u=$("$BIN/nvidia-smi" --query-gpu=uuid --format=csv,noheader --id=5)
eq "nvidia-smi: by UUID" "$("$BIN/nvidia-smi" --query-gpu=index --format=csv,noheader -i "$u")" 5
eq "nvidia-smi: no process on any card" "$("$BIN/nvidia-smi" --query-compute-apps=pid,used_memory --format=csv,noheader | wc -c)" 0
eq "nvidia-smi: -L" "$("$BIN/nvidia-smi" -L | wc -l)" 2
"$BIN/nvidia-smi" --query-gpu=no.such.field --format=csv >/dev/null 2>&1; eq "nvidia-smi: an unknown field fails" "$?" 1
"$BIN/nvidia-smi" -i 9 --query-gpu=index --format=csv >/dev/null 2>&1; eq "nvidia-smi: a card that is not there fails" "$?" 1
eq "hostname: long" "$(DRY_HOST=boxa.lan "$BIN/hostname")" "boxa.lan"
unset DRY_DIR DRY_CARDS DRY_GPU_NAME
"$BIN/gpu_wait.py" -- true 2>/dev/null; eq "a stub started without run fails" "$?" 1
"$BIN/run" x bash run.sh >/dev/null 2>&1; eq "run: usage without --" "$?" 2

# ---------------------------------------------------------------- the real gpu_wait.py, where there is one: the stub takes every option it has
real=${CLAUDE_BOARD_DIR:+$CLAUDE_BOARD_DIR/scripts/gpu_wait.py}
if [ -f "${real:-/nonexistent}" ]; then
  opts() { python3 "$1" --help | grep -oE -- '^ +--[a-z-]+' | sort; }
  eq "the stub has the real gpu_wait's options" "$(DRY_DIR=$T opts "$BIN/gpu_wait.py")" "$(opts "$real")"
else
  echo "SKIP: CLAUDE_BOARD_DIR is not set: the stub's options are not compared with the real gpu_wait.py's"
fi

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
