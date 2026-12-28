#!/usr/bin/env python3
"""Where a Codex CLI thread stands: its native goal, process and rollout.

usage: codex_thread.py goals DIR [DIR ...]
       codex_thread.py rollout <thread-id>

goals    one JSON line per active goal whose thread a live Codex process on this host
         holds open and whose cwd is under one of DIR: the CodexGoal event that
         goal-monitor-spawn.sh --codex-goals feeds itself. A login can be shared, so DIR
         says whose goals these are.
rollout  the thread's rollout file (a subagent's id works too)

The goal's state is Codex's own record, goals_1.sqlite: it changes on complete, pause,
clear and a usage limit, also in the middle of a turn that runs for hours.
"""
import glob
import json
import os
import re
import sqlite3
import sys

UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
# What a live Codex process keeps open for each thread it runs. A long thread can go on
# in further rollout files, rollout-<time>-<thread>_<page>.jsonl.
HELD = re.compile(rf"/(?:thread-writer-locks/({UUID})\.lock|rollout-[\dT-]+?-({UUID})(?:_[^/]+)?\.jsonl)$")


def home():
    return os.path.realpath(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"))


def goals(where="", args=()):
    # The real path: the WAL files sit beside the database, not beside a link to it.
    db = os.path.realpath(os.path.join(home(), "goals_1.sqlite"))
    if not os.path.exists(db):
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(
            "SELECT thread_id, objective, status, tokens_used, time_used_seconds, created_at_ms, updated_at_ms"
            f" FROM thread_goals {where}", args)]
    finally:
        con.close()


def processes():
    """{thread id: pid} for every thread a live Codex process of this user holds open."""
    out = {}
    for p in glob.glob("/proc/[0-9]*"):
        try:
            if open(p + "/comm").read().strip() != "codex":
                continue
            fds = os.listdir(p + "/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                m = HELD.search(os.readlink(f"{p}/fd/{fd}"))
            except OSError:
                continue
            if m:
                out[m.group(1) or m.group(2)] = int(os.path.basename(p))
    return out


def rollout(thread):
    root = os.path.join(home(), "sessions", "*", "*", "*")
    hits = glob.glob(f"{root}/rollout-*-{thread}.jsonl") + glob.glob(f"{root}/rollout-*-{thread}_*.jsonl")
    return max(hits, key=os.path.getmtime, default=None)


def cwd(path):
    """The thread's working directory, from the session_meta record that opens its rollout."""
    with open(path, encoding="utf-8", errors="replace") as f:
        return (json.loads(f.readline()).get("payload") or {}).get("cwd")


def turn(path):
    """The thread's last turn: open or not, and since when."""
    last = None
    with open(path, "rb") as f:
        for line in f:
            if b'"task_started"' in line or b'"task_complete"' in line or b'"turn_aborted"' in line:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                kind = (d.get("payload") or {}).get("type")
                if d.get("type") == "event_msg" and kind in ("task_started", "task_complete", "turn_aborted"):
                    last = {"open": kind == "task_started", "last_event": kind, "since": d.get("timestamp")}
    return last


def environ(pid):
    raw = open(f"/proc/{pid}/environ", "rb").read().decode(errors="replace")
    return dict(kv.split("=", 1) for kv in raw.split("\0") if "=" in kv)


def active(dirs):
    dirs = [os.path.realpath(os.path.expanduser(d)) for d in dirs]
    held = processes()
    for g in goals("WHERE status = 'active'"):
        thread = g["thread_id"]
        path = rollout(thread)
        if thread not in held or not path:
            continue
        at = cwd(path) or ""
        if not any((os.path.realpath(at) + "/").startswith(d.rstrip("/") + "/") for d in dirs):
            continue
        try:
            env = environ(held[thread])
        except OSError:
            continue  # it exited since the scan
        yield {"hook_event_name": "CodexGoal", "session_id": thread, "cwd": at, "transcript_path": path,
               "objective": g["objective"], "tmux": env.get("TMUX", ""), "tmux_pane": env.get("TMUX_PANE", "")}


def main():
    a = sys.argv[1:]
    if a[:1] == ["goals"] and len(a) > 1:
        for row in active(a[1:]):
            print(json.dumps(row, ensure_ascii=False))
    elif a[:1] == ["rollout"] and len(a) == 2:
        path = rollout(a[1])
        if not path:
            sys.exit(f"no rollout for thread {a[1]} under {home()}/sessions")
        print(path)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
