# shellcheck shell=bash
# launch-head.sh -- the first lines of a launch script, sourced, so that every launch keeps its log
# and its completion mark where watch-job.py finds them.
#
# Copy it into the launch directory (it is part of the pinned snapshot), then in run.sh, before any cd:
#   MODE=${1:?smoke|measure|full}              # leave MODE unset when the launch has one mode
#   on_exit() { touch "$EV/SERVERS_STOP"; }    # optional: what the script does on its way out
#   LAUNCH_ONCE=1                              # optional: a start after one that ended with rc=0 exits 3 and
#                                              # leaves MARK and LOG as they are; after any other end it runs
#   source "$(dirname "$0")/launch-head.sh"
#
# It sets
#   HERE  the absolute directory of the script that sources it
#   EV    where this mode's evidence goes: $HERE/$MODE, or $HERE without MODE, so that the full run
#         does not write over what the smoke left (put CPU samples, environment dumps there too)
#   LOG   $EV/logs/<script>.<host>.log: stdout and stderr are appended to it from here on, so a wait for a
#         line in it ("server up") must look after the last START, or an earlier run's line answers it
#   MARK  $EV/logs/<script>.<host>.EXITED: emptied now, so that a resumed launch does not read as done; a
#         second start while the first still runs on this host exits 3 before it touches MARK or LOG
# and writes START as the run's first line, `EXITED rc=<n>` as its last, in LOG and in MARK:
#   watch-job.py --log '<EV>/logs/*.log' --done 'test -s <EV>/logs/run.<host>.EXITED'
#
# Do not set `trap ... EXIT` as well: it replaces the one here and EXITED is never written. on_exit is
# called with the exit code, on a signal too (HUP, INT, TERM); let it return, not exit.
# A chain (row.sh, then run_eval.sh) is one script that sources this and calls the parts: its mark is
# the chain's. After `exec` there is no EXITED line; a KILL leaves none either.
#
# Run instead of sourced, it says whether the launch a log belongs to is over, for a resume script or --done:
#   bash launch-head.sh ended <log>            # exit 0: the last start or end mark in the log is an end
# It knows START, LAUNCH, LAUNCH_START and LAUNCH_END, EXITED as first words of a line, so logs of scripts
# that do not source this can be asked too. The last line is no answer: gpu_hold.py writes one after the end.

if [ "${BASH_SOURCE[0]}" = "$0" ] && [ "${1:-}" = ended ] && [ $# -eq 2 ]; then
  awk '/^(START|LAUNCH|LAUNCH_START|LAUNCH_END|EXITED) /{l=$0} END{exit l !~ /^(LAUNCH_END|EXITED) /}' "$2"; exit
fi
if [ "${BASH_SOURCE[0]}" = "$0" ] && [[ ${1:-} = -h || ${1:-} = --help ]]; then
  sed -n '2,/^$/s/^# \{0,1\}//p' "$0"; exit 0
fi
: "${BASH_SOURCE[1]:?source launch-head.sh from a launch script}"
HERE=$(cd "$(dirname "${BASH_SOURCE[1]}")" && pwd) || exit 2
case ${MODE:-} in
  "") EV=$HERE ;;
  smoke | measure | full) EV=$HERE/$MODE ;;
  *) echo "launch-head: MODE=$MODE is none of smoke, measure, full" >&2; exit 2 ;;
esac
LOG=$EV/logs/$(basename "${BASH_SOURCE[1]}" .sh).$(hostname -s)
MARK=$LOG.EXITED LOG=$LOG.log
mkdir -p "$EV/logs" || exit 2
# A second start while the first still runs is refused: emptying its mark and writing EXITED into it later
# would read as the first being done. ($$ itself: a script that sourced this and then exec'ed itself.)
_p=$(sed -n 's/^START .* pid=\([0-9]*\) .*/\1/p' "$LOG" 2>/dev/null | tail -n 1 || :)
if [ -n "$_p" ] && [ "$_p" != $$ ] && [ ! -s "$MARK" ] &&
  [[ $(tr '\0' ' ' 2>/dev/null <"/proc/$_p/cmdline") == *"$(basename "${BASH_SOURCE[1]}")"* ]]; then
  echo "launch-head: pid $_p of this script still runs, see $LOG" >&2; exit 3
fi
if [ -n "${LAUNCH_ONCE:-}" ] && grep -q '^EXITED rc=0 ' "$MARK" 2>/dev/null; then
  echo "launch-head: this script already ended with rc=0, see $LOG" >&2; exit 3
fi
: >"$MARK" || exit 2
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
