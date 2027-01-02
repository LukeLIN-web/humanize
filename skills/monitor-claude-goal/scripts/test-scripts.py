#!/usr/bin/env python3
"""Tests for transcript-delta.py, pane.py, tick-state.py, codex_thread.py, claude_limit.py and inject.py.

    python3 scripts/test-scripts.py          # exit 0 = all pass

inject.py runs against a mock Claude Code composer (this file with --mock) in a tmux
server on a private socket under a temp dir; no other tmux server is touched.
"""
import concurrent.futures
import datetime
import importlib.util
import json
import os
import select
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import tty

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import claude_limit  # noqa: E402
import pane  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  [{detail}]"), flush=True)
    if not cond:
        FAILS.append(name)


# --------------------------------------------------------------------------- mock TUI
def mock(cfg_path):
    """A stand-in for the bottom of a Claude Code screen, driven by raw keys."""
    cfg = json.load(open(cfg_path))
    log = open(cfg["log"], "a", buffering=1)
    composer = cfg.get("draft", "")
    pasted = ""  # text over 800 characters read at once: the composer shows a placeholder, Enter submits this
    suggestion = cfg.get("suggestion") or None
    popup = cfg.get("popup")          # headsup | rating | stuck | ghost | None
    intercept = popup not in (None, "ghost")  # ghost: a row still drawn that takes no keys
    # Claude Code's popup rows take a digit the way the real TUI does: the digit lands in
    # the composer, and when it is still the composer's only character 0.4 s later the row
    # takes it out and acts on it. Any key in between cancels that. "instant" is the old
    # behaviour (the row swallows the digit at once).
    instant = cfg.get("instant", False)
    take_at = None
    busy = cfg.get("busy", False)
    menu = cfg.get("menu", False)
    typing = cfg.get("human_typing", 0)
    drop = cfg.get("drop_every", 0)
    scroll = ["● working on the task", ""]
    n_typed = 0
    next_human = time.time() + 0.4

    def render():
        w = shutil.get_terminal_size((120, 30)).columns
        out = ["\x1b[2J\x1b[H"] + [l + "\r\n" for l in scroll]
        if popup in ("headsup", "stuck", "ghost"):
            out += ["✦ Heads up · something the agent did not mention\r\n",
                    "  1: Learn more   2: Knew this already   0: Dismiss\r\n"]
        elif popup == "dismissed":
            out += ["✦ Dismissed.   1: That was helpful   2: Not relevant   0: Dismiss\r\n"]
        elif popup == "rating":
            out += ["● How is Claude doing this session? (optional)\r\n",
                    "  1: Bad    2: Fine   3: Good   0: Dismiss\r\n"]
        out.append("\r\n")
        if menu:
            out += ["─" * w + "\r\n", "❯ 1. Go on (Recommended)\r\n", "  2. Stop\r\n", "─" * w + "\r\n",
                    "Enter to select · ↑/↓ to navigate · Esc to cancel\r\n"]
            sys.stdout.write("".join(out))
            sys.stdout.flush()
            return
        out.append("─" * (w - 8) + " mock ─\r\n")
        shown = composer or suggestion or ("Press up to edit queued messages" if cfg.get("queued") else "")
        body, width = [], w - 4
        while len(shown) > width:
            body.append(shown[:width])
            shown = shown[width:]
        body.append(shown)
        out.append("❯ " + body[0] + "\r\n")
        out += ["  " + b + "\r\n" for b in body[1:]]
        out.append("─" * w + "\r\n")
        out.append("  ⏵⏵ bypass permissions on" + (" · esc to interrupt" if busy else "") + "\r\n")
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    tty.setraw(0)
    render()
    buf = b""
    def press(ch):
        nonlocal popup, intercept
        if popup == "headsup" and ch == "0":
            popup = "dismissed"
        elif popup in ("dismissed", "rating") and ch == "0":
            popup, intercept = None, False

    while True:
        r, _, _ = select.select([0], [], [], 0.05)
        if take_at and time.time() >= take_at:
            take_at = None
            log.write("TAKEN " + json.dumps(composer) + "\n")
            press(composer)
            composer = ""
            render()
        if typing and time.time() > next_human:
            composer += "x"
            typing -= 1
            next_human = time.time() + 0.4
            render()
        if not r:
            continue
        while select.select([0], [], [], 0.02)[0]:
            buf += os.read(0, 4096)
        try:
            s = buf.decode()
        except UnicodeDecodeError:
            continue
        buf = b""
        if len(s) > 800 and s.isprintable():
            composer, pasted = composer + cfg.get("stray", "") + "[Pasted text #1]", s
            render()
            continue
        for ch in s:
            log.write("KEY " + json.dumps(ch) + "\n")
            if menu:
                continue
            take_at = None
            if intercept and instant and ch.isdigit():
                press(ch)
                continue
            if popup == "ghost" and not ch.isdigit():
                popup = None  # the stale row goes at the next redraw
            if ch in ("\x7f", "\x08"):
                composer = composer[:-1]
                if not composer and cfg.get("suggestion_returns", True) is False:
                    suggestion = None
            elif ch == "\r":
                if cfg.get("enter_ignored"):
                    continue
                if composer:
                    log.write("SUBMIT " + json.dumps(composer.replace("[Pasted text #1]", pasted)) + "\n")
                    scroll.append("❯ " + composer)
                    composer, suggestion, busy = "", None, True
                elif suggestion:
                    log.write("SUBMIT-SUGGESTION " + json.dumps(suggestion) + "\n")
            elif ch == "\x1b":
                continue
            elif ch.isprintable():
                n_typed += 1
                if drop and n_typed % drop == 0:
                    continue
                composer += ch
                if intercept and ch.isdigit() and composer == ch:
                    take_at = time.time() + 0.4
        render()


