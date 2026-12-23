---
name: remote-tmux
description: >-
  Use whenever anything must run on a remote machine over ssh — running code, checking files, training, GPU jobs, reading logs. That includes a one-line read (`ssh host uptime`) and a `for h in …; do ssh $h …; done` loop over hosts. Instead of one-shot `ssh host 'cmd'` calls, open one local tmux session, ssh once inside it, then drive the remote shell through tmux send-keys with the skill's rrun.sh. Triggers: remote, ssh, 远端, 远程.
---

# Remote work via tmux (ssh exactly once)

Never use one-shot `ssh host 'cmd'` invocations. All remote work goes through the pattern below; the entire task chain performs ssh exactly once, at step 2. That includes ssh from inside the remote shell: a second host gets its own session (steps 1–4 with its own `$S`).

## Connection setup

1. **Exclusive session name**: `S=<agent>_<purpose>` (e.g. `myagent_train`). Never reuse a session another agent is using — you would interleave commands, fight over the pane, and mix outputs. Check first with `tmux -L <private-socket> has-session -t "$S" 2>/dev/null` (socket: step 2); skip straight to "Sending" only if it belongs to your own task chain.

2. **Open the local tmux on a private socket and ssh**:
   ```bash
   T="tmux -L <private-socket>"   # every tmux call of the chain goes through $T; an exact-match pane target is "=$S:", with the colon
   $T new-session -d -s "$S" -x 220 -y 500   # tall: output taller than the pane is lost under the remote tmux layer
   $T send-keys -t "$S" 'until ssh <host>; do sleep 8; done' Enter   # redials after a timeout or a dropped connection
   ```
   Never the default socket (inside a tmux-hosted agent a bare `tmux` lands there via `$TMUX`): tools that scan it, such as a session dashboard, open their own windows in your session, and your send-keys then land in another agent's input box.
   If the task chain works on a GitHub issue, tag this session, and in step 4 the remote tmux layer, so CI can close both once the issue closes: `$T set-option -t "=$S:" @issue <tag>`, in the form the project's rules give, `<repo>#N` unless they say otherwise: other repos' reapers on the same box also close sessions by `@issue`, and a bare `N` matches their issue N too.

3. **Wait for login** with the shell-command helper (see "Sending"), bounded, never a fixed sleep:
   ```bash
   <skill-dir>/scripts/rrun.sh <private-socket> "$S" <host> 60 true
   ```
   `<host>` is what `hostname -s` prints on the remote, not the alias you ssh to. Exit 0: a shell on `<host>` ran the command. Exit 3: the pane is on another machine (the ssh line never ran, or the remote shell was exited). Exit 124 prints the pane tail (password or host-key prompt, or ssh still failing).

4. **Open the remote tmux** (it survives a dropped connection: step 2's loop redials, then repeat steps 3 and 4):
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
- Start long jobs detached (`setsid … > log 2>&1 &`) and judge their completion by artifacts (files appearing, byte counts growing), not by pane text.
- **Start a long job from a session that skipped step 4** (plain ssh shell): `setsid` does not leave the cgroup, so a job started in the remote tmux stays in `user@<uid>.service/tmux-spawn-*.scope`, which systemd-oomd kills whole under memory pressure on hosts where it watches that service. After the start, `/proc/<pid>/cgroup` must read `session-N.scope`.
- **Waiting for a long job**: don't check on it with one tool call per look (`sleep`, `tail`, `nvidia-smi`): every look re-reads the whole conversation. Run the orchestrate skill's `<skill-dir>/../orchestrate/scripts/watch-job.py --log <log> --done '<test command>' --state <file> --for 1740` under one Monitor (`timeout_ms` 1800000; on EXPIRED re-arm the same line): it wakes you only when the job is done, fails or stalls. No `until … sleep` loop in `run_in_background`. If the log is not on a disk this machine also sees, run it through rrun in a second session (`$S-wait`), so it does not block the pane you work in. When that Monitor is stopped or expires, send `C-c` to the session before re-arming: the remote command outlives the Monitor, and the next rrun queues behind it without a word.

## Teardown and discipline

- **Keep the tmux alive**: do not kill the session while the task chain is unfinished. Only after everything is confirmed done, `$T kill-session -t "$S"` locally; the remote tmux is usually left in place for later inspection. Close each of your own sessions by name, never `kill-server`: the private socket is shared by every session of the same account on that machine, and other sessions keep their shells and ssh tunnels on it.
- Never `pkill -f`.
