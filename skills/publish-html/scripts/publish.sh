#!/usr/bin/env bash
# Publish the repo's changed HTML pages from a plain shell. The artifact tools exist only in an interactive claude
# (not in claude -p), so this starts one in a private tmux server with /publish-html as its first prompt, waits for
# that turn to end, prints its reply and closes the session, then says from the cache which version of each page is
# live and what is still to publish, so the caller has nothing to check again. Run from the repo root.
#
#   bash <skill>/scripts/publish.sh [--new PAGE]   # the arguments go to publish.py and into the prompt
#                                        # PUBLISH_HTML_TIMEOUT: seconds to wait for the reply (default 1800)
#                                        # PUBLISH_HTML_MODEL: model of that session (default: the CLI's own); haiku is enough
set -euo pipefail

here=$(dirname "$(readlink -f "$0")")
plan=$(python3 "$here/publish.py" "$@")
if [ "$plan" = "[]" ]; then
  echo "没有要发的页（刚提交的那版可能是别的会话先发了）"
  python3 "$here/publish.py" --live
  exit 0
fi

claude=$(command -v claude || echo "$HOME/.local/bin/claude")
id=$(python3 -c 'import uuid; print(uuid.uuid4())')
sock=publish-html
sess="publish-$$"
transcript="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects/$(printf '%s' "$PWD" | sed 's/[^A-Za-z0-9]/-/g')/$id.jsonl"

# a private socket keeps the session off the fleet board; the session is killed on exit unless we time out
tmux -L "$sock" new-session -d -s "$sess" -x 220 -y 50 -c "$PWD" \
  "$claude" --session-id "$id" ${PUBLISH_HTML_MODEL:+--model "$PUBLISH_HTML_MODEL"} --dangerously-skip-permissions \
  "/publish-html${*:+ $*}"
trap 'tmux -L "$sock" kill-session -t "$sess" 2>/dev/null || true' EXIT

# a startup dialog (trusting the folder, the skip-permissions warning, a login) holds the prompt back; the prompt
# landing in the transcript is the sign it started
started=$((SECONDS + 60))
until grep -qs '"type":"user"' "$transcript"; do
  if [ "$SECONDS" -ge "$started" ] || ! tmux -L "$sock" has-session -t "$sess" 2>/dev/null; then
    tmux -L "$sock" capture-pane -p -t "$sess" 2>/dev/null | grep -v '^[[:space:]]*$' | tail -15 >&2 || true
    echo "claude 60 s 内没收到 /publish-html，多半停在启动对话框（信任这个仓库、跳过权限模式的确认、登录）。" \
         "在仓库根手动开一次 claude，把提示都接受了再跑。" >&2
    exit 1
  fi
  sleep 2
done

deadline=$((SECONDS + ${PUBLISH_HTML_TIMEOUT:-1800}))
while :; do
  rc=0
  python3 "$here/reply.py" "$transcript" || rc=$?
  if [ "$rc" = 0 ]; then
    echo "----"
    python3 -c 'import json, sys; print("\0".join(i["page"] for i in json.loads(sys.argv[1])), end="\0")' "$plan" \
      | xargs -0 python3 "$here/publish.py" --live
  fi
  if [ "$rc" != 3 ]; then
    exit "$rc"
  fi
  if ! tmux -L "$sock" has-session -t "$sess" 2>/dev/null; then
    echo "claude 会话退出了，没等到它的回复" >&2
    exit 1
  fi
  if [ "$SECONDS" -ge "$deadline" ]; then
    trap - EXIT
    echo "超时没等到这一轮结束，会话留着：tmux -L $sock attach -t $sess" >&2
    exit 1
  fi
  sleep 5
done
