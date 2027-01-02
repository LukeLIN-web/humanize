"""Question -> answer pairs between the model and the user, from the Claude Code and Codex sessions of every host.

    python3 qa_pairs.py <run> [--since ISO | --days N] [--project REGEX] [--archive DIR] [--chunk-kb 300] [--min-chunks N]
    python3 qa_pairs.py --pending [--hours 72]

<run> mode writes <run>/pairs.jsonl and <run>/chunk-<k>.jsonl (about --chunk-kb each, in time order), one line
per pair: {ts, proj, sid, wait_min, q, u}. It takes the pairs after a cutoff, printed first: --since (a UTC ISO time,
compared with the pairs' `ts`), else the last --days, else the largest `ts` in the previous round's pairs.jsonl
(the newest other round whose pairs.jsonl is not empty), else the last 30 days. Rounds are the directories beside
<run> and under tmp/recurring-decisions in every host's home, ordered by name. It refuses (exit 3) while a round
that has no report.md yet changed in the last hour: another session is running it there. With fewer than --min-chunks
chunks it writes nothing and says so: the next round then starts from the same cutoff and finds these pairs again.

A pair is a message the user typed and the model's text since the user's previous message, kept when the model
asked something (a line starting with the ask mark, or a last line ending in a question mark) or when the user's
reply says the question should not have come to them ("记住", "说过", "不用问", ...). What the user sends next, before
the model says anything, is added to `u` on its own line: a later line corrects an earlier one ("b", then "a").
`q` is what follows the last ask mark with 300 characters before it; the 1,000 characters before the mark when
nothing but the hand-over line follows it (the question was written above); without a mark, the last 500 characters.
`wait_min` is the minutes from the message with that mark (without one, the model's last message) to the reply.
--project keeps the sessions whose project directory name (the cwd with '-' for every other character) matches REGEX.

--pending prints the interactive sessions whose last model text carries an ask-mark line with no user message after
it, among transcripts changed in the last --hours: the questions still waiting on the user, from the heading they
stand under. A scheduled idea2todo round lists every unanswered question again, so only the newest one of a project is
printed, and any the user has talked in. A session that says it has no new question gets one line. Then, for the repositories those sessions ran in (a worktree counts as its main checkout),
the lines of the todo ledger that begin with the ask mark (or a bold "等 user 定" heading) and are not inside a done
item, with the head of the open item they sit in. The ledger is found by ARIS's genidea/scripts/find_pages.py, the
one owner of that lookup ($ARIS_REPO, else ~/.aris/repo).

Only main-chain messages of interactive sessions count: subagent transcripts, sidechain entries and headless runs
(`claude -p`, entrypoint sdk-cli; `codex exec`) are skipped. Text another session relayed into the box is dropped by
how it opens and by what only a relay carries (RELAYED, RELAY_MARK); the classifying agent drops the rest
(references/classify-brief.md).

Homes come from skill-trace-review's extract.py (fleet config `dispatch.homes`, then ~). --archive (default
$TRANSCRIPT_ARCHIVE) adds a copy of older transcripts laid out <archive>/<host>/<project>/<sid>.jsonl, for history
past Claude Code's 30-day cleanup. A transcript found in several places is read once, from its largest copy.
"""
import calendar
import functools
import glob
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "skill-trace-review", "scripts"))
import extract  # noqa: E402  (homes() and the fleet config have one owner there)

ASK_MARK = "【等 user 定】"
ANSWER_SIGNAL = re.compile(r"记住|以后|我说过|说过很多次|说了多少次|不用问|别问|不要问|直接做|你定|自己定|又问|老问|每次都")
NOT_TYPED = ("<command-", "<local-command", "<system-reminder", "<task-notification", "[Request interrupted",
             "This session is being continued", "Caveat:", "Base directory for this skill",
             "# AGENTS.md instructions", "<environment_context", "<user_instructions", "<turn_aborted", "<skill")
# Another session's message, or the prompt of a loop: it opens with a session name (`我是 codex:…`, `<repo>-w12…`).
RELAYED = re.compile(r"我是 |\[?(我是)?[A-Za-z]\w*(-\w+)*-(dispatcher|lead|overseer|w[a-z]?\d\w*)\b"
                     r"|todo dispatch\b|主?派单员|监审|监督检查")
# Or it carries, anywhere, a Codex session id, the wording of a ticket request or a job watcher, or a GPU ticket:
# `<repo>-<job>-<8+ hex digits>`, letters and digits both (the comment number in a pasted link has no letters), and no
# UUID, which the user does paste.
RELAY_MARK = re.compile(r"codex:01[0-9a-f]{6}|请(改|核)?签|新票|MemFree|(DONE|STALL): "
                        r"|(?<![\w/-])(?![\w-]*[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-)"
                        r"[a-z]\w*(-\w+)*-(?=\d*[a-f])(?=[a-f]*\d)[0-9a-f]{8,}\b")