# --------------------------------------------------------------------------- helpers
def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(HERE, name + ".py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_transcript_delta(tmp):
    t = os.path.join(tmp, "s.jsonl")
    recs = [
        {"type": "user", "timestamp": "2026-01-01T00:00:01Z", "message": {"content": "<command-name>/goal</command-name>\n<command-args>finish the table</command-args>"}},
        {"type": "user", "timestamp": "2026-01-01T00:00:02Z", "isMeta": True, "message": {"content": "<system-reminder>x</system-reminder>"}},
        {"type": "assistant", "timestamp": "2026-01-01T00:00:03Z", "message": {"content": [
            {"type": "thinking", "thinking": "hidden"},
            {"type": "text", "text": "Starting the run."},
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "python3 run.py --all\necho done", "description": "launch"}}]}},
        {"type": "user", "timestamp": "2026-01-01T00:00:04Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "Exit code 1\nTraceback: boom"}]}},
        {"type": "queue-operation", "operation": "enqueue", "timestamp": "2026-01-01T00:00:05Z", "content": "also check the logs"},
        {"type": "queue-operation", "operation": "enqueue", "timestamp": "2026-01-01T00:00:05Z", "content": "<task-notification>x</task-notification>"},
        {"type": "user", "timestamp": "2026-01-01T00:00:06Z", "origin": {"kind": "human"}, "message": {"content": "also check the logs"}},
        {"type": "user", "timestamp": "2026-01-01T00:00:07Z", "message": {"content": "<task-notification>\n<summary>Monitor event: job ended</summary>\n</task-notification>"}},
        {"type": "attachment", "timestamp": "2026-01-01T00:00:08Z", "attachment": {"type": "goal_status", "met": False, "condition": "finish the table"}},
        {"type": "system", "subtype": "informational", "timestamp": "2026-01-01T00:00:09Z", "content": "API unavailable, retrying"},
    ]
    with open(t, "w") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")
        f.write('{"type": "assistant", "partial')  # still being written
    full = os.path.getsize(t)
    complete = full - len('{"type": "assistant", "partial')
    run = lambda *a: subprocess.run([sys.executable, os.path.join(HERE, "transcript-delta.py"), t, *a],
                                    capture_output=True, text=True)
    out = run().stdout
    tags = [l.split()[2] for l in out.splitlines() if l[:2].isdigit()]
    check("delta: tags in order", tags == ["COMMAND", "SAY", "TOOL", "ERROR", "QUEUED", "HUMAN", "NOTE", "GOAL", "SYS"], tags)
    check("delta: /goal with its condition", "COMMAND /goal finish the table" in out, out)
    check("delta: tool shows first line and description", "TOOL Bash python3 run.py --all # launch" in out, out)
    check("delta: meta turns and thinking hidden", "system-reminder" not in out and "hidden" not in out, out)
    check("delta: END stops before the partial line", f"END offset={complete} size={full}" in out, out.splitlines()[-1])
    off = int(next(l for l in out.splitlines() if " QUEUED " in l).split("@")[1].split()[0])
    later = run(str(off)).stdout
    check("delta: from a record offset", [l.split()[2] for l in later.splitlines() if l[:2].isdigit()][0] == "QUEUED", later)
    mid = run(str(off + 3)).stdout
    check("delta: mid-line offset warns and skips to the next line", mid.startswith("WARN offset") and " QUEUED " not in mid.splitlines()[1], mid)
    check("delta: offset past the end fails", run(str(full + 10)).returncode != 0)
    at = lambda tag: next(l for l in out.splitlines() if f" {tag} " in l).split("@")[1].split()[0]
    full_rec = run("--raw", at("TOOL"), at("ERROR")).stdout
    check("delta --raw: whole tool input", "command: python3 run.py --all\n      echo done" in full_rec and "description: launch" in full_rec, full_rec)
    check("delta --raw: the result that follows a tool call", "RESULT of Bash @" + at("ERROR") + " (error)\n    Exit code 1" in full_rec, full_rec)
    check("delta --raw: a result record in full", "RESULT (error)\n    Exit code 1\n    Traceback: boom" in full_rec, full_rec)
    check("delta --raw: mid-record offset says so", "not the start of a complete record" in run("--raw", str(off + 3)).stdout)
    check("delta: no MORE when the delta fits a page", "MORE offset=" not in out, out)

    only = run("--kinds", "say,error").stdout
    check("delta --kinds: prints only these, and counts the others",
          {l.split()[2] for l in only.splitlines() if l[:2].isdigit()} == {"SAY", "ERROR"} and "TOOL" in only.splitlines()[-1], only)

    hits = run("--grep", "echo done|boom|logs")
    got = [line.split(" ", 3)[2:] for line in hits.stdout.splitlines() if " @" in line]
    check("delta --grep: whole inputs, results and turns are searched", got == [
        ["TOOL", "python3 run.py --all echo done"], ["RESULT", "Exit code 1 Traceback: boom"],
        ["USER", "also check the logs"]], hits.stdout + hits.stderr)
    only = run("--grep", "echo done|boom", "--kinds", "TOOL").stdout
    check("delta --grep: --kinds TOOL is what was run", " TOOL " in only and " RESULT " not in only, only)
    check("delta --grep: from an offset", " TOOL " not in run(at("ERROR"), "--grep", "echo done").stdout)

    wide = os.path.join(tmp, "wide.jsonl")
    with open(wide, "w") as f:
        f.write(json.dumps({"type": "assistant", "timestamp": "2026-01-01T00:00:00Z", "message": {"content": [
            {"type": "tool_use", "id": "t", "name": "Bash", "input": {
                "command": "x" * 500 + " FIND " + "y" * 500 + (" FIND " + "z" * 500) * 6}}]}}) + "\n")
    out = subprocess.run([sys.executable, os.path.join(HERE, "transcript-delta.py"), wide, "--grep", "FIND"],
                         capture_output=True, text=True).stdout.splitlines()
    check("delta --grep: the text around a place, five places of one text, and how many more",
          len(out) == 7 and "… " + "x" * 199 + " FIND " + "y" * 199 + " …" in out[0]
          and out[5].endswith("TOOL [+2 more places in this text]"), out)

    summary = lambda command: load("transcript-delta").tool_summary("Bash", {"command": command}, 300)
    check("delta: a TOOL line starts after the assignments a command opens with",
          [summary(c) for c in ("S=~/x; P='a b;c'; W=\"$S/y\";\ngit push", "A=1 && make", "A=1 make", "A=$(git push); echo", "A=1")]
          == ["git push", "make", "A=1 make", "A=$(git push); echo", "A=1"])

    # paging: a delta longer than --max-bytes stops at a record boundary, and END points where MORE does
    long = os.path.join(tmp, "long.jsonl")
    with open(long, "w") as f:
        for i in range(30):
            f.write(json.dumps({"type": "assistant", "timestamp": "2026-01-01T00:00:%02dZ" % i,
                                "message": {"content": [{"type": "text", "text": f"step {i} " + "字" * 27}]}}, ensure_ascii=False) + "\n")
    run_long = lambda *a: subprocess.run([sys.executable, os.path.join(HERE, "transcript-delta.py"), long, *a],
                                         capture_output=True, text=True).stdout
    page = lambda off: run_long(str(off), "--max-bytes", "500")
    seen, off, pages, end_is_more, under_cap = [], 0, 0, True, True
    while pages < 20:
        text = page(off)
        pages += 1
        seen += [l.split(" SAY step ")[1].split()[0] for l in text.splitlines() if " SAY step " in l]
        under_cap &= sum(len(l.encode()) + 1 for l in text.splitlines() if " SAY " in l) <= 500
        more = [l for l in text.splitlines() if l.startswith("MORE offset=")]
        end = int(text.splitlines()[-1].split("END offset=")[1].split()[0])
        if not more:
            break
        off = int(more[0].split("=")[1].split(":")[0])
        end_is_more &= end == off
    check("delta paging: END offset is the MORE offset on every full page", end_is_more)
    check("delta paging: each page stays under --max-bytes", under_cap)
    check("delta paging: every record exactly once, in order", seen == [str(i) for i in range(30)], seen)
    offsets = [line.split("@")[1].split()[0] for line in run_long().splitlines() if " @" in line]
    left, shown, pages = offsets, [], 0
    while left and pages < 20:
        text = run_long("--raw", *left, "--max-bytes", "500")
        pages += 1
        shown += [line[1:].split()[0] for line in text.splitlines() if line.startswith("@")]
        last = text.splitlines()[-1]
        left = last.split(":")[0].split()[2:] if last.startswith("MORE raw ") else []
    check("delta --raw paging: every record exactly once, in order", shown == offsets and 1 < pages < 20, (pages, shown))
    check("delta paging: last page ends at the file end", end == os.path.getsize(long) and pages > 1, (end, pages))


