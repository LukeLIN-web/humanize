---
name: remote-tmux
description: >-
  Use whenever anything must run on a remote machine over ssh — running code, checking files, training, GPU jobs, reading logs. That includes a one-line read (`ssh host uptime`) and a `for h in …; do ssh $h …; done` loop over hosts. Instead of one-shot `ssh host 'cmd'` calls, open one local tmux session, ssh once inside it, then drive the remote shell through tmux send-keys with the skill's rrun.sh. Triggers: remote, ssh, 远端, 远程.
---

# Remote work via tmux (ssh exactly once)

Never use one-shot `ssh host 'cmd'` invocations. All remote work goes through the pattern below; the entire task chain dials a host exactly once, with `ropen.sh`. That includes ssh from inside the remote shell: a second host gets its own session.

## Connection setup

```bash
<skill-dir>/scripts/ropen.sh <private-socket> <S> <host> [<ssh target>]
```

It opens local tmux session `<S>`, dials, dials again after a timeout or a dropped connection, and returns once a shell on `<host>` answers.

1. **Exclusive session name**: `S=<agent>_<purpose>` (e.g. `myagent_train`), one session per host. Never use a session another agent is using — you would interleave commands, fight over the pane, and mix outputs. `ropen.sh` refuses a name that exists: go straight to "Sending" only if that session belongs to your own task chain.
2. **A private socket**, never the default one (inside a tmux-hosted agent a bare `tmux` lands there via `$TMUX`): tools that scan it, such as a session dashboard, open their own windows in your session, and your send-keys then land in another agent's input box. Below, `T="tmux -L <private-socket>"`.
3. **`<host>`** is what `hostname -s` prints on the remote; give the ssh target too when it is another name.

If the task chain works on a GitHub issue, tag the session so CI can close it once the issue closes: `$T set-option -t "=$S:" @issue '<repo>#N'`, or the form the project's rules give.

## Sending

- **Shell commands** to a remote shell go through `<skill-dir>/scripts/rrun.sh <private-socket> "$S" <host> <timeout_s> '<command>'`, not a wrapper of your own. Before every command it asserts the pane is on `<host>`; the command travels base64-encoded, so any quoting, `!` and multiple lines arrive intact; it prints the output and exits with the command's status. Each call runs in its own subshell, so `cd` and `export` do not carry over to the next call: put the environment a command needs in the same call as that command. Output of more than about 2,000 lines is lost (rrun says so; the command still ran): redirect it to a file and read the file.
- **Remote agents and other text** (an agent of your own on the remote, a prompt to it, an answer to an interactive program): `references/remote-agent.md`.

## Reading output / detecting completion

- Read the pane (a prompt or a TUI; rrun already returns shell output): `$T capture-pane -p -t "=$S:" | grep -v '^$' | tail -20`.
- Start long jobs detached (`setsid … > log 2>&1 &`) from this plain ssh shell, not from a tmux on the remote: `setsid` does not leave the pane's cgroup (`tmux-spawn-*.scope`), and systemd-oomd can kill that whole scope under memory pressure. Judge completion by artifacts (files appearing, byte counts growing), not by pane text.
- **Waiting for a long job**: don't check on it with one tool call per look (`sleep`, `tail`, `nvidia-smi`): every look re-reads the whole conversation. Run the orchestrate skill's `<skill-dir>/../orchestrate/scripts/watch-job.py --log <log> --done '<test command>' --state <file> --for 1740` under one Monitor (`timeout_ms` 1800000; on EXPIRED re-arm the same line): it wakes you only when the job is done, fails or stalls. No `until … sleep` loop in `run_in_background`. If the log is not on a disk this machine also sees, run it through rrun in a second session (`$S-wait`), so it does not block the pane you work in.

## Teardown and discipline

- **Keep the tmux alive**: do not kill the session while the task chain is unfinished. Only after everything is confirmed done, `$T kill-session -t "=$S"`. Close each of your own sessions by name, never `kill-server`: the private socket is shared by every session of the same account on that machine, and other sessions keep their shells and ssh tunnels on it.
- Never `pkill -f`.
