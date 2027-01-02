#!/usr/bin/env python3
"""Print what a Claude Code transcript or a Codex rollout gained after a byte offset, one item per record.

usage: transcript-delta.py <transcript.jsonl> [<byte-offset>] [--width N] [--max-bytes N] [--kinds SAY,USER]
       transcript-delta.py <transcript.jsonl> [<byte-offset>] --grep REGEX [--kinds TOOL,RESULT]
       transcript-delta.py <transcript.jsonl> --raw <offset> [<offset> ...] [--cap N] [--max-bytes N]

--raw prints the records at those offsets in full: assistant text, each tool call's whole
input, and the tool result that follows it (or, for a tool-result record, that result),
each capped at --cap characters. When --max-bytes is reached, a MORE raw line lists the
offsets that are left.

--grep searches the whole text of every record from the offset on, not the heads the items
below show, and prints each place it matches with 200 characters on either side, under the
same @<offset>: TOOL a call's input, RESULT its output, SAY, USER. --kinds TOOL searches
only what was run. Meta turns (injected reminders, a loaded skill) and thinking are left out.

Items (each prefixed with the record time and @<byte offset of the record>, the number
--raw takes):
  HUMAN    a turn the human typed (origin.kind == "human")
  QUEUED   a prompt typed while the agent was busy (queue enqueue / queued_command)
  USER     any other non-meta string turn (no origin recorded)
  COMMAND  a slash command and its arguments (/goal <condition>, ...)
  SAY      assistant text
  TOOL     assistant tool call: name and the first line of what it runs or touches, after any
           NAME=value; a command opens with
  ERROR    a tool result flagged is_error, first lines
  NOTE     a task notification (background job or Monitor event), its summary
  GOAL     a goal_status record: met and the condition's head
  SYS      a system notice (API retry, compaction, ...)
In a Codex rollout: USER is any prompt (Codex does not record who typed it), TOOL a finished
command, file change or search (one that is still running is not there yet), ERROR a command
that exited non-zero with the end of its output, NOTE what a subagent did, GOAL the goal's
status, SYS a turn's start and end, a compaction or an error.
The last line is END with the offset to pass next tick, the file size and mtime.
A trailing line still being written is left for the next tick.
--kinds prints only these items and counts the others in END's not_shown.
Output stops at a record boundary once --max-bytes is reached (a page fits one tool
output): a MORE offset=<N> line then comes before END, END's offset is <N>, and running
again from <N> prints the next page.
"""
import argparse
import collections
import datetime
import json
import os
import re
import sys

TEXT_CAP = 4000  # human words and assistant text


def one_line(s, width):
    s = " ".join(str(s).split())
    return s if len(s) <= width else s[:width] + f" …[+{len(s) - width}]"


def block(s, cap):
    s = str(s).rstrip()
    if len(s) > cap:
        s = s[:cap] + f" …[+{len(s) - cap} chars]"
    return s.replace("\n", "\n    ")


def tag_between(s, tag):
    m = re.search(rf"<{tag}>(.*?)</{tag}>", s, re.S)
    return m.group(1).strip() if m else ""


# The assignments a command opens with (NAME=value; one after another): a session can put the same long row of
# them before every command. One whose value runs something, $(...) or `...`, stays.
ASSIGNED = re.compile(r"""(?:[A-Za-z_]\w*=(?:"(?:[^"\\$`]|\\.|\$(?!\())*"|'[^']*'|\$(?!\()|[^\s;"'$`])*[ \t]*(?:;|&&|\n)\s*)+""")


def tool_summary(name, inp, width):
    if not isinstance(inp, dict):
        return one_line(inp, width)
    for key in ("command", "file_path", "path", "pattern", "skill", "url", "query", "prompt"):
        if inp.get(key):
            text = str(inp[key]).strip()
            if key == "command":
                text = ASSIGNED.sub("", text, count=1) or text
            head = text.splitlines()[0] if text else ""
            desc = inp.get("description")
            return one_line(f"{head}" + (f"  # {desc}" if desc else ""), width)
    return one_line(json.dumps(inp, ensure_ascii=False), width)


def result_text(content):
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return str(content or "")


