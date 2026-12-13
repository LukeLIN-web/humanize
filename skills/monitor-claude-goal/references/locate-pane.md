# When tick-state.py finds no pane

Read by `monitor-claude-goal` only when `tick-state.py` reports no pane for the target (§2.2). Try these in order:

1. **One command (preferred):** `<board.dir>/scripts/locate-session.sh <session-id-or-≥8-char-prefix>`, where `board.dir` is the claude-board checkout named in the fleet config (`~/.humanize/fleet.yaml`) → JSON with `{pid, cwd, transcript_path, tty, tmux_pane, tmux_target}`. Standalone (bash+jq+tmux, no server). Equivalent if the fleet server is up: `GET http://127.0.0.1:7878/api/locate/<session-id>`, which also covers live **Codex** sessions.
2. **Content matching (last resort):** narrow candidates by `pane_current_path` == transcript cwd, then match distinctive recent transcript strings against `capture-pane` output. Require a decisive match — **never guess**.