def test_pane():
    rule = "─" * 60
    shot = lambda *rows: "\n".join(["● text", ""] + list(rows)) + "\n\n"
    st = pane.parse(shot("✦ Heads up · a note", "  1: Learn more   0: Dismiss", "", rule + " title ─", "❯ ", rule, "  ⏵⏵ on · esc to interrupt"))
    check("pane: empty composer, two-row popup, busy", st["composer"] == "" and st["popup"] == "✦ Heads up · a note / 1: Learn more   0: Dismiss" and st["busy"] and st["tui"], st)
    st = pane.parse(shot("✦ Dismissed.   1: Helpful   0: Dismiss", rule, "❯ go on", rule, "  ⏵⏵ on"))
    check("pane: one-row Dismissed popup, idle", st["popup"] == "✦ Dismissed.   1: Helpful   0: Dismiss" and st["composer"] == "go on" and not st["busy"], st)
    st = pane.parse(shot(rule, "❯ first part of a long", "  steer that wraps", rule, "  ⏵⏵ on"))
    check("pane: wrapped composer", pane.squash(st["composer"]) == "firstpartofalongsteerthatwraps", st)
    st = pane.parse(shot(rule, "❯ 1. Go (Recommended)", "  2. Stop", rule, "Enter to select · ↑/↓ to navigate"))
    check("pane: decision menu has no composer", st["composer"] is None and st["menu"] and st["tui"], st)
    st = pane.parse(shot("You've hit your session limit · resets 3pm (UTC)", "", rule, "❯ ", rule, "  ⏵⏵ on"))
    check("pane: usage limit reset time", st["usage_limit"] == "3pm (UTC)", st)
    st = pane.parse(shot("  ⎿  You've hit your 5-hour limit · resets 2:20pm (UTC)", "", "∷ Goal paused · usage limit reached", rule, "❯ ", rule, "  ⏵⏵ on"))
    check("pane: 5-hour limit reset time", st["usage_limit"] == "2:20pm (UTC)", st)
    st = pane.parse(shot("∷ Goal paused · usage limit reached · continues automatically when it resets", rule, "❯ ", rule, "  ⚠ Usage limit reached · limit resets 9:20pm"))
    check("pane: reset time from the status line alone", st["usage_limit"] == "9:20pm", st)
    st = pane.parse(shot("❯ 1. Go (Recommended)", "  2. Stop", "↑/↓ to navigate · enter to select · esc to cancel", rule))
    check("pane: decision menu with the footer in lower case", st["composer"] is None and st["menu"] and st["tui"], st)
    st = pane.parse(shot("Ask  Scope ✔   Cap   Submit", "❯ 1. Go (Recommended)", "  2. Stop", "↑/↓ to navigate · ←/→ to switch · enter to select · esc to cancel", rule))
    check("pane: a form with several question tabs", st["composer"] is None and st["menu"] and st["tui"], st)
    st = pane.parse(shot(rule, "❯ Press up to edit queued messages", rule, "  ⏵⏵ on · esc to interrupt"))
    check("pane: the queued-messages placeholder is an empty composer", st["composer"] == "" and st["busy"], st)
    st = pane.parse("$ ls\nfile\n")
    check("pane: a shell is not a TUI", not st["tui"] and st["composer"] is None, st)