def items(d, width):
    """Yield (tag, text) for one transcript record."""
    t = d.get("type")
    if t == "event_msg":
        yield from codex_items(d.get("payload") or {}, width)
        return
    if t == "user":
        c = (d.get("message") or {}).get("content")
        if isinstance(c, str):
            if d.get("isMeta"):
                return
            if c.startswith("<command-name>"):
                yield "COMMAND", block(f"{tag_between(c, 'command-name')} {tag_between(c, 'command-args')}", TEXT_CAP)
            elif c.startswith("<task-notification>"):
                yield "NOTE", one_line(tag_between(c, "summary") or tag_between(c, "event") or c, width)
            elif c.startswith("<local-command"):
                return
            else:
                origin = d.get("origin") if isinstance(d.get("origin"), dict) else {}
                yield ("HUMAN" if origin.get("kind") == "human" else "USER"), block(c, TEXT_CAP)
        elif isinstance(c, list):
            for b in c:
                if b.get("type") == "tool_result" and b.get("is_error"):
                    yield "ERROR", block(result_text(b.get("content"))[:width * 3], width * 3)
    elif t == "assistant":
        for b in (d.get("message") or {}).get("content") or []:
            if b.get("type") == "text" and b.get("text", "").strip():
                yield "SAY", block(b["text"], TEXT_CAP)
            elif b.get("type") == "tool_use":
                yield "TOOL", f"{b.get('name')} {tool_summary(b.get('name'), b.get('input'), width)}"
    elif t == "queue-operation":
        c = d.get("content") or ""
        if d.get("operation") == "enqueue" and c and not c.startswith("<task-notification>"):
            yield "QUEUED", block(c, TEXT_CAP)
    elif t == "attachment":
        a = d.get("attachment") or {}
        if a.get("type") == "queued_command" and (a.get("origin") or {}).get("kind") == "human":
            yield "QUEUED", block(a.get("prompt", ""), TEXT_CAP)
        elif a.get("type") == "goal_status":
            yield "GOAL", f"met={a.get('met')} " + one_line(a.get("condition", ""), width)
    elif t == "system":
        sub = d.get("subtype")
        if sub == "local_command":
            c = d.get("content") or ""
            if tag_between(c, "command-name"):
                yield "COMMAND", block(f"{tag_between(c, 'command-name')} {tag_between(c, 'command-args')}", TEXT_CAP)
        elif sub not in ("turn_duration", "stop_hook_summary"):
            yield "SYS", f"{sub}: " + one_line(d.get("content") or "", width)


def codex_text(content):
    return "\n".join(c.get("text") or "" for c in content or [] if isinstance(c, dict))


def codex_items(p, width):
    """Yield (tag, text) for one event_msg payload of a Codex rollout. The response_item
    records repeat the same messages and calls in the model's own format."""
    t = p.get("type")
    if t == "thread_goal_updated":
        g = p.get("goal") or {}
        yield "GOAL", f"status={g.get('status')} " + one_line(g.get("objective", ""), width)
    elif t == "task_started":
        yield "SYS", f"turn started by {(p.get('turn_attribution') or {}).get('turn_trigger')}"
    elif t == "task_complete":
        yield "SYS", "turn complete"
    elif t in ("turn_aborted", "error", "stream_error", "warning"):
        yield "SYS", f"{t}: " + one_line(p.get("message") or p.get("reason") or "", width)
    if t != "item_completed":
        return
    it = p.get("item") or {}
    kind = it.get("type")
    if kind == "UserMessage":
        yield "USER", block(codex_text(it.get("content")), TEXT_CAP)
    elif kind == "AgentMessage":
        yield "SAY", block(codex_text(it.get("content")), TEXT_CAP)
    elif kind == "CommandExecution":
        cmd = it.get("command") or [""]
        yield "TOOL", "sh " + tool_summary("sh", {"command": cmd[-1] if isinstance(cmd, list) else cmd}, width)
        if it.get("exit_code"):
            tail = str(it.get("aggregated_output") or "").rstrip()[-width * 3:]
            yield "ERROR", block(f"exit {it['exit_code']}: {tail}", width * 4)
    elif kind == "FileChange":
        yield "TOOL", f"edit ({it.get('status')}) " + one_line(" ".join(it.get("changes") or {}), width)
    elif kind == "Extension":
        yield "TOOL", f"{it.get('kind')} " + one_line(it.get("query") or "", width)
    elif kind == "SubAgentActivity":
        yield "NOTE", f"subagent {it.get('agent_path')} {it.get('kind')}, thread {it.get('agent_thread_id')}"
    elif kind == "ContextCompaction":
        yield "SYS", "compaction"