MAX_USER_CHARS = 700  # what a person types; longer "user" turns are pasted logs or relays
LEDGER_ASK = re.compile(r"^[\s*#>-]*【?等 user 定")
ITEM = re.compile(r"^- \[([ xX])\]")
BUSY_S = 3600
HAND_OVER = re.compile(r"交接已写完，?可以关卡。?")  # what a dispatched card says last, after its ask mark
HEADING = re.compile(r"\s*(#{1,6} .*|\*\*[^*]+\*\*[：:]?\s*$)")
ASK_HEADING = re.compile(r"等\s*(你|user)|(你|user)\s*(来|拍板|决)?定")
NO_NEW = re.compile(r"(没有|无)新(的)?(问)?题")
ROUND_CARD = re.compile(r"-idea2todo-\d")  # the name of a scheduled round's session
ROUNDS = os.path.join("tmp", "recurring-decisions")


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
    for home in extract.homes():
        for f in glob.glob(os.path.join(home, ".codex", "sessions", "*", "*", "*", "rollout-*.jsonl")):
            name = os.path.basename(f)
            try:
                if name in best or os.path.getmtime(f) < since:
                    continue
            except OSError:
                continue
            meta = codex_meta(f)
            if isinstance(meta.get("source"), str) and meta["source"] != "exec" and (
                    not project or re.search(project, project_of(f))):
                best[name] = (f, 0)
    return [f for f, _ in best.values()]


def is_codex(path: str) -> bool:
    return os.path.basename(path).startswith("rollout-")


@functools.lru_cache(maxsize=None)
def codex_meta(path: str) -> dict:
    """The first record of a rollout; {} when it is not a session's (a subagent's `source` is a table)."""
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            first = json.loads(f.readline())
    except (OSError, ValueError):
        return {}
    return first.get("payload") or {} if first.get("type") == "session_meta" else {}


def project_of(path: str) -> str:
    if is_codex(path):
        return re.sub(r"[^A-Za-z0-9]", "-", codex_meta(path).get("cwd", ""))
    return os.path.basename(os.path.dirname(path))


def sid_of(path: str) -> str:
    # Codex ids open with the time: 13 characters are the millisecond, 8 are shared for a minute.
    return codex_meta(path).get("id", "")[:13] if is_codex(path) else os.path.basename(path)[:8]


def typed_text(entry: dict) -> str | None:
    """What the user typed in this entry, or None when it is a tool result, meta or harness text."""
    if entry.get("isMeta") or entry.get("isSidechain"):
        return None
    a = entry.get("attachment") or {}
    if entry.get("type") == "user":
        content = entry.get("message", {}).get("content")
    elif a.get("type") == "queued_command" and (a.get("origin") or {}).get("kind") == "human":
        content = a.get("prompt")  # typed while the model was working
    else:
        return None
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return None
        content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    s = (content or "").strip()
    if not s or s.startswith(NOT_TYPED) or RELAYED.match(s) or RELAY_MARK.search(s):
        return None
    return s


def model_text(entry: dict) -> str:
    if entry.get("type") != "assistant" or entry.get("isSidechain"):
        return ""
    content = entry.get("message", {}).get("content")
    if not isinstance(content, list):
        return ""
    return "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")


def codex_entries(path: str):
    """The messages of a rollout, as the Claude entries they correspond to."""
    cwd = codex_meta(path).get("cwd", "")
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            if '"message"' not in line[:400]:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            p = e.get("payload") or {}
            if e.get("type") != "response_item" or p.get("type") != "message" or p.get("role") not in ("user", "assistant"):
                continue
            text = "\n".join(c.get("text", "") for c in p.get("content") or [] if isinstance(c, dict))
            yield {"type": p["role"], "timestamp": e.get("timestamp", ""), "cwd": cwd,
                   "message": {"content": [{"type": "text", "text": text}]}}


def entries(path: str):
    """Entries of one interactive session; nothing for a headless run."""
    if is_codex(path):
        yield from codex_entries(path)
        return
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


def is_ask_line(line: str) -> bool:
    return line.strip().lstrip("*#>- ").strip().startswith(ASK_MARK)


def asks_above(rest: str) -> bool:
    """Whether nothing follows the ask mark but the hand-over line: the question was written before it."""
    return not HAND_OVER.sub("", rest.replace(ASK_MARK, "")).strip("*#>-：: \n")


