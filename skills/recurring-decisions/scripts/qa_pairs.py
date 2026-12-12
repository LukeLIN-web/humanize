"""Question -> answer pairs between the model and the user, from the Claude Code transcripts of every host.

    python3 qa_pairs.py <run> [--days 30] [--project REGEX] [--archive DIR] [--chunk-kb 300]
    python3 qa_pairs.py --pending [--hours 72]

<run> mode writes <run>/pairs.jsonl and <run>/chunk-<k>.jsonl (about --chunk-kb each, in time order), one line
per pair: {ts, proj, sid, q, u}. A pair is a message the user typed and the model's text since the user's previous
message, kept when the model asked something (a line starting with the ask mark, or a last line ending in a question
mark) or when the user's reply says the question should not have come to them ("记住", "说过", "不用问", ...).
`q` is cut to the part around the last ask mark, or to the last 500 characters. --project keeps the transcripts whose
project directory name matches REGEX.

--pending prints the interactive sessions whose last model text carries an ask-mark line with no user message after
it, among transcripts changed in the last --hours: the questions still waiting on the user, read the way the board
reads a card's question.

Only main-chain messages of interactive sessions count: subagent transcripts, sidechain entries and headless runs
(`claude -p`, entrypoint sdk-cli) are skipped. What the user "typed" can still be text another session relayed into
the box; the classifying agent drops those (references/classify-brief.md).

Homes come from skill-trace-review's extract.py (fleet config `dispatch.homes`, then ~). --archive (default
$TRANSCRIPT_ARCHIVE) adds a copy of older transcripts laid out <archive>/<host>/<project>/<sid>.jsonl, for history
past Claude Code's 30-day cleanup. A transcript found in several places is read once, from its largest copy.
"""
import calendar
import glob
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "skill-trace-review", "scripts"))
import extract  # noqa: E402  (homes() and the fleet config have one owner there)

ASK_MARK = "【等 user 定】"
ANSWER_SIGNAL = re.compile(r"记住|以后|我说过|说过很多次|说了多少次|不用问|别问|不要问|直接做|你定|自己定|又问|老问|每次都")
NOT_TYPED = ("<command-", "<local-command", "<system-reminder", "<task-notification", "[Request interrupted",
             "This session is being continued", "Caveat:", "Base directory for this skill")
MAX_USER_CHARS = 700  # what a person types; longer "user" turns are pasted logs or relays


def transcripts(since: float, archive: str, project: str = "") -> list[str]:
    best = {}
    roots = [os.path.join(h, ".claude", "projects", "*") for h in extract.homes()]
    if archive:
        roots.append(os.path.join(archive, "*", "*"))
    for root in roots:
        for f in glob.glob(root + "/*.jsonl"):
            if project and not re.search(project, os.path.basename(os.path.dirname(f))):
                continue
            try:
                st = os.stat(f)
            except OSError:
                continue
            if st.st_mtime < since:
                continue
            name = os.path.basename(f)
            if name not in best or best[name][1] < st.st_size:
                best[name] = (f, st.st_size)
    return [f for f, _ in best.values()]


def typed_text(entry: dict) -> str | None:
    """What the user typed in this entry, or None when it is a tool result, meta or harness text."""
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return None
    content = entry.get("message", {}).get("content")
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return None
        content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    s = (content or "").strip()
    if not s or s.startswith(NOT_TYPED):
        return None
    return s


def model_text(entry: dict) -> str:
    if entry.get("type") != "assistant" or entry.get("isSidechain"):
        return ""
    content = entry.get("message", {}).get("content")
    if not isinstance(content, list):
        return ""
    return "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")


def entries(path: str):
    """Entries of one interactive session; nothing for a headless run."""
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("entrypoint") == "sdk-cli":
                    return
                yield e
    except OSError:
        return


def asked(text: str) -> str:
    """The question: from the first line starting with the ask mark (the line the board shows) on, or ""."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip().lstrip("*#>- ").strip().startswith(ASK_MARK):
            return "\n  ".join(ln for ln in lines[i:] if ln.strip())
    return ""


def excerpt(q: str) -> str:
    i = q.rfind(ASK_MARK)
    return q[max(0, i - 300):i + 700] if i >= 0 else q[-500:]


def ends_in_question(q: str) -> bool:
    lines = [ln.strip() for ln in q.splitlines() if ln.strip()]
    return bool(lines) and bool(re.search(r"[？?][*）)」]*$", lines[-1]))


def pairs(path: str, since: float):
    proj = os.path.basename(os.path.dirname(path))
    said = []
    for e in entries(path):
        t = model_text(e)
        if t.strip():
            said.append(t)
            continue
        u = typed_text(e)
        if u is None:
            continue
        q = "\n".join(said)
        said = []
        ts = e.get("timestamp", "")
        if not q or len(u) > MAX_USER_CHARS or u.startswith("<pasted_content") or not ts or iso_epoch(ts) < since:
            continue
        if ASK_MARK in q or ends_in_question(q) or ANSWER_SIGNAL.search(u):
            yield {"ts": ts[:16], "proj": proj, "sid": os.path.basename(path)[:8], "q": excerpt(q), "u": u}


def iso_epoch(ts: str) -> float:
    try:
        return calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0.0


def pending(hours: float):
    since = time.time() - hours * 3600
    out = []
    for path in transcripts(since, ""):
        last, last_ts = "", ""
        for e in entries(path):
            t = model_text(e)
            if t.strip():
                last, last_ts = t, e.get("timestamp", "")
            elif typed_text(e) is not None:
                last = ""
        line = asked(last)
        if line:
            out.append((last_ts[:16], os.path.basename(os.path.dirname(path)), os.path.basename(path)[:8], line))
    for ts, proj, sid, line in sorted(out):
        print(f"{ts}  {proj}  {sid}\n  {line[:600]}\n")
    print(f"{len(out)} sessions waiting", file=sys.stderr)


def main(argv: list[str]):
    opts = {"--days": "30", "--archive": os.environ.get("TRANSCRIPT_ARCHIVE", ""), "--chunk-kb": "300", "--hours": "72",
            "--project": ""}
    args = []
    it = iter(argv)
    for a in it:
        if a in opts:
            opts[a] = next(it)
        elif a.startswith("-") and a != "--pending":
            sys.exit(__doc__)
        else:
            args.append(a)
    extract.announce()
    if "--pending" in args:
        return pending(float(opts["--hours"]))
    if len(args) != 1:
        sys.exit(__doc__)
    run = args[0]
    os.makedirs(run, exist_ok=True)
    since = time.time() - float(opts["--days"]) * 86400
    rows = [p for f in transcripts(since, opts["--archive"], opts["--project"]) for p in pairs(f, since)]
    rows.sort(key=lambda p: p["ts"])
    lines = [json.dumps(p, ensure_ascii=False) + "\n" for p in rows]
    with open(os.path.join(run, "pairs.jsonl"), "w", encoding="utf-8") as w:
        w.writelines(lines)
    budget, k, size, chunk = int(opts["--chunk-kb"]) * 1024, 0, 0, []
    for ln in lines + [None]:
        if ln is None or (chunk and size + len(ln.encode()) > budget):
            if chunk:
                with open(os.path.join(run, f"chunk-{k}.jsonl"), "w", encoding="utf-8") as w:
                    w.writelines(chunk)
                k += 1
            chunk, size = [], 0
            if ln is None:
                break
        chunk.append(ln)
        size += len(ln.encode())
    n_asked = sum(ASK_MARK in p["q"] for p in rows)
    print(f"{len(rows)} pairs ({n_asked} answer an ask-mark line), {k} chunks in {run}", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv[1:])
