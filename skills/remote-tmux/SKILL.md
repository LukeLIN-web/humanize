---
name: remote-tmux
description: >-
  Use whenever anything must run on a remote machine over ssh — running code, checking files, training, GPU jobs, reading logs. That includes a one-line read (`ssh host uptime`) and a `for h in …; do ssh $h …; done` loop over hosts. Instead of one-shot `ssh host 'cmd'` calls, open one local tmux session, ssh once inside it, then drive the remote shell through tmux send-keys with the skill's rrun.sh. Triggers: remote, ssh, 远端, 远程.
---

# Remote work via tmux (ssh exactly once)

Never use one-shot `ssh host 'cmd'` invocations. All remote work goes through the pattern below; the entire task chain performs ssh exactly once, at step 2. That includes ssh from inside the remote shell: a second host gets its own session (steps 1–4 with its own `$S`).

## One-time connection setup (once per task chain)

1. **Exclusive session name**: `S=<agent>_<purpose>` (e.g. `myagent_train`). Never reuse a session another agent is using — you would interleave commands, fight over the pane, and mix outputs. Check first with `tmux -L <private-socket> has-session -t "$S" 2>/dev/null` (socket: step 2); skip straight to "Sending" only if it belongs to your own task chain.

2. **Open the local tmux on a private socket and ssh (the only ssh of the whole workflow)**:
   ```bash
   T="tmux -L <private-socket>"   # every tmux call of the chain goes through $T
   $T new-session -d -s "$S" -x 220 -y 500   # tall: output taller than the pane is lost under the remote tmux layer
   $T send-keys -t "$S" 'ssh <host>' Enter
   ```
   Never the default socket (inside a tmux-hosted agent a bare `tmux` lands there via `$TMUX`): tools that scan it, such as a session dashboard, open their own windows in your session, and your send-keys then land in another agent's input box.
   If the task chain works on a GitHub issue, tag this session, and in step 4 the remote tmux layer, so CI can close both once the issue closes: `$T set-option -t "=$S:" @issue <tag>`, in the form the project's rules give, `<repo>#N` unless they say otherwise: other repos' reapers on the same box also close sessions by `@issue`, and a bare `N` matches their issue N too.

3. **Wait for login** with the shell-command helper (see "Sending"), bounded, never a fixed sleep:
   ```bash
   <skill-dir>/scripts/rrun.sh <private-socket> "$S" <host> 60 true
   ```
   `<host>` is what `hostname -s` prints on the remote, not the alias you ssh to. Exit 0: a shell on `<host>` ran the command. Exit 2: no such local session. Exit 3: ssh failed and the pane is back on the local shell. Exit 124 prints the pane tail (password or host-key prompt, refused connection).

4. **Open the remote tmux** (it survives a dropped connection: when rrun exits 3, send `ssh <host>` again in the same local session, then repeat steps 3 and 4):
   ```bash
   $T send-keys -t "$S" 'tmux new -A -s '"$S" Enter
   ```
   If this attaches to an existing remote session, inspect the pane before sending a shell marker; leave a mismatched session intact and use a new exclusive name. Confirm the remote shell and mark its pane, so the board keeps it off the dashboard cards (the `@issue` part only if step 2 set one):
   ```bash
   <skill-dir>/scripts/rrun.sh <private-socket> "$S" <host> 60 'tmux set-option -p @fleet-passive 1; tmux set-option @issue <tag>'
   ```

## Sending

- **Shell commands** to a remote shell go through `<skill-dir>/scripts/rrun.sh <private-socket> "$S" <host> <timeout_s> '<command>'`, not a wrapper of your own. Before every command it asserts the pane is on `<host>`; the command travels base64-encoded, so any quoting, `!` and multiple lines arrive intact; it prints the output and exits with the command's status. Each call runs in its own subshell, so `cd` and `export` do not carry over to the next call: put the environment a command needs in the same call as that command. Output taller than the pane is lost (rrun says so; the command still ran): redirect it to a file and read the file.
- **Remote agents and other text** (an agent of your own started on the remote after step 4, a prompt to it, an answer to an interactive program): `references/remote-agent.md`.

## Reading output / detecting completion

- Read the pane (a prompt or a TUI; rrun already returns shell output): `$T capture-pane -p -t "$S" | grep -v '^$' | tail -20`.
- Completion: an rrun that times out (exit 124) leaves its command running in the pane, and a further rrun queues behind it; rrun with the command `true` and a longer timeout waits for it. Start long jobs detached (`setsid … > log 2>&1 &`) and judge their completion by artifacts (files appearing, byte counts growing), not by pane text.
- **Waiting for a long job**: don't check on it with one tool call per look (`sleep`, `tail`, `nvidia-smi`): every look re-reads the whole conversation. Start one waiter with `run_in_background` that exits only when the job has finished or stopped making progress, and prints a few lines; the harness wakes you when it exits. If the job's files are on a disk this machine also sees, the waiter is a local loop over them; otherwise run it through rrun in a second session (`$S-wait`), so it does not block the pane you work in:
  ```bash
  until [ -e <done-file> ] || [ $(( $(date +%s) - $(stat -c %Y <log>) )) -gt 1800 ]; do sleep 60; done; tail -5 <log>
  ```

## Teardown and discipline

- **Keep the tmux alive**: do not kill the session while the task chain is unfinished. Only after everything is confirmed done, `$T kill-session -t "$S"` locally; the remote tmux is usually left in place for later inspection. Close each of your own sessions by name, never `kill-server`: the private socket is shared by every session of the same account on that machine, and other sessions keep their shells and ssh tunnels on it.
- Never `pkill -f`.