def asked(text: str) -> tuple[str, str]:
    """(the question, what follows the ask mark) of a message with a line starting with the ask mark, else ("", "").
    The question starts at the nearest heading above that line, one that says it waits on the user before any other.
    Without a heading it starts at the mark, or 1,000 characters above it when the question was written there."""
    lines = text.splitlines()
    at = next((i for i, line in enumerate(lines) if is_ask_line(line)), None)
    if at is None:
        return "", ""
    tail = "\n".join(lines[at:])
    heads = [i for i in range(at) if HEADING.match(lines[i])]
    start = next((i for i in reversed(heads) if ASK_HEADING.search(lines[i])), heads[-1] if heads else None)
    if start is not None:
        tail = "\n".join(lines[start:])
    elif asks_above(tail):
        tail = "\n".join(lines[:at]).strip()[-1000:]
    return "\n  ".join(ln for ln in tail.splitlines() if ln.strip()), " ".join(lines[at:])


def excerpt(q: str) -> str:
    i = q.rfind(ASK_MARK)
    if i < 0:
        return q[-500:]
    return q[max(0, i - 1000):] if asks_above(q[i:]) else q[max(0, i - 300):i + 700]


def ends_in_question(q: str) -> bool:
    lines = [ln.strip() for ln in q.splitlines() if ln.strip()]
    return bool(lines) and bool(re.search(r"[？?][*）)」]*$", lines[-1]))


def pairs(path: str, since: float):
    proj, sid = project_of(path), sid_of(path)
    said, kept = [], None  # kept: the last pair, held until the model speaks, since the user may still correct it
    for e in entries(path):
        t = model_text(e)
        if t.strip():
            if kept:
                yield kept
                kept = None
            said.append((e.get("timestamp", ""), t))
            continue
        u = typed_text(e)
        if u is None:
            continue
        if kept and len(u) <= MAX_USER_CHARS:
            kept["u"] += "\n" + u
            continue
        q = "\n".join(t for _, t in said)
        at = next((ts for ts, t in reversed(said) if ASK_MARK in t), said[-1][0] if said else "")
        said = []
        ts = e.get("timestamp", "")
        if not q or len(u) > MAX_USER_CHARS or u.startswith("<pasted_content") or not ts or iso_epoch(ts) < since:
            continue
        if ASK_MARK in q or ends_in_question(q) or ANSWER_SIGNAL.search(u):
            kept = {"ts": ts[:16], "proj": proj, "sid": sid, "wait_min": round((iso_epoch(ts) - iso_epoch(at)) / 60),
                    "q": excerpt(q), "u": u}
    if kept:
        yield kept


def iso_epoch(ts: str) -> float:
    try:
        return calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0.0


