#!/usr/bin/env bash
#
# relay-watch.sh -- stands in for the Monitor of a session that was closed while its long job
# resumes by itself (references/handoff.md): runs the launch directory's watch.sh ten
# minutes at a time with its own --state and sends every line it prints, other than EXPIRED, to
# one board card after a one-line title.
#
#   cd <launch dir>; setsid nohup bash <skill>/scripts/relay-watch.sh watch.sh <card> '<title>' [watch.sh args...] </dev/null >/dev/null 2>&1 &
#
# <card> is what claude-board's board-send.py takes (a session name, such as a repo's dispatcher).
# Stop the session's Monitor on the same watch.sh first: the two would share --state.
# Writes relay.pgid and relay.<host>.log next to watch.sh. Stop: kill -TERM -- -$(cat relay.pgid), logged as
# `RELAY_END stopped by TERM`: the scan then tells a relay somebody stopped from one that died.
# One relay per directory: a second one started there while the first runs logs RELAY_REFUSED and exits 2.
# The log's RELAY_START line ends with the command that starts this relay again, and every run of
# watch.sh logs a `watch rc=` line: todo-dispatch's scan.py reads the log a ledger item names.
#
# watch.sh runs with WATCH_JOB, the watch-job.py next to this script (the path watch.sh has for the
# session's host may not exist on this one: it calls "${WATCH_JOB:-<that path>}"), and WATCH_RELAY=1,
# on which watch-job.py drops a --pid that is not on this host; its PID_IGNORED line is logged once, not sent.
#
# After each run of watch.sh:
#   exit 0 (DONE)                         send, exit 0
#   exit 2 (EXITED, NO_PID, bad args)     send, exit 2: running it again cannot change it
#   EXPIRED (ran its full --for)          send what came before it, run again at once
#   anything else (watch.sh crashed)      send, run again after 60 s
# Text identical to the previous round's is not sent again (a crash that repeats every minute).
# board-send.py is $CLAUDE_BOARD_DIR/scripts/board-send.py, else under board.dir of the fleet
# config ($HUMANIZE_FLEET_CONFIG, else ~/.humanize/fleet.yaml). It sends through the fleet's board as
# todo-dispatch's dispatch.py reaches it (a host's own board shows only its own cards unless it has
# peers, so a card that moved to another host would not be found); if that board cannot be reached,
# through this host's. A failed send is tried again up to four times, RELAY_RETRY_S (30) seconds apart
# (a loaded board can miss a card for a moment, and DONE is sent once), then logged as SEND_FAILED.

set -u
case ${1:-} in -h | --help) sed -n '3,/^$/s/^# \{0,1\}//p' "$0"; exit 0 ;; esac
[ $# -ge 3 ] || { sed -n '3,9p' "$0" >&2; echo "what it does and sends: --help" >&2; exit 2; }
SELF=$(readlink -f "$0"); W=$(readlink -f "$1"); TO=$2; TITLE=$3; shift 3
[ -f "$W" ] || { echo "relay-watch: no watch script $W" >&2; exit 2; }
D=$(dirname "$W")
BOARD=${CLAUDE_BOARD_DIR:-$(python3 -c 'import os, yaml
p = os.environ.get("HUMANIZE_FLEET_CONFIG") or os.path.expanduser("~/.humanize/fleet.yaml")
print(os.path.expanduser(((yaml.safe_load(open(p)) or {}).get("board") or {}).get("dir", "")))' 2>/dev/null)}
BS=$BOARD/scripts/board-send.py
DSP=$(dirname "$SELF")/../../todo-dispatch/scripts
[ -n "$BOARD" ] && [ -f "$BS" ] || {
  echo "relay-watch: no board-send.py at '$BS': set CLAUDE_BOARD_DIR to the claude-board checkout" >&2; exit 2; }

exec >>"$D/relay.$(hostname -s).log" 2>&1
# one relay per directory: a second one would take over relay.pgid and the log of a relay still running
old=$(cat "$D/relay.pgid" 2>/dev/null)
if [ -n "$old" ] && mapfile -d '' -t a 2>/dev/null </proc/"$old"/cmdline && [ "${a[1]##*/}" = relay-watch.sh ]; then
  w=${a[2]}; [ "${w:0:1}" = / ] || w=$(readlink /proc/"$old"/cwd)/$w
  if [ "$(dirname "$(readlink -f "$w")")" = "$D" ]; then
    echo "$(date -Is) RELAY_REFUSED: relay $old still watches from $D. One relay per directory: give the other its own" \
      "directory with a one-line watch.sh (exec bash $(printf %q "$W") <its arguments> \"\$@\") and start it there."
    exit 2
  fi
fi
ps -o pgid= -p $$ | tr -d ' ' >"$D/relay.pgid"
trap 'echo "$(date -Is) RELAY_END stopped by TERM"; exit 143' TERM
echo "$(date -Is) RELAY_START pgid=$(cat "$D/relay.pgid") to=$TO restart: cd $(printf %q "$D");" \
  "CLAUDE_BOARD_DIR=$(printf %q "$BOARD") setsid nohup bash $(printf '%q ' "$SELF" "$W" "$TO" "$TITLE" "$@")</dev/null >/dev/null 2>&1 &"
last="" note=""
while :; do
  out=$(WATCH_RELAY=1 WATCH_JOB=$(dirname "$SELF")/watch-job.py bash "$W" "$@" --for 600 2>&1); rc=$?
  [ -n "$note" ] || { note=$(grep '^PID_IGNORED' <<<"$out") && echo "$note"; }
  msg=$(grep -vE '^(EXPIRED|PID_IGNORED)' <<<"$out" | grep -v '^[[:space:]]*$' | head -c 2500)
  echo "$(date -Is) watch rc=$rc, $(grep -c . <<<"$msg") lines to send"
  if [ -n "$msg" ] && [ "$msg" != "$last" ]; then
    printf '%s\n' "$msg"
    fleet=$(timeout 30 python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import dispatch; print(dispatch.URL); print(dispatch.TOKEN)' "$DSP" 2>/dev/null) || fleet=""
    url=${fleet%%$'\n'*}; tok=${fleet#*$'\n'}; [ -n "$fleet" ] || tok=""
    for try in 1 2 3 4 5; do
      [ $try = 1 ] || sleep "${RELAY_RETRY_S:-30}"
      printf '%s %s\n' "$TITLE" "$msg" | CLAUDE_BOARD_URL=$url CLAUDE_BOARD_TOKEN=$tok timeout 60 python3 "$BS" "$TO" -; src=$?
      [ $src != 0 ] || break
    done
    if [ $src = 0 ]; then echo "$(date -Is) SENT"; else echo "$(date -Is) SEND_FAILED rc=$src"; fi
  fi
  last=$msg
  case $rc in
    0) echo "$(date -Is) RELAY_END done"; exit 0 ;;
    2) echo "$(date -Is) RELAY_END watch exit 2"; exit 2 ;;
  esac
  grep -q '^EXPIRED' <<<"$out" || sleep 60
done
