# Remote agent CLI

For when the remote side needs an agent of its own that you drive with prompts, instead of shell commands through `rrun.sh`.

Choose the CLI from the running parent, not from this skill's directory: a Codex parent (including a Codex goal) starts `codex`; a Claude Code parent starts `claude`, unless the user explicitly requests another CLI. This choice also applies to further remote collaborators. If the selected CLI is unavailable or fails to start, report the blocker; do not silently substitute another agent. Reuse an existing session only after confirming it belongs to this task chain and runs the selected CLI; leave a mismatched session intact.

When `ropen.sh` finds `$S` already there, or the remote tmux below attaches to an existing session, go on with prompts only if it also already runs the selected CLI.

## Opening a tmux on the remote

Only an agent needs one: it survives a dropped connection (`ropen.sh`'s loop redials; wait for the login with `rrun.sh … 60 true`, then repeat this).
```bash
$T send-keys -t "=$S:" 'tmux new -A -s '"$S" Enter
```
If this attaches to an existing remote session, inspect the pane before sending a shell marker; leave a mismatched session intact and use a new exclusive name. Confirm the remote shell and mark its pane, so the board keeps it off the dashboard cards (the `@issue` part only if you tagged the local one):
```bash
<skill-dir>/scripts/rrun.sh <private-socket> "$S" <host> 60 'tmux set-option -p @fleet-passive 1; tmux set-option @issue <tag>'
```
In this layer output taller than the pane is lost, and a long job must not be started from it (SKILL.md, *Reading output*). When the agent is done, `exit` its shell so the remote session closes.

## Starting the CLI

Run **one** of the following.

For a **Codex parent** (including a Codex goal), start the interactive Codex TUI. Keep it in this pane with `--no-daemon`, so the board can still map it to its session, and skip the startup update picker:
```bash
$T send-keys -t "=$S:" 'cd <remote-workdir> && codex --no-daemon -c check_for_update_on_startup=false' Enter
```

For a **Claude Code parent**:
```bash
$T send-keys -t "=$S:" 'cd <remote-workdir> && claude' Enter
```
Wait until the selected CLI has finished starting (its input box / prompt appears in capture-pane) before sending the first prompt. Pass the selected CLI in the collaborator's handoff so any further remote collaborators use it too.

## Sending prompts

Also for an answer to an interactive program. Send the text and the Enter separately; send the text with `-l` (literal, so tmux does not interpret `;`, `$`, etc.):
```bash
$T send-keys -t "=$S:" -l '<prompt text>'
sleep 1
$T send-keys -t "=$S:" Enter
```
