#!/usr/bin/env python3
"""supervise.py -- run one process of a launch, a model server or an evaluation, and leave nothing of it behind.

Copy it into the launch directory (it is part of the pinned snapshot) and start the command through it, inside
the wrapper that holds the card, so that the card and the locks are given back only once everything is gone:

    gpu_hold.py use 3 -- python3 supervise.py serve logs/grace vllm serve <weights> --shutdown-timeout 600 ...
    gpu_hold.py use 3 -- python3 supervise.py job   logs/grace python3 eval.py ...

The command runs in a session of its own; the exit code is the command's, 128+n when signal n ended it. It is
stopped when this process gets TERM, INT or HUP, or when the process that started this one is gone:
  job    TERM to the command, and to every process below it too once the grace file is there.
  serve  a vLLM server. Its frontend sends KILL to an engine that is still there when it gets TERM itself, and to
         one it sees leaving, and a KILL under CUDA MPS can take down the other processes on the card. So: freeze
         the frontend, TERM the engine, wait until it is gone, then TERM the frontend. When there is no engine:
           not born yet     a frontend with nothing below it is stopped at once. Something below it may be an
                            engine that has not taken its name yet: wait up to ENGINE_LATE_S (300 s) for that,
                            then take what has the GPU open for the engine; if nothing has, TERM all of it
           died before      the frontend is stopped at once
         For a server without an engine process of that name, use job.
Then everything the command left gets TERM, a child in a session of its own (setsid, torchrun's ranks) as well:
its orphans become children of this process. That is also done after a command that ended by itself.

Nothing here sends KILL. What ignores TERM for the grace time is named once in a line `ERROR STILL_RUNNING ...`
(watch-job.py wakes on it), again every 5 minutes, and waited for: whether to KILL it is for the rules of that
host. An engine that gets TERM while it loads its weights is named there too and is not hung: it leaves minutes
later, and the card and the locks are kept until then. The grace file holds that time in seconds and may be
written while the command runs, e.g. a short one by a memory guard before it stops the job; without the file it
is 300.

vLLM KILLs by itself, too: give it --shutdown-timeout (its default, 0, does not wait for requests in flight), on
several cards VLLM_WORKER_SHUTDOWN_TIMEOUT_SECONDS, and a VLLM_ENGINE_READY_TIMEOUT_S longer than your own limit.
"""
import ctypes
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ENGINE = "VLLM::EngineCor"      # as /proc/<pid>/comm has it, cut to 15 characters
ENGINE_LATE = float(os.environ.get("ENGINE_LATE_S", 300))
PR_SET_CHILD_SUBREAPER = 36


def read(pid, name):
    try:
        return Path(f"/proc/{pid}/{name}").read_text(errors="replace")
    except OSError:
        return ""


def stat(pid):
    """(state, parent) of a process, ("", 0) when it is gone."""
    rest = read(pid, "stat").rpartition(")")[2].split()
    return (rest[0], int(rest[1])) if rest else ("", 0)


def alive(pid):
    return stat(pid)[0] not in ("", "Z", "X")


def children(pid):
    for f in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            yield from map(int, f.read_text().split())
        except OSError:
            pass


def tree(pid):
    """Every live process below pid."""
    for p in children(pid):
        if alive(p):
            yield p
            yield from tree(p)


def engines(pid):
    return [p for p in tree(pid) if read(p, "comm").startswith(ENGINE)]


def on_gpu(pid):
    try:
        return any(os.readlink(f).startswith("/dev/nvidia") for f in Path(f"/proc/{pid}/fd").iterdir())
    except OSError:
        return False


def names(pids):
    return " ".join(f"{p}({read(p, 'comm').strip()})" for p in pids)


def send(pids, sig=signal.SIGTERM):
    for p in pids:
        try:
            os.kill(p, sig)
        except ProcessLookupError:
            pass


def grace():
    try:
        return float(grace_file.read_text())
    except (OSError, ValueError):
        return 300


def wait_until(ready, pids, what, advice=""):
    warn = time.monotonic() + grace()
    while left := [p for p in pids if not ready(p)]:
        if time.monotonic() >= warn:
            print(f"ERROR {what}, no KILL sent, still waiting:", names(left) + advice, flush=True)
            warn = time.monotonic() + 300
        time.sleep(.2)


def wait_gone(pids):
    wait_until(lambda p: not alive(p), pids, "STILL_RUNNING after TERM", ". An engine still loading weights leaves "
               "minutes after TERM; keep the card and the locks and wait. Before any KILL or MPS command read this host's "
               "rule on stopping engines.")


def freeze(pid):
    """STOP pid and wait until every thread of it stands still, so that it starts nothing any more; False when it
    ended instead."""
    send([pid], signal.SIGSTOP)
    threads = Path(f"/proc/{pid}/task")
    wait_until(lambda p: not alive(p) or all(stat(f"{p}/task/{t.name}")[0] in ("T", "t", "") for t in threads.glob("*")),
               [pid], "NOT_FROZEN after STOP")
    return alive(pid)


def stop_server(front, engine_seen):
    late = time.monotonic() + (0 if engine_seen else ENGINE_LATE)
    while freeze(front):
        below = list(tree(front))
        found = engines(front)
        if found or not below:
            break
        if time.monotonic() >= late:
            found = [p for p in below if on_gpu(p)]     # whatever its name, a KILL of it is what must not happen
            break
        send([front], signal.SIGCONT)
        time.sleep(1)
    else:
        return
    # the engine's own parent as well, when the command is a shell around the server
    fronts = {front} | {stat(p)[1] for p in found} & set(below) - set(found)
    for p in fronts - {front}:
        freeze(p)
    print("ENGINE_TERM", names(found) or f"no engine; below the frontend: {names(below) or 'nothing'};", "frontend", front,
          flush=True)
    send(found or below)
    wait_gone(found)            # not for `below`: Python's resource_tracker ignores TERM and ends with its parent
    send(fronts)
    send(fronts, signal.SIGCONT)


def request_stop(*_):
    global stopping
    stopping = True


if __name__ == "__main__":
    if len(sys.argv) < 4 or sys.argv[1] not in ("serve", "job"):
        sys.exit("usage: supervise.py serve|job <grace file> <command> [argument ...]")
    kind, grace_file, command = sys.argv[1], Path(sys.argv[2]), sys.argv[3:]
    stopping, engine_seen, parent = False, False, os.getppid()
    if ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0):
        sys.exit("supervise: cannot become the parent of orphans (PR_SET_CHILD_SUBREAPER)")
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, request_stop)
    job = subprocess.Popen(command, close_fds=False, start_new_session=True)   # the claim's lock fds go down with it
    while job.poll() is None:
        engine_seen = engine_seen or kind == "serve" and bool(engines(job.pid))
        if stopping or os.getppid() != parent:
            if kind == "serve":
                stop_server(job.pid, engine_seen)
            else:
                send([*tree(job.pid), job.pid] if grace_file.exists() else [job.pid])
            wait_gone([job.pid])
            break
        for p in children(os.getpid()):         # orphans that ended while the job goes on
            if p != job.pid and stat(p)[0] == "Z":
                os.waitpid(p, 0)
        time.sleep(.3)
    rc = job.wait()
    while left := list(tree(os.getpid())):
        print("LEFTOVER TERM", names(left), flush=True)
        send(left)
        wait_gone(left)
    sys.exit(rc if rc >= 0 else 128 - rc)
