# shellcheck shell=bash
# launch-head.sh -- the first lines of a launch script, sourced, so that every launch keeps its log
# and its completion mark where watch-job.py finds them.
#
# Copy it into the launch directory (it is part of the pinned snapshot), then in run.sh, before any cd:
#   MODE=${1:?smoke|measure|full}              # leave MODE unset when the launch has one mode
#   on_exit() { touch "$EV/SERVERS_STOP"; }    # optional: what the script does on its way out
#   source "$(dirname "$0")/launch-head.sh"
#
# It sets
#   HERE  the absolute directory of the script that sources it
#   EV    where this mode's evidence goes: $HERE/$MODE, or $HERE without MODE, so that the full run
#         does not write over what the smoke left (put CPU samples, environment dumps there too)
#   LOG   $EV/logs/<script>.<host>.log: stdout and stderr are appended to it from here on, so a wait for a
#         line in it ("server up") must look after the last START, or an earlier run's line answers it
#   MARK  $EV/logs/<script>.<host>.EXITED: emptied now, so that a resumed launch does not read as done
# and writes START as the run's first line, `EXITED rc=<n>` as its last, in LOG and in MARK:
#   watch-job.py --log '<EV>/logs/*.log' --done 'test -s <EV>/logs/run.<host>.EXITED'
#
# Do not set `trap ... EXIT` as well: it replaces the one here and EXITED is never written. on_exit is
# called with the exit code, on a signal too (HUP, INT, TERM); let it return, not exit.
# A chain (row.sh, then run_eval.sh) is one script that sources this and calls the parts: its mark is
# the chain's. After `exec` there is no EXITED line; a KILL leaves none either.

: "${BASH_SOURCE[1]:?source launch-head.sh from a launch script}"
HERE=$(cd "$(dirname "${BASH_SOURCE[1]}")" && pwd) || exit 2
case ${MODE:-} in
  "") EV=$HERE ;;
  smoke | measure | full) EV=$HERE/$MODE ;;
  *) echo "launch-head: MODE=$MODE is none of smoke, measure, full" >&2; exit 2 ;;
esac
LOG=$EV/logs/$(basename "${BASH_SOURCE[1]}" .sh).$(hostname -s)
MARK=$LOG.EXITED LOG=$LOG.log
mkdir -p "$EV/logs" && : >"$MARK" || exit 2
exec >>"$LOG" 2>&1 || exit 2

_launch_exit() {
  trap '' HUP INT TERM   # a second signal must not end the script before the mark is written
  if declare -F on_exit >/dev/null; then on_exit "$1" || :; fi
  echo "EXITED rc=$1 $(date -Is)" >"$MARK"
  cat "$MARK"
}
trap '_launch_exit $?' EXIT
# without these a script ended by a signal reaches its EXIT trap with rc 0
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

echo "START $(date -Is) host=$(hostname -s) pgid=$(ps -o pgid= $$ | tr -d ' ') pid=$$ mode=${MODE:--} args=$*"