def test_claude_limit(tmp):
    """Which last turn is a session's own usage limit, and when that resets."""
    utc = lambda *a: int(datetime.datetime(*a, tzinfo=datetime.timezone.utc).timestamp())
    said = datetime.datetime(2026, 12, 30, 5, 35, tzinfo=datetime.timezone.utc)  # 21:35 on the 29th in Los Angeles
    got = [claude_limit.resets(text, said) for text in (
        "9pm (America/Los_Angeles)", "2:20pm (UTC)", "12am (UTC)", "Dec 30, 9:30pm (America/Los_Angeles)", "Jan 2, 9am (UTC)",
        "Jan 2", "soon", "9pm (Nowhere/Town)", "Feb 31, 9am (UTC)")]
    check("claude_limit: the reset after the error", got == [
        utc(2026, 12, 31, 5), utc(2026, 12, 30, 14, 20), utc(2026, 12, 31), utc(2026, 12, 31, 5, 30), utc(2027, 1, 2, 9),
        int(datetime.datetime(2027, 1, 2).astimezone().timestamp()), 0, 0, 0], got)

    line = "You've hit your weekly limit · resets 9pm (America/Los_Angeles)"
    error = {"type": "assistant", "timestamp": "2026-12-30T05:35:02.952Z", "isApiErrorMessage": True, "error": "rate_limit",
             "message": {"content": [{"type": "text", "text": line}]}}
    note = {"type": "system", "subtype": "informational", "content": "Usage limit reached · set to continue automatically at 9pm"}
    quote = {"type": "assistant", "timestamp": "2026-12-30T05:36:00Z", "message": {"content": [{"type": "text", "text": "The target says: " + line}]}}
    busy = {**error, "message": {"content": [{"type": "text", "text": "API Error: Server is temporarily limiting requests"}]}}
    path = os.path.join(tmp, "limit.jsonl")

    def read(*records):
        with open(path, "w") as f:
            f.writelines(json.dumps(r) + "\n" for r in records)
            f.write('{"type": "assist')  # still being written
        return claude_limit.limit(claude_limit.last_turn(path))
    check("claude_limit: the CLI's own error, notes after it or not", read(error, note) == utc(2026, 12, 31, 5))
    check("claude_limit: a session that went on, quotes the line or is throttled is not stopped",
          [read(error, quote), read(quote), read(busy), read()] == [None] * 4)

    home, sid = os.path.join(tmp, "claude-home"), "7e57feed-0000-4000-8000-000000000002"
    os.makedirs(os.path.join(home, "sessions"))
    os.makedirs(os.path.join(home, "projects", "-repo"))
    read(error, note)
    shutil.copy(path, os.path.join(home, "projects", "-repo", sid + ".jsonl"))
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True,
                             env={**os.environ, "CLAUDE_CONFIG_DIR": home})
    try:
        time.sleep(0.3)
        ask = lambda: subprocess.run([sys.executable, os.path.join(HERE, "claude_limit.py"), str(child.pid)], capture_output=True, text=True)
        check("claude_limit: a process with no session: exit 1", (ask().returncode, ask().stdout) == (1, ""))
        with open(os.path.join(home, "sessions", f"{child.pid}.json"), "w") as f:
            json.dump({"pid": child.pid, "sessionId": sid}, f)
        check("claude_limit: the session of a process group", ask().stdout == f"{utc(2026, 12, 31, 5)}\n", ask())
    finally:
        child.kill()
        child.wait()