def main_checkout(cwd: str) -> str:
    """The main checkout of the repository cwd is in (a worktree's ledger is a stale copy), or ""."""
    if not cwd or not os.path.isdir(cwd):
        return ""
    r = subprocess.run(["git", "-C", cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    common = r.stdout.strip()
    return os.path.dirname(common) if r.returncode == 0 and common.endswith("/.git") else ""


def ledger(repo: str) -> str:
    finder = [os.path.join(d, "genidea", "scripts", "find_pages.py") for d in extract.aris_skills()]
    if not finder or not os.path.isfile(finder[0]):
        return ""
    r = subprocess.run([sys.executable, finder[0], repo], capture_output=True, text=True)
    rows = [ln.split("\t") for ln in r.stdout.splitlines() if ln.startswith("todo\t")]
    return os.path.join(repo, rows[0][1]) if rows else ""


def ledger_asks(path: str):
    """(line number, text, open item's (line number, head) or None) for each ask line not inside a done item."""
    item = None
    with open(path, encoding="utf-8", errors="ignore") as f:
        for n, line in enumerate(f, 1):
            m = ITEM.match(line)
            if m:
                item = (n, line.strip(), m.group(1) == " ")
            elif line.strip() and not line[0].isspace():
                item = None
            if LEDGER_ASK.match(line) and (item is None or item[2]):
                yield n, line.strip(), item[:2] if item else None


def pending(hours: float):
    since = time.time() - hours * 3600
    out, cwds, newest = [], set(), {}
    for path in transcripts(since, ""):
        last, last_ts, cwd, name, answered, talked = "", "", "", "", False, False
        for e in entries(path):
            cwd = e.get("cwd") or cwd
            name = e.get("agentName") or name
            t = model_text(e)
            if t.strip():
                last, last_ts, answered = t, e.get("timestamp", ""), True
            elif typed_text(e) is not None:
                last, talked = "", answered
        question, tail = asked(last)
        if question:
            proj, is_round = project_of(path), bool(ROUND_CARD.search(name)) and not talked
            out.append((last_ts[:16], proj, sid_of(path), question, tail, is_round))
            cwds.add(cwd)
            if is_round:
                newest[proj] = max(newest.get(proj, ""), last_ts[:16])
    kept = [r for r in sorted(out) if not r[5] or r[0] == newest[r[1]]]
    for ts, proj, sid, question, tail, _ in kept:
        said = tail[:300] if NO_NEW.search(tail) else question[:3000]
        print(f"{ts}  {proj}  {sid}\n  {said}\n")
    print(f"{len(kept)} sessions waiting; {len(out) - len(kept)} older idea2todo rounds not listed", file=sys.stderr)
    repos = sorted({main_checkout(c) for c in cwds} - {""})
    for repo in repos:
        path = ledger(repo)
        if not path:
            print(f"{repo}: no todo ledger found", file=sys.stderr)
            continue
        asks = list(ledger_asks(path))
        print(f"## {path}: {len(asks)} lines waiting on the user")
        shown = None
        for n, text, item in asks:
            if item and item != shown:
                print(f"{item[0]}  {item[1][:160]}")
            shown = item
            print(f"{'  ' if item else ''}{n}  {text[:240]}")
        print()
    unread = len(cwds) - len(repos)
    if unread:
        print(f"{unread} waiting sessions ran outside a git checkout readable here: their ledgers are not listed",
              file=sys.stderr)


def max_ts(path: str) -> str:
    best = ""
    with open(path, encoding="utf-8") as f:
        for line in f:
            best = max(best, json.loads(line).get("ts", ""))
    return best


def cutoff(run: str, opts: dict, days_given: bool) -> tuple[str, str]:
    """The ts the pairs must be later than, and where it came from; exits while another round is running."""
    me = os.path.abspath(run)
    beside = [os.path.dirname(me)] + [os.path.join(h, ROUNDS) for h in extract.homes()]
    rounds = {os.path.realpath(d) for b in beside for d in glob.glob(os.path.join(b, "*")) if os.path.isdir(d)}
    rounds = sorted(rounds - {os.path.realpath(me)}, key=os.path.basename)
    for d in rounds:
        try:
            changed = max(os.path.getmtime(f) for f in [d] + glob.glob(os.path.join(d, "*")))
        except (OSError, ValueError):
            continue
        if not os.path.exists(os.path.join(d, "report.md")) and time.time() - changed < BUSY_S:
            print(f"{d} has no report.md and changed {int((time.time() - changed) / 60)} min ago: another session "
                  f"is running this round there. Do not start a second one; tell the user that directory.",
                  file=sys.stderr)
            sys.exit(3)
    if opts["--since"]:
        return opts["--since"], "--since"
    if not days_given:
        for d in reversed(rounds):
            prev = os.path.join(d, "pairs.jsonl")
            if os.path.isfile(prev) and os.path.getsize(prev):
                return max_ts(prev), f"the last pair of the previous round, {prev}"
    start = time.gmtime(time.time() - float(opts["--days"]) * 86400)
    return time.strftime("%Y-%m-%dT%H:%M", start), f"the last {opts['--days']} days"


def main(argv: list[str]):
    opts = {"--days": "30", "--archive": os.environ.get("TRANSCRIPT_ARCHIVE", ""), "--chunk-kb": "300", "--hours": "72",
            "--project": "", "--since": "", "--min-chunks": "0"}
    days_given = "--days" in argv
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
    after, why = cutoff(run, opts, days_given)
    print(f"pairs after {after} ({why})", file=sys.stderr)
    since = iso_epoch((after + ("T00:00:00" if len(after) == 10 else ":00"))[:19])
    rows = [p for f in transcripts(since, opts["--archive"], opts["--project"]) for p in pairs(f, since)
            if p["ts"] > after]
    rows.sort(key=lambda p: p["ts"])
    lines = [json.dumps(p, ensure_ascii=False) + "\n" for p in rows]
    budget, size, chunks = int(opts["--chunk-kb"]) * 1024, 0, []
    for ln in lines:
        if not chunks or size + len(ln.encode()) > budget:
            chunks.append([])
            size = 0
        chunks[-1].append(ln)
        size += len(ln.encode())
    n_asked = sum(ASK_MARK in p["q"] for p in rows)
    found = f"{len(rows)} pairs ({n_asked} answer an ask-mark line), {len(chunks)} chunks"
    if len(chunks) < int(opts["--min-chunks"]):
        print(f"{found}: fewer than --min-chunks {opts['--min-chunks']}, nothing written; they wait for the next round",
              file=sys.stderr)
        return
    os.makedirs(run, exist_ok=True)
    for name, part in [("pairs.jsonl", lines), *((f"chunk-{k}.jsonl", c) for k, c in enumerate(chunks))]:
        with open(os.path.join(run, name), "w", encoding="utf-8") as w:
            w.writelines(part)
    print(f"{found} in {run}", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv[1:])