def whole(d):
    """Yield (tag, text) for what one record says, runs or returns, uncut: what --grep searches."""
    p = d.get("payload")
    if isinstance(p, dict):
        it = p.get("item") or {}
        if d.get("type") != "event_msg" or not it:
            return  # the response_item records repeat the items
        kind, cmd = it.get("type"), it.get("command")
        if kind in ("AgentMessage", "UserMessage"):
            yield "SAY" if kind == "AgentMessage" else "USER", codex_text(it.get("content"))
        elif kind == "CommandExecution":
            yield "TOOL", str(cmd[-1] if isinstance(cmd, list) and cmd else cmd or "")
            yield "RESULT", str(it.get("aggregated_output") or "")
        elif kind != "Reasoning":
            yield "TOOL", json.dumps(it, ensure_ascii=False)
        return
    if d.get("isMeta") or d.get("type") not in ("user", "assistant"):
        return
    c = (d.get("message") or {}).get("content")
    if isinstance(c, str):
        yield "USER", c
    for b in c if isinstance(c, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text":
            yield "SAY" if d.get("type") == "assistant" else "USER", b.get("text") or ""
        elif b.get("type") == "tool_use":
            inp = b.get("input")
            for v in inp.values() if isinstance(inp, dict) else [inp]:
                yield "TOOL", v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        elif b.get("type") == "tool_result":
            yield "RESULT", result_text(b.get("content"))


AROUND = 200  # characters --grep prints on either side of a match
HITS = 5  # places it prints of one text


def matches(d, regex):
    """Yield (tag, text) for each place `regex` matches in one record."""
    for tag, text in whole(d):
        places, upto = [], -1
        for m in regex.finditer(text):
            if m.start() >= upto:  # else it stands in the piece before
                upto = min(m.end(), m.start() + AROUND) + AROUND
                places.append((max(0, m.start() - AROUND), upto))
        for a, b in places[:HITS]:
            yield tag, ("… " if a else "") + " ".join(text[a:b].split()) + (" …" if b < len(text) else "")
        if len(places) > HITS:
            yield tag, f"[+{len(places) - HITS} more places in this text]"


RESULT_SCAN = 2000  # records read past a tool call when looking for its result


def show_raw(path, offsets, cap, max_bytes):
    """Print the records at `offsets` in full, with the results of their tool calls, up to one page."""
    printed = 0
    for n, off in enumerate(offsets):
        text = record_in_full(path, off, cap)
        printed += len(text.encode()) + 1
        if n and printed > max_bytes:
            print(f"MORE raw {' '.join(map(str, offsets[n:]))}: the page is full; run --raw again with these offsets")
            return
        print(text)


def record_in_full(path, off, cap):
    lines = []
    out = lines.append
    with open(path, "rb") as f:
        f.seek(off)
        try:
            d = json.loads(f.readline())
        except ValueError:
            return f"@{off} not the start of a complete record; take offsets from the delta's @ column"
        c = (d.get("message") or {}).get("content")
        out(f"@{off} {d.get('type')} {d.get('timestamp') or ''}")
        if isinstance(d.get("payload"), dict):  # Codex: one record holds the call and its result
            for k, v in (d["payload"].get("item") or d["payload"]).items():
                if k == "parsed_cmd":
                    continue  # the command once more
                v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                out(f"  {k}: " + block(v, cap))
            return "\n".join(lines)
        waiting = {}
        if isinstance(c, str):
            out("    " + block(c, cap))
        for b in c if isinstance(c, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text":
                out("  SAY\n    " + block(b.get("text", ""), cap))
            elif b.get("type") == "tool_use":
                waiting[b.get("id")] = b.get("name")
                out(f"  TOOL {b.get('name')}")
                inp = b.get("input")
                for k, v in (inp.items() if isinstance(inp, dict) else [("input", inp)]):
                    v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                    out(f"    {k}: " + block(v, cap).replace("\n    ", "\n      "))
            elif b.get("type") == "tool_result":
                out(f"  RESULT{' (error)' if b.get('is_error') else ''}\n    " + block(result_text(b.get("content")), cap))
        pos = f.tell()
        for _ in range(RESULT_SCAN if waiting else 0):
            line = f.readline()
            if not line.endswith(b"\n") or not waiting:
                break
            start, pos = pos, pos + len(line)
            if b'"tool_result"' not in line:
                continue
            try:
                c2 = (json.loads(line).get("message") or {}).get("content")
            except ValueError:
                continue
            for b in c2 if isinstance(c2, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in waiting:
                    name = waiting.pop(b["tool_use_id"])
                    out(f"  RESULT of {name} @{start}{' (error)' if b.get('is_error') else ''}\n    "
                          + block(result_text(b.get("content")), cap))
        for name in waiting.values():
            out(f"  RESULT of {name}: not in the transcript yet")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("transcript")
    ap.add_argument("offset", nargs="?", type=int, default=0)
    ap.add_argument("--width", type=int, default=300, help="cap for one-line items (tool calls, notes)")
    ap.add_argument("--raw", nargs="+", type=int, metavar="OFFSET", help="print these records in full instead of the delta")
    ap.add_argument("--cap", type=int, default=6000, help="cap per text, input field or result under --raw")
    ap.add_argument("--max-bytes", type=int, default=28000, help="page size; the rest is left for a run from MORE")
    ap.add_argument("--kinds", type=lambda s: set(s.upper().split(",")), help="print only these items, e.g. SAY,USER,NOTE")
    ap.add_argument("--grep", type=re.compile, metavar="REGEX", help="print the places this matches, whole records searched")
    a = ap.parse_args()
    if a.raw:
        return show_raw(a.transcript, a.raw, a.cap, a.max_bytes)
    path, offset, width = a.transcript, a.offset, a.width
    st = os.stat(path)
    if offset > st.st_size:
        sys.exit(f"offset {offset} is past the end ({st.st_size} bytes): the transcript was replaced; pass 0")
    skipped = collections.Counter()
    shown = 0
    printed = 0
    more = None
    last_ts = ""
    with open(path, "rb") as f:
        f.seek(offset)
        pos = offset
        if offset:
            f.seek(offset - 1)
            if f.read(1) != b"\n":
                partial = f.readline()
                pos = offset + len(partial)
                print(f"WARN offset {offset} is mid-line; skipped {len(partial)} bytes to the next line")
        for raw in iter(f.readline, b""):
            if not raw.endswith(b"\n"):
                break  # still being written; next tick reads it
            start, pos = pos, pos + len(raw)
            try:
                d = json.loads(raw)
            except ValueError:
                skipped["unparsable"] += 1
                continue
            ts = d.get("timestamp") or ""
            got = list(matches(d, a.grep) if a.grep else items(d, width))
            kept = [(tag, text) for tag, text in got if not a.kinds or tag in a.kinds]
            lines = [f"{ts[11:19] or '--:--:--'}Z @{start} {tag} {text}" for tag, text in kept]
            size = sum(len(line.encode()) + 1 for line in lines)
            if shown and printed + size > a.max_bytes:
                more = pos = start  # this record opens the next page
                break
            last_ts = ts or last_ts
            for line in lines:
                print(line)
            shown += len(lines)
            printed += size
            skipped.update(tag for tag, _ in got if a.kinds and tag not in a.kinds)
            if not got and not a.grep:
                kind = d.get("type")
                if kind == "user" and isinstance((d.get("message") or {}).get("content"), list):
                    kind = "tool_result"
                elif kind == "attachment":
                    kind = "attachment:" + str((d.get("attachment") or {}).get("type"))
                elif isinstance(d.get("payload"), dict):
                    p = d["payload"]
                    kind = f"{kind}:{(p.get('item') or {}).get('type') or p.get('type')}"
                skipped[kind] += 1
    if more is not None:
        print(f"MORE offset={more}: the page is full; run again from this offset for the rest")
    mtime = datetime.datetime.fromtimestamp(st.st_mtime, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"END offset={pos} size={st.st_size} mtime_ns={st.st_mtime_ns} mtime={mtime} "
          f"items={shown} last_record={last_ts or '-'} not_shown={dict(skipped.most_common())}")


if __name__ == "__main__":
    main()
