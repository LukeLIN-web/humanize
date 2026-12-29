#!/usr/bin/env bash
# ropen.sh <socket> <S> <host> [<ssh target>]
# Opens tmux session <S> on the private socket <socket>, dials <ssh target> (default <host>) in it, dials
# again after a timeout or a dropped connection, and waits for the login: exits 0 once a shell on <host>
# (what `hostname -s` prints there) ran a command, 2 if <S> already exists, else as rrun.sh, which prints why.
set -u
[ $# -ge 3 ] && [ $# -le 4 ] || { sed -n 2,5p "$0" >&2; exit 2; }
T="tmux -L $1"
if $T has-session -t "=$2" 2>/dev/null; then
  echo "ropen: session $2 already exists on socket $1: use it only if it belongs to your own task chain, else pick another name" >&2
  exit 2
fi
$T new-session -d -s "$2" -x 220 -y 500 || exit 2
$T send-keys -t "=$2:" "until ssh ${4:-$3}; do sleep 8; done" Enter
exec "$(dirname "$(readlink -f "$0")")/rrun.sh" "$1" "$2" "$3" 60 true