def test_checkpoint(tmp):
    ts = load("tick-state")
    ts.LOG_DIR = tmp
    with open(os.path.join(tmp, "abc.findings.log"), "w") as f:
        f.write("[t1] tick\nCHECKPOINT offset=10 mtime_ns=5 head=aa skill=s1\n[t2] tick\nnote about the checkpoint\n"
                "CHECKPOINT offset=20 mtime_ns=6 head=bb skill=s2\n[t3] clean\n")
    cp = ts.last_checkpoint("abc")
    check("tick-state: last CHECKPOINT line wins", cp["fields"] == {"offset": "20", "mtime_ns": "6", "head": "bb", "skill": "s2"}, cp)
    with open(os.path.join(tmp, "stamped.findings.log"), "w") as f:
        f.write("CHECKPOINT offset=10 mtime_ns=5 head=aa skill=s1\n"
                "[2026-01-02T03:04:05Z] CHECKPOINT offset=30 mtime_ns=7 head=cc skill=s3\n2026-01-02T03:04:06Z clean\n")
    cp = ts.last_checkpoint("stamped")
    check("tick-state: a CHECKPOINT line behind a timestamp is found", cp["fields"] == {"offset": "30", "mtime_ns": "7", "head": "cc", "skill": "s3"}, cp)
    # What a fresh overseer session starts from: the log the sessions before it wrote.
    with open(os.path.join(tmp, "fresh.findings.log"), "w") as f:
        f.write("2026-01-02T03:00:00Z VERDICT clean\nCHECKPOINT offset=10 mtime_ns=5 head=aa skill=s1 time=2026-01-02T03:00:00Z\n"
                "[2026-01-02T04:00:00Z] FINDING drift\n  injected: stop and rerun\n"
                "CHECKPOINT offset=40 mtime_ns=8 head=dd skill=s1 time=2026-01-02T04:00:00Z\n2026-01-02T04:00:00Z VERDICT steered\n")
    cp = ts.last_checkpoint("fresh")
    check("tick-state: a new session gets the last tick's checkpoint, whatever was logged around it",
          cp["fields"] == {"offset": "40", "mtime_ns": "8", "head": "dd", "skill": "s1", "time": "2026-01-02T04:00:00Z"}, cp)
    with open(os.path.join(tmp, "old.findings.log"), "w") as f:
        f.write("Checkpoint: audited_byte_offset=3759902; git_HEAD=3a3c; skill_sha256=f8d3.\n")
    cp = ts.last_checkpoint("old")
    check("tick-state: free-form checkpoint line still parsed", cp["fields"].get("audited_byte_offset") == "3759902" and cp["fields"].get("skill_sha256", "").startswith("f8d3"), cp)


