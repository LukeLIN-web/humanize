#!/usr/bin/env python3
"""Count, per failure signature, the sessions whose tool results carry it.

usage: failure-signatures.py [--since YYYY-MM-DD] [--cwd DIR]... [--sig TEXT]... PATH...

PATH is a transcript (.jsonl) or a directory searched recursively for them: Claude Code's
~/.claude/projects (a subagent transcript counts toward its parent session) and Codex's
~/.codex/sessions. Only tool results are searched, so a session that merely quotes a
signature (a skill body, a prompt) is not counted. A signature is a regular expression
matched per line of a tool result; the defaults are anchored to the line the shell or the
harness writes, so a tool result that quotes them (an audit report, a grep of a transcript)
does not count either. --sig replaces the defaults. What a signature's groups capture (the missing
command or module) splits its count. --since (default 7 days ago) skips
transcripts last written before it and hits stamped before it. --cwd keeps the sessions
started under one of the given directories, symlinks resolved on both sides.

Prints the PATHs numbered, then one line per signature, most sessions first. Under it, for each captured
text (up to --top), the sessions, how many came from each PATH (one PATH per host's store makes that a
count per host), the newest transcript and the command that ran into it there.
"""
import argparse
import json
import os
import re
import time
from collections import defaultdict

SIGNATURES = (
    r"command not found: (\S+)$|(?<![^\s:])([^\s:]{1,80}): command not found$",  # zsh, bash
    r"^ModuleNotFoundError: No module named '([^'.]+)",
    r"^(?:<tool_use_error>)?Blocked: sleep",
    r"^Permission for this command was denied by a built-in Claude Code safety check",
)
TOOL_RESULT_LINE = ('"tool_result"', '_call_output"')
TOOL_CALL_LINE = ('"tool_use"', '_call"')


def transcripts(paths, since_ts):
    """(which PATH, transcript) of every transcript written since then."""
    for k, p in enumerate(paths, 1):
        found = [p] if os.path.isfile(p) else (
            os.path.join(d, f) for d, _, fs in os.walk(p) for f in fs if f.endswith(".jsonl"))
        for f in found:
            if os.path.getmtime(f) >= since_ts:
                yield k, f


def flatten(content):
    """The text leaves of a tool result; a JSON string is decoded first (Codex nests shell output in one)."""
    if isinstance(content, str):
        if content[:1] in ("{", "["):
            try:
                return flatten(json.loads(content))
            except ValueError:
                pass
        return content
    if isinstance(content, dict):
        content = list(content.values())
    if isinstance(content, list):
        return "\n".join(flatten(x) for x in content)
    return ""


def tool_results(rec):
    """(the call's id, its result) per tool result in a record."""
    if rec.get("type") == "user":  # Claude Code
        content = (rec.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "tool_result":
                yield block.get("tool_use_id") or "", flatten(block.get("content"))
    elif rec.get("type") == "response_item":  # Codex
        p = rec.get("payload") or {}
        if p.get("type") in ("function_call_output", "custom_tool_call_output"):
            yield p.get("call_id") or "", flatten(p.get("output"))


def command(call_id, call_lines):
    """What the call with this id ran, from the raw lines of the calls so far; "" when it is not among them."""
    for line in reversed(call_lines) if call_id else ():
        if call_id not in line:
            continue
        rec = json.loads(line)
        p = rec.get("payload") or {}
        blocks = (rec.get("message") or {}).get("content") or []
        given = p.get("input") or p.get("arguments") or next(
            (b.get("input") for b in blocks if isinstance(b, dict) and b.get("id") == call_id), "")
        if isinstance(given, dict):
            given = given.get("command") or json.dumps(given, ensure_ascii=False)
        return " ".join(str(given).split())
    return ""


def under(path, dirs):
    path = os.path.realpath(path)
    return any(path == d or path.startswith(d + os.sep) for d in dirs)


def scan(path, sigs, since, cwds):
    """(session id, {(signature, captured text): [hits, command of the last one]}), or None when the
    session's cwd is outside cwds."""
    sid = cwd = None
    hits, call_lines = {}, []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if any(k in line for k in TOOL_CALL_LINE):
                call_lines.append(line)
            if sid and cwd and not any(k in line for k in TOOL_RESULT_LINE):
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("type") == "session_meta":  # Codex
                meta = rec.get("payload") or {}
                sid, cwd = sid or meta.get("id"), cwd or meta.get("cwd")
            sid, cwd = sid or rec.get("sessionId"), cwd or rec.get("cwd")
            if cwds and cwd and not under(cwd, cwds):
                return None
            if str(rec.get("timestamp") or since)[:10] < since:
                continue
            for call_id, text in tool_results(rec):
                for s, rx in sigs.items():
                    for what in {next(filter(None, m.groups()), "") for m in rx.finditer(text)}:
                        seen = hits.setdefault((s, what), [0, ""])
                        seen[0] += 1
                        seen[1] = command(call_id, call_lines) or seen[1]
    if cwds and not cwd:
        return None
    return sid or os.path.splitext(os.path.basename(path))[0], hits


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", metavar="PATH")
    ap.add_argument("--since", default=time.strftime("%Y-%m-%d", time.localtime(time.time() - 7 * 86400)))
    ap.add_argument("--cwd", action="append", default=[])
    ap.add_argument("--sig", action="append")
    ap.add_argument("--top", type=int, default=8, help="captured texts listed per signature")
    args = ap.parse_args()
    sigs = {s: re.compile(s, re.MULTILINE) for s in args.sig or SIGNATURES}
    cwds = [os.path.realpath(d) for d in args.cwd]
    since_ts = time.mktime(time.strptime(args.since, "%Y-%m-%d"))

    sessions, nfiles = set(), 0
    found = defaultdict(list)  # (signature, captured text) -> (mtime, PATH number, session, transcript, hits, command)
    for k, f in transcripts(args.paths, since_ts):
        got = scan(f, sigs, args.since, cwds)
        if got is None:
            continue
        sid, hits = got
        nfiles += 1
        sessions.add(sid)
        for key, (n, ran) in hits.items():
            found[key].append((os.path.getmtime(f), k, sid, f, n, ran))

    for k, p in enumerate(args.paths, 1):
        print(f"[{k}] {p}")
    print(f"since {args.since}: {nfiles} transcripts, {len(sessions)} sessions")

    def count(rows):
        return len({r[2] for r in rows})

    whole = {s: [r for (sig, _), rows in found.items() if sig == s for r in rows] for s in sigs}
    for s in sorted(sigs, key=lambda s: -count(whole[s])):
        print(f"\n{count(whole[s]):5d} sessions {sum(r[4] for r in whole[s]):5d} hits  {s}")
        split = sorted(((what, rows) for (sig, what), rows in found.items() if sig == s), key=lambda x: -count(x[1]))
        for what, rows in split[:args.top]:
            per_path = " ".join(f"[{k}]{count([r for r in rows if r[1] == k])}" for k in sorted({r[1] for r in rows}))
            last = max(rows)
            start = max(0, last[5].find(what) - 80)  # a long command is shown around the missing name
            print(f"      {count(rows):5d}  {what or '(all)'}  {per_path}\n             {last[3]}\n             ran: {last[5][start:start + 200]}")
        if len(split) > args.top:
            print(f"             and {len(split) - args.top} more (--top)")


if __name__ == "__main__":
    main()
