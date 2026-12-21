# Remote agent CLI

For when the remote side needs an agent of its own that you drive with prompts, instead of shell commands through `rrun.sh`. Steps refer to SKILL.md.

Choose the CLI from the running parent, not from this skill's directory: a Codex parent (including a Codex goal) starts `codex`; a Claude Code parent starts `claude`, unless the user explicitly requests another CLI. This choice also applies to further remote collaborators. If the selected CLI is unavailable or fails to start, report the blocker; do not silently substitute another agent. Reuse an existing session only after confirming it belongs to this task chain and runs the selected CLI; leave a mismatched session intact.

When step 1 finds `$S`, or step 4 attaches to an existing remote session, go on with prompts only if it also already runs the selected CLI.

## Starting the CLI (after step 4's `@fleet-passive`)

Then run **one** of the following.

For a **Codex parent** (including a Codex goal), start the interactive Codex TUI. Keep it in this pane with `--no-daemon`, so the board can still map it to its session, and skip the startup update picker:
```bash
$T send-keys -t "$S" 'cd <remote-workdir> && codex --no-daemon -c check_for_update_on_startup=false' Enter
```

For a **Claude Code parent**:
```bash
$T send-keys -t "$S" 'cd <remote-workdir> && claude' Enter
```
Wait until the selected CLI has finished starting (its input box / prompt appears in capture-pane) before sending the first prompt. Pass the selected CLI in the collaborator's handoff so any further remote collaborators use it too.

## Sending prompts

Also for an answer to an interactive program. Send the text and the Enter separately; send the text with `-l` (literal, so tmux does not interpret `;`, `$`, etc.):
```bash
$T send-keys -t "$S" -l '<prompt text>'
sleep 1
$T send-keys -t "$S" Enter
```