def test_inject(tmp):
    """The cases wait on a drawn screen far more than they compute, so they run side by side, each in its own tmux server."""
    env = dict(os.environ)
    env.pop("TMUX", None)
    steer_cjk = "巡检：生成已经跑完，按计划接着做渲染和判分，" * 6
    cases = [
        # name, mock config, text, expected rc, expected submit, extra check
        ("empty composer", {}, "check the eval log before the next launch", 0, "check the eval log before the next launch", None),
        ("suggestion replaced", {"suggestion": "continue the run"}, "rerun the failed shard", 0, "rerun the failed shard", "replacing"),
        ("suggestion that does not come back", {"suggestion": "continue", "suggestion_returns": False}, "rerun shard 3", 0, "rerun shard 3", "replacing"),
        ("human draft blocks", {"draft": "half a sentence from the human"}, "steer", 3, None, "draft"),
        ("human typing blocks", {"human_typing": 12}, "steer", 3, None, "typing"),
        ("two-row Heads up then Dismissed row", {"popup": "headsup"}, "look at the shard log", 0, "look at the shard log", None),
        ("Heads up over a prompt suggestion", {"popup": "headsup", "suggestion": "how long will training take"}, "check the token parity", 0, "check the token parity", "replacing"),
        ("Heads up over a suggestion that does not come back", {"popup": "headsup", "suggestion": "go on", "suggestion_returns": False}, "check the token parity", 0, "check the token parity", None),
        ("rating popup", {"popup": "rating", "suggestion": "go on"}, "verify the counts", 0, "verify the counts", None),
        ("popup that swallows the digit at once", {"popup": "headsup", "instant": True}, "look at the shard log", 0, "look at the shard log", None),
        ("popup that will not close", {"popup": "stuck"}, "steer", 4, None, None),
        ("popup over a human draft", {"popup": "headsup", "draft": "keep me"}, "steer", 4, None, "stayed"),
        ("dismiss key lands after the popup left", {"popup": "ghost", "draft": "keep me"}, "steer", 3, None, "draft"),
        ("dismiss key lands, then the steer goes in", {"popup": "ghost"}, "read the log", 0, "read the log", "stayed"),
        ("Enter ignored", {"enter_ignored": True}, "steer text here", 5, None, "Enter did not submit"),
        ("text does not land", {"drop_every": 5}, "this steer loses characters", 5, None, "erasing"),
        ("decision menu", {"menu": True}, "steer", 2, None, None),
        ("long wrapped CJK steer", {"busy": True}, steer_cjk, 0, steer_cjk, None),
        ("newlines become spaces", {}, "line one\nline two", 0, "line one line two", None),
        ("text the TUI folds into a pasted-text placeholder", {}, "check shard 7 " * 70 + "now", 0, "check shard 7 " * 70 + "now", None),
        ("pasted text beside a character we did not type", {"stray": "x"}, "check shard 7 " * 70 + "now", 5, None, "erasing"),
        ("queued messages, the composer shows their placeholder", {"queued": True, "busy": True}, "read the log", 0, "read the log", None),
    ]

    def one(case):
        name, cfg, text, want_rc, want_submit, note = case
        own = tempfile.mkdtemp(dir=tmp)
        sock = os.path.join(own, "tmux.sock")
        tm = lambda *a: subprocess.run(["tmux", "-S", sock, *a], capture_output=True, text=True, env=env)
        log = os.path.join(own, "mock.log")
        open(log, "w").close()
        cfg = dict(cfg, log=log)
        cfgp = os.path.join(own, "cfg.json")
        with open(cfgp, "w") as f:
            json.dump(cfg, f)
        tm("new-session", "-d", "-s", "t", "-x", "100", "-y", "30",
           f"{sys.executable} {os.path.abspath(__file__)} --mock {cfgp} 2>>{log}.err")
        time.sleep(1.2)  # the mock needs a moment to draw
        r = subprocess.run([sys.executable, os.path.join(HERE, "inject.py"), "-S", sock, "t:0.0"],
                           input=text, capture_output=True, text=True, env=env)
        time.sleep(0.3)
        events = open(log).read().splitlines()
        submits = [json.loads(e.split(" ", 1)[1]) for e in events if e.startswith("SUBMIT ")]
        ok = r.returncode == want_rc and submits == ([want_submit] if want_submit else []) \
            and not any(e.startswith("SUBMIT-SUGGESTION") for e in events) \
            and (note is None or note in r.stdout)
        if name == "popup that will not close":
            ok = ok and sum(e == 'KEY "0"' for e in events) == 2
        if cfg.get("popup") in ("headsup", "rating") and "draft" not in cfg and want_rc == 0:
            # the dismiss digits were left alone until the row took them: no BSpace before the steer
            ok = ok and 'KEY "\\u007f"' not in events[:events.index('KEY "0"') + 2]
            ok = ok and (cfg.get("instant") or sum(e.startswith("TAKEN") for e in events) == (2 if cfg["popup"] == "headsup" else 1))
        if name in ("popup over a human draft",):
            ok = ok and pane.parse(tm("capture-pane", "-p", "-J", "-t", "t:0.0").stdout)["composer"] == cfg["draft"]
        if name == "human typing blocks":
            ok = ok and not events
        if name in ("human draft blocks", "dismiss key lands after the popup left"):
            left = pane.parse(tm("capture-pane", "-p", "-J", "-t", "t:0.0").stdout)["composer"]
            ok = ok and left == cfg["draft"]
        if name == "text does not land":
            ok = ok and pane.parse(tm("capture-pane", "-p", "-J", "-t", "t:0.0").stdout)["composer"] == ""
        tm("kill-server")
        return f"inject: {name} -> rc {want_rc}", ok, f"rc={r.returncode} submits={submits} out={r.stdout.strip()} events={events[:12]}"

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for result in pool.map(one, cases):
            check(*result)


