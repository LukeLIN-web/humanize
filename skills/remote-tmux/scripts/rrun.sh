#!/usr/bin/env bash
# rrun.sh <socket> <target> <host> <timeout_s> <command...>
# rrun.sh <socket> <target> <host> <timeout_s> <<'E'     the command comes from stdin (or < script.sh)
# rrun.sh <socket> <target>                              prints the last 20 non-blank lines of the pane
# Runs one command in the remote shell that tmux pane <target> (on socket <socket>) holds, and
# prints its output; exits with its status, 2 if the session does not exist, 3 if the pane is not on
# <host>, 124 on timeout (the command keeps running in the pane).
# - <host> is what `hostname -s` prints there. A dropped ssh leaves the pane on the local
#   shell, which would otherwise run the command and report local data as remote.
# - The command travels base64-encoded and runs in a subshell where `clear` does nothing:
#   quotes, '' and ! arrive intact, and cd / export do not leak into later calls.
# - Output of more than about 2,000 lines (tmux's scrollback), or taller than the pane under a tmux
#   on the remote, is lost (rrun says so): redirect it to a file and read that.
set -u
usage() { sed -n 2,13p "$0" >&2; exit 2; }
[ $# -eq 2 ] || [ $# -ge 4 ] || usage
sock=$1 tgt=$2
case $tgt in [=%@$]*|*:*) ;; *) tgt="=$tgt:" ;; esac # a bare name also matches a longer one it begins
T="tmux -L $sock"; u=$(date +%s%N | tail -c 9)
$T has-session -t "$tgt" 2>/dev/null || { echo "rrun: no tmux session $tgt on socket $sock" >&2; exit 2; }
if [ $# -eq 2 ]; then $T capture-pane -p -t "$tgt" | grep -v '^[[:space:]]*$' | tail -20; exit; fi
host=$3 to=$4; shift 4
if [ $# -gt 0 ]; then cmd=$*
else # no command and nobody writing one (a terminal, /dev/null, a pipe left open) must not hang the caller
  [[ $to =~ ^[0-9]+$ ]] && [ ! -t 0 ] && cmd=$(timeout 5 cat) && [ -n "$cmd" ] ||
    { echo "rrun: no command: give it as the fifth argument, or on stdin, which has to end within 5 s" >&2; usage; }
fi
b64=$(printf '%s' "$cmd" | base64 -w0)
$T send-keys -t "$tgt" -X cancel 2>/dev/null # leave copy mode, or the keys are swallowed
$T send-keys -t "$tgt" -l "[ \"\$(hostname -s)\" = $host ] && { echo B_${u}_\$(echo X); ( alias clear=:; eval \"\$(echo $b64 | base64 -d)\" ); echo M_${u}_RC=\$?_E; } || echo W_${u}_\$(echo WRONG_HOST)"
sleep 0.3
$T send-keys -t "$tgt" Enter
for ((i = 0; i < to; i++)); do
  out=$($T capture-pane -p -J -S - -t "$tgt")
  if grep -q "^W_${u}_WRONG_HOST" <<<"$out"; then echo "WRONG HOST: the pane is not on $host: the ssh line never ran, the connection dropped, or the remote shell was exited" >&2; exit 3; fi
  [ $i -ne 5 ] || grep -q "^B_${u}_X" <<<"$out" || echo "rrun: not started after 5 s: the ssh login or an earlier command still holds this pane, and this one is queued behind it. If the earlier command is yours and no longer wanted, send C-c to the pane" >&2
  rc=$(sed -n "s/.*M_${u}_RC=\([0-9][0-9]*\)_E.*/\1/p" <<<"$out" | tail -1)
  if [ -n "$rc" ]; then
    awk -v b="B_${u}_X" -v m="M_${u}_RC=" '{ sub(/ +$/, "") }
      on && index($0, m) { s = substr($0, 1, index($0, m) - 1); if (s != "") print s; exit }
      on { print }  index($0, b) == 1 { on = 1 }
      END { if (!on) print "rrun: output scrolled out of the pane (more than tmux keeps, or the screen was cleared); the command ran and rrun exits with its status: redirect its output to a file on a disk this machine also sees (not a local temp dir) and read the file" > "/dev/stderr" }' <<<"$out"
    exit "$rc"
  fi
  sleep 1
done
echo "TIMEOUT after ${to}s: the command is still running in the pane and a further rrun queues behind it. To keep waiting, run rrun again with the command 'true' and a longer timeout: it returns when this one ends, and this one's status is the M_${u}_RC= line in the pane. Pane tail:" >&2
$T capture-pane -p -t "$tgt" | grep -v '^[[:space:]]*$' | tail -15 >&2
exit 124