def test_codex(tmp):
    """A Codex thread: its rollout through transcript-delta.py, its goal and turn through tick-state.py."""
    thread, home = "01a2ba9e-ddec-7c92-b7c2-54a24a3fc3f3", os.path.join(tmp, "codex")
    day = os.path.join(home, "sessions", "2026", "12", "27")
    os.makedirs(day)
    path = os.path.join(day, f"rollout-2026-12-27T19-08-23-{thread}.jsonl")

    def ev(**p):
        return {"timestamp": "2026-12-28T03:08:40.000Z", "type": "event_msg", "payload": p}

    def item(**it):
        return ev(type="item_completed", item=it)
    recs = [
        {"timestamp": "", "type": "session_meta", "payload": {"id": thread, "cwd": tmp}},
        ev(type="thread_goal_updated", goal={"status": "active", "objective": "ship it"}),
        ev(type="task_started", turn_attribution={"turn_trigger": "goal"}),
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"text": "twice"}]}},
        item(type="UserMessage", content=[{"type": "text", "text": "only seed 0"}]),
        item(type="AgentMessage", content=[{"type": "Text", "text": "on it"}]),
        item(type="CommandExecution", command=["/bin/bash", "-lc", "make eval\necho"], exit_code=0, aggregated_output="fine",
             parsed_cmd=[{"cmd": "make eval"}]),
        item(type="CommandExecution", command=["/bin/bash", "-lc", "make x"], exit_code=2, aggregated_output="No rule"),
        item(type="FileChange", status="completed", changes={"/a.py": {}, "/b.py": {}}),
        item(type="SubAgentActivity", kind="started", agent_path="/root/train", agent_thread_id="T2"),
    ]
    with open(path, "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in recs)
    run = lambda *a: subprocess.run([sys.executable, os.path.join(HERE, a[0]), *a[1:]], capture_output=True, text=True,
                                    env={**os.environ, "CODEX_HOME": home})
    out = run("transcript-delta.py", path).stdout
    got = [line.split(" ", 2)[2] for line in out.splitlines() if " @" in line]
    check("codex delta: one item per message, command, change and subagent step", got == [
        "GOAL status=active ship it", "SYS turn started by goal", "USER only seed 0", "SAY on it", "TOOL sh make eval",
        "TOOL sh make x", "ERROR exit 2: No rule", "TOOL edit (completed) /a.py /b.py",
        "NOTE subagent /root/train started, thread T2"], out)
    at = next(line for line in out.splitlines() if "make eval" in line).split("@")[1].split()[0]
    raw = run("transcript-delta.py", path, "--raw", at).stdout
    check("codex delta: --raw prints the whole command and its output, once",
          "echo" in raw and "aggregated_output: fine" in raw and "parsed_cmd" not in raw, raw)
    hits = run("transcript-delta.py", path, "--grep", "echo|No rule|twice|a.py").stdout
    check("codex delta: --grep searches commands, outputs and changes, each once",
          [line.split(" ", 3)[2] for line in hits.splitlines() if " @" in line] == ["TOOL", "RESULT", "TOOL"], hits)

    con = sqlite3.connect(os.path.join(home, "goals_1.sqlite"))
    con.execute("CREATE TABLE thread_goals (thread_id, objective, status, tokens_used, time_used_seconds, created_at_ms, updated_at_ms)")
    con.execute("INSERT INTO thread_goals VALUES (?, 'ship it', 'active', 5, 6, 1000, 2000)", (thread,))
    con.commit()
    con.close()
    state = json.loads(run("tick-state.py", thread).stdout)
    s = state["session"]
    check("codex tick-state: goal, open turn, cwd and rollout",
          s["goal"]["status"] == "active" and s["goal"]["objective"] == "ship it" and s["turn"]["open"]
          and s["cwd"] == tmp and state["transcript"]["path"] == path and state["screen"] is None, state)
    goal = {"objective": "o" * 300}
    load("tick-state").shorten(goal)
    check("codex tick-state: a long objective is cut to its head and sha256",
          goal["objective"] == "o" * 120 + "…" and len(goal["objective_sha256"]) == 64, goal)
    check("codex rollout: found by thread id", run("codex_thread.py", "rollout", thread).stdout.strip() == path)


def test_headless(tmp):
    """A `claude --print` session: a live process that names the id, a transcript in an hmz run's directory."""
    sid = "7e57feed-0000-4000-8000-000000000001"
    home = os.path.join(tmp, "headless-home")
    projects = os.path.join(home, ".hmz/epics/-repo/20260101T000000.000Z-abcdef/sessions/claude/projects/-repo")
    os.makedirs(projects)
    path = os.path.join(projects, sid + ".jsonl")
    with open(path, "w") as f:
        f.write(json.dumps({"type": "assistant", "timestamp": "2026-01-01T00:00:00Z", "message": {"content": []}}) + "\n")
    env = {k: v for k, v in os.environ.items() if k not in ("CODEX_HOME", "CLAUDE_CONFIG_DIR")} | {"HOME": home}
    state = lambda: json.loads(subprocess.run([sys.executable, os.path.join(HERE, "tick-state.py"), sid],
                                              capture_output=True, text=True, env=env).stdout)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "--print", "--session-id", sid], cwd=tmp)
    try:
        time.sleep(0.3)
        s = state()
        check("tick-state: a headless session is found by its process and its run's transcript",
              s["session"]["headless"] and s["session"]["pid"] == child.pid and s["transcript"]["path"] == path, s)
    finally:
        child.kill()
        child.wait()
    s = state()
    check("tick-state: once the process is gone the transcript stays, with no pid",
          s["transcript"]["path"] == path and not s["session"].get("pid"), s)


def main():
    if sys.argv[1:2] == ["--mock"]:
        return mock(sys.argv[2])
    tmp = tempfile.mkdtemp(prefix="mcg-test-")
    try:
        test_transcript_delta(tmp)
        test_pane()
        test_claude_limit(tmp)
        test_checkpoint(tmp)
        test_codex(tmp)
        test_headless(tmp)
        if shutil.which("tmux"):
            test_inject(tmp)
        else:
            print("SKIP inject: no tmux")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{'all passed' if not FAILS else str(len(FAILS)) + ' failed: ' + ', '.join(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
