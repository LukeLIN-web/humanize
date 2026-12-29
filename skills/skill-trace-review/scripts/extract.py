"""Per-invocation traces of skills, from the Claude Code transcripts of every host this machine reads.

    python3 extract.py <out_dir> --list [--days 7]
    python3 extract.py <out_dir> <skill> [<skill> ...] [--days 60] [--keep 60]
    python3 extract.py --calls <transcript-or-rollout.jsonl> [...] [--grep REGEX] [--grep-result REGEX]
                         [--after SKILL] [--results N] [--text] [--user] [--count]
    python3 extract.py --cost <tsv> [--days 30]
    python3 extract.py --spent <home> <from> <to>

--list writes <out_dir>/skills.tsv: each skill invoked in the last --days days (by the time of the
invocation itself, not of the file it sits in) that resolves to a SKILL.md here (the cwd repo's .claude/skills, ~/.claude/skills, this repo's skills, the ARIS checkout's skills), with its Claude invocation count (Skill calls and slash commands), its path reads
(sessions that read the whole SKILL.md by path: mostly subagents, review and apply agents among
them), its Codex full reads (a tool call that cats the SKILL.md), the SKILL.md size,
(count + path_reads + codex_full_reads) x size (what loading it cost) and the resolved path,
largest cost first.

--calls prints every tool call of the given Claude transcripts or Codex rollouts untruncated
(the trace files cut them): index, time, tool, the whole input, and with --results N the first N
characters of its result. --grep keeps the calls whose input matches; the last line per file is
the count, so counting a command is one call. --text also prints, in order, what the user wrote
(`[user]`; a task notification is cut to its status and summary) and the model's text (`[model]`),
whole; --grep then keeps the texts that match too. --user prints only what the user typed (no tool calls, no
notifications), each after the end of the model's message it answers. --grep-result keeps the calls whose result matches
(an error message, say). --after keeps what came after the session first got the skill: its Skill or
slash call, or the first call that names its SKILL.md; a file that never did is skipped. --count prints
one line per file, `<calls matched> of <calls>  <path>`, and a total.

--cost writes <tsv>: for each skill that resolves as for --list, what one Skill call or slash command of it
spent, over the invocations of the last --days days: n, median, p90, max, largest p90 first. An invocation
spends every model call of its session after it, until the session's next user message (is_human: a task
notification, hook output, scheduled prompt or compaction summary is not one) or the next invocation of the
same skill there, plus the calls in that time of the session's subagent transcripts (<session>/subagents/).
Tokens are input-equivalent, at API prices relative to uncached input: input + 1.25 cache_creation + 0.1
cache_read + 5 output; models are not weighted, a call written as several rows counts once, and compaction
calls (kept outside the transcripts) are not counted. A Read(path) is not counted: reading a SKILL.md is not
always running it. Each new round (open_round.py) writes it to todo-dispatch's SKILL_COST, where `dispatch.py
auto` reads it: a cache of the transcripts, regenerated and never edited.

--spent prints the input-equivalent tokens of every model call under <home>/.claude/projects, subagents
included, from <from> to <to> (UTC without a zone, e.g. 2026-12-14T10:20): how todo-dispatch's WINDOW_TOKENS
is measured.

With skill names, one file per skill, <out_dir>/<skill>.txt: for each invocation (newest first,
the newest --keep) the transcript path, how it was invoked (Skill tool call, /slash command typed by the user (a command tag quoted inside a
tool result or a summary is not one), or `Read(path)`: a
session that was never handed the skill and read the whole SKILL.md by path, as a subagent told to
"read it by path" does; counted once per session), the user's message before it, and what the session did next: `A:` the model's text, `T:` tool calls,
`R:` short tool results, `HUMAN:` the user's next messages (stops after the third, or 260 events).
Its second line gives the time of the last commit that touched the skill's directory and how many
of the invocations came after it (those are the ones that saw the current text). The next lines
name the independent copies: a real directory (not a link) of the same name under
<home>/.codex/skills, .agents/skills or .claude/skills, which drifts from the canonical one.
A skill that Codex read also gets <out_dir>/<skill>.codex.txt: one block per rollout started in the
window (turns, full and partial reads, compactions, cwd, path), then each read and compaction by
turn. A turn is one tick of a loop; hash checks (sha256sum, stat) are counted in no column. The
history a forked subagent inherits from its parent is not counted as its own.

Homes: `dispatch.homes` with <NN> replaced by each host in `dispatch.card_hosts` and
`dispatch.no_card_hosts` (closed to new cards, its old transcripts still count), then ~ here (so a
transcript reachable both ways is written with the path every host can open), from the
fleet config ($HUMANIZE_FLEET_CONFIG, else ~/.humanize/fleet.yaml,
as in todo-dispatch/scripts/dispatch.py). Homes this machine cannot see, or that do not answer within 8 s (a dead NFS mount), are skipped. Transcripts are
<home>/.claude/projects, rollouts <home>/.codex/sessions. The homes read and not read go to stderr, with a warning
when no fleet config was found (only this host is read then).
"""
import bisect
import datetime
import functools
import glob
import itertools
import json
import math
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import yaml

MAX_EVENTS = 260
MAX_CHARS_PER_INV = 24000
ANSWERED = 400
HERE = os.path.dirname(os.path.abspath(__file__))


def fleet_path() -> str:
    return os.environ.get("HUMANIZE_FLEET_CONFIG") or os.path.expanduser("~/.humanize/fleet.yaml")


def fleet() -> dict:
    try:
        with open(fleet_path(), encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        return {}


_HOMES = None


def homes() -> list[str]:
    global _HOMES
    if _HOMES is None:
        _HOMES = _homes()
    return _HOMES


def _homes() -> list[str]:
    d = fleet().get("dispatch", {})
    # a host that no longer opens cards keeps the transcripts of the ones it opened
    hosts = dict.fromkeys(str(h) for h in [*d.get("card_hosts", []), *d.get("no_card_hosts", [])])
    hs = [d["homes"].replace("<NN>", h) for h in hosts] if d.get("homes") else []
    return [h for h in hs + [os.path.expanduser("~")] if alive(h)]


UNREAD = []  # the homes named by the fleet config that this machine cannot see, with why


def alive(home: str) -> bool:
    """A directory that answers. The probe runs in a child so that a dead NFS mount cannot hang this process."""
    try:
        if subprocess.run(["test", "-d", home], timeout=8).returncode == 0:
            return True
        UNREAD.append(f"{home} (no such directory here)")
    except subprocess.TimeoutExpired:
        UNREAD.append(f"{home} (did not answer within 8 s)")
    return False


def announce():
    if not os.path.isfile(fleet_path()):
        print(f"WARNING: no fleet config at {fleet_path()}; reading this host only. Run from the project "
              "checkout or set HUMANIZE_FLEET_CONFIG.", file=sys.stderr)
    print("homes read: " + " ".join(homes()), file=sys.stderr)
    print("homes not read: " + (", ".join(UNREAD) or "none"), file=sys.stderr)


def files(sub: str, since: float) -> list[str]:
    """*.jsonl under <home>/<sub> changed since `since`, one per file name (a home can be reachable twice)."""
    seen, out = set(), []
    for h in homes():
        for f in glob.glob(os.path.join(h, sub) + "/**/*.jsonl", recursive=True):
            name = os.path.basename(f)
            try:
                if name in seen or os.path.getmtime(f) < since:
                    continue
            except OSError:
                continue
            seen.add(name)
            out.append(f)
    return out


def scan(work, paths):
    """work(path, text) of each readable file, in the order of `paths`. Parsing is CPU-bound and one core
    took ten minutes over a fleet's transcripts, so the files are shared among processes."""
    with ProcessPoolExecutor(min(16, os.cpu_count() or 1)) as pool:
        yield from pool.map(functools.partial(_read, work), paths, chunksize=4)


def _read(work, path):
    try:
        with open(path, errors="ignore") as fh:
            raw = fh.read()
    except OSError:
        return []
    return work(path, raw)


def aris_skills() -> list[str]:
    """The ARIS checkout's skills dir, found the way ARIS skills find it ($ARIS_REPO, else ~/.aris/repo), so a skill
    that lives there resolves on every host, not only on hosts whose ~/.claude/skills links it."""
    repo = os.environ.get("ARIS_REPO", "")
    if not repo:
        try:
            repo = open(os.path.expanduser("~/.aris/repo"), encoding="utf-8").read().strip()
        except OSError:
            return []
    return [os.path.join(repo, "skills")] if repo else []


def skill_file(name: str) -> str | None:
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip()
    for d in ([os.path.join(top, ".claude", "skills")] if top else []) + [
            os.path.expanduser("~/.claude/skills"), os.path.dirname(os.path.dirname(HERE))] + aris_skills():
        p = os.path.join(d, name, "SKILL.md")
        if os.path.isfile(p):
            return os.path.realpath(p)
    return None


def copies(name: str) -> list[str]:
    """Real directories named like the skill under each home's skill dirs: copies that drift."""
    p = skill_file(name)
    out = []
    for h in homes():
        for sub in (".codex/skills", ".agents/skills", ".claude/skills"):
            d = os.path.join(h, sub, name)
            if os.path.islink(d) or not os.path.isdir(d):
                continue
            mine = os.path.join(d, "SKILL.md")
            same = p and os.path.isfile(mine) and open(mine, "rb").read() == open(p, "rb").read()
            out.append(f"{d} (SKILL.md {'same as' if same else 'differs from'} {p})")
    return out


def last_commit(name: str):
    """(UTC ISO time, short sha) of the last commit that touched the skill's directory, or None."""
    p = skill_file(name)
    if not p:
        return None
    r = subprocess.run(["git", "-C", os.path.dirname(p), "log", "-1", "--format=%ct %h", "--", "."],
                       capture_output=True, text=True).stdout.split()
    return (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(r[0]))), r[1]) if len(r) == 2 else None


SKILL_PATH = re.compile(r"([\w.-]+)/SKILL\.md")
PIECE = re.compile(r"\\n|\n|;|&&|\|")


def read_kind(piece: str) -> str:
    if re.search(r"\b(sha256sum|md5sum|stat|ls)\b", piece):
        return "check"
    if re.search(r"\bcat\b", piece):
        return "full"
    return "part"


def named(command: str):
    """(skill, piece) per SKILL.md a shell command names, by its path or after `cd <skill directory> &&`."""
    here = ""
    for piece in PIECE.split(command):
        cd = re.match(r"\W*(?:cmd\W+)?cd\s+([^\s\"']+)", piece)
        if cd:
            here = cd.group(1).rstrip("/")
        for m in SKILL_PATH.finditer(re.sub(r"(?<![\w./*-])SKILL\.md", lambda _: here + "/SKILL.md", piece)):
            yield m.group(1), piece


def rollout(raw: str):
    """One Codex rollout: start, cwd, turns, and (turn, skill, kind, command, time) per SKILL.md named in a
    tool call, plus (turn, "", "compacted", "", time) per compaction. Skill lists in the prompt are not tool calls.
    A forked subagent's rollout opens with its parent's history, up to `subagent_history_start_ordinal`: those
    reads are the parent's, already counted in its own rollout."""
    start = cwd = ""
    turn, rows, own = 0, [], 0
    keep = ('"session_meta"', '"compacted"', '"task_started"', "SKILL.md")
    for e in events("\n".join(l for l in raw.splitlines() if any(k in l for k in keep))):
        p = e.get("payload") or {}
        t = e.get("type")
        if t == "session_meta":
            if not start:  # the first row is this rollout's; a fork carries its parent's after it
                start, cwd = p.get("timestamp") or e.get("timestamp", ""), p.get("cwd", "")
                own = p.get("subagent_history_start_ordinal") or 0
        elif e.get("ordinal", own) < own:
            continue
        elif t == "compacted":
            rows.append((turn, "", "compacted", "", e.get("timestamp", "")))
        elif t == "event_msg" and p.get("type") == "task_started":
            turn += 1
        elif t == "response_item" and p.get("type") in ("custom_tool_call", "function_call"):
            for skill, piece in named(str(p.get("input") or p.get("arguments") or "")):
                rows.append((turn, skill, read_kind(piece), piece.strip()[-160:], e.get("timestamp", "")))
    return start, cwd, turn, rows


def _rollout_of(f, raw):
    return [(f, rollout(raw))] if "SKILL.md" in raw else []


def rollouts(since: float):
    return itertools.chain.from_iterable(scan(_rollout_of, files(".codex/sessions", since)))


def text_of(content, n):
    if isinstance(content, str):
        return content[:n]
    out = []
    for b in content or []:
        if isinstance(b, dict):
            if b.get("type") == "text":
                out.append(b.get("text", ""))
            elif b.get("type") == "tool_result":
                out.append(text_of(b.get("content"), n))
    return " ".join(out)[:n]


def typed(content) -> str:
    """The text blocks of a message, without its tool results."""
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def is_human(e):
    """A message the user sent (or a script typed in as the user). Not one: a tool result, a meta row (a
    skill's text, hook output, another session's message, most scheduled prompts), a scheduled slash
    command, a compaction summary, a task notification."""
    if e.get("type") != "user" or e.get("isMeta") or e.get("isCompactSummary") or e.get("turnOrigin") == "scheduled":
        return False
    c = e.get("message", {}).get("content")
    if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
        return False
    t = text_of(c, 400)
    return (bool(t.strip()) and not t.lstrip().startswith(("<local-command", "<task-notification>"))
            and "<system-reminder>" not in t[:30])


CMD = re.compile(r"<command-name>/(?:[\w-]+:)?([\w-]+)</command-name>")


def invocations(e):
    """(skill, how) for each skill this event invokes. A whole-file read of a SKILL.md by path is
    yielded with how = "Read(path) ..."; `session_invocations` keeps it only when the session was
    not handed that skill before."""
    if e.get("type") == "assistant":
        for b in e.get("message", {}).get("content", []) or []:
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            inp = b.get("input") or {}
            if b.get("name") == "Skill":
                s = str(inp.get("skill", ""))
                yield s.split(":")[-1], "Skill(" + json.dumps(inp, ensure_ascii=False)[:300] + ")"
            elif b.get("name") == "Read" and not inp.get("offset") and not inp.get("limit"):
                m = SKILL_PATH.search(str(inp.get("file_path", "")) + "\n")
                if m and str(inp.get("file_path", "")).endswith("/SKILL.md"):
                    yield m.group(1), "Read(path) " + str(inp.get("file_path"))
            elif b.get("name") == "Bash":
                for skill, piece in named(str(inp.get("command", ""))):
                    if read_kind(piece) == "full":
                        yield skill, "Read(path) " + piece.strip()[-200:]
    elif e.get("type") == "user":
        t = typed(e.get("message", {}).get("content"))
        m = CMD.search(t[:2000]) if t.lstrip().startswith(("<command-message>", "<command-name>")) else None
        if m:
            a = re.search(r"<command-args>(.*?)</command-args>", t, re.S)
            yield m.group(1), "/" + m.group(1) + " " + (a.group(1)[:300] if a else "")


def session_invocations(ev):
    """(index, skill, how) over one transcript: every Skill call and slash command, and the first
    whole-file path read of a skill the session had not been handed before it."""
    handed = set()
    for i, e in enumerate(ev):
        for s, how in invocations(e):
            if how.startswith("Read(path)"):
                if s in handed:
                    continue
            handed.add(s)
            yield i, s, how


def render(e):
    t = e.get("type")
    c = e.get("message", {}).get("content")
    lines = []
    if t == "assistant":
        for b in c or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and b.get("text", "").strip():
                lines.append("A: " + b["text"].strip().replace("\n", " ")[:700])
            elif b.get("type") == "tool_use":
                inp = b.get("input") or {}
                if b.get("name") == "Agent":
                    s = "Agent[" + str(inp.get("description", "")) + "] " + str(inp.get("prompt", ""))[:900]
                else:
                    s = b.get("name", "") + " " + json.dumps(inp, ensure_ascii=False)[:350]
                lines.append("T: " + s.replace("\n", " "))
    elif t == "user":
        if isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    lines.append("R: " + text_of(b.get("content"), 220).replace("\n", " "))
        if is_human(e):
            lines.append("HUMAN: " + text_of(c, 900).replace("\n", " "))
    return lines


def events(raw):
    """The rows of a transcript. What the user typed while the model was working is stored as an attachment;
    it comes out as the user message it is."""
    for line in raw.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        a = e.get("attachment") if isinstance(e, dict) else None
        if isinstance(a, dict) and a.get("type") == "queued_command" and a.get("commandMode") == "prompt" \
                and (a.get("origin") or {}).get("kind", "human") == "human" and not a.get("isMeta"):
            e = {**e, "type": "user", "message": {"role": "user", "content": a.get("prompt")}}
        yield e


def opt(args, name, default):
    if name in args:
        i = args.index(name)
        v = args[i + 1]
        del args[i:i + 2]
        return type(default)(v)
    return default


def _invoked(since_iso, f, raw):
    """(skill, how) per invocation of transcript `f` since `since_iso`."""
    if '"name":"Skill"' not in raw and "<command-name>" not in raw and "SKILL.md" not in raw:
        return []
    ev = list(events(raw))
    return [(s, how) for i, s, how in session_invocations(ev) if ev[i].get("timestamp", "") >= since_iso]


def list_skills(out_dir, days):
    since = time.time() - days * 86400
    since_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since))
    counts, paths, codex = {}, {}, {}
    for found in scan(functools.partial(_invoked, since_iso), files(".claude/projects", since)):
        for s, how in found:
            into = paths if how.startswith("Read(path)") else counts
            into[s] = into.get(s, 0) + 1
    for _, (_, _, _, rows) in rollouts(since):
        for _, s, kind, _, ts in rows:
            if kind == "full" and ts >= since_iso:
                codex[s] = codex.get(s, 0) + 1
    rows = []
    for s in set(counts) | set(paths) | set(codex):
        p = skill_file(s)
        if p:
            n, r, c, size = counts.get(s, 0), paths.get(s, 0), codex.get(s, 0), os.path.getsize(p)
            rows.append(((n + r + c) * size, n, r, c, size, s, p))
    rows.sort(reverse=True)
    with open(os.path.join(out_dir, "skills.tsv"), "w") as fh:
        fh.write(f"# skills invoked in the last {days} days, by (count + path_reads + codex_full_reads) x SKILL.md bytes\n"
                 "cost\tcount\tpath_reads\tcodex_full_reads\tbytes\tskill\tpath\n")
        for r in rows:
            fh.write("\t".join(map(str, r)) + "\n")
    print(open(os.path.join(out_dir, "skills.tsv")).read(), end="")


WEIGHTS = {"input_tokens": 1, "cache_creation_input_tokens": 1.25, "cache_read_input_tokens": 0.1, "output_tokens": 5}


def model_calls(ev) -> dict:
    """{id: (time, input-equivalent tokens)} per model call. A call is written as one row per content
    block, each with the whole call's usage: it counts once, at its first row's time."""
    out = {}
    for e in ev:
        u = e.get("message", {}).get("usage") if e.get("type") == "assistant" else None
        k = u and (e["message"].get("id") or e.get("uuid"))
        if k and k not in out:
            out[k] = (e.get("timestamp", ""), sum(w * (u.get(n) or 0) for n, w in WEIGHTS.items()))
    return out


def costs(f, ev):
    """(time, skill, input-equivalent tokens) per Skill call or slash command of transcript `f` (events `ev`),
    as --cost counts them."""
    invs = [(i, s) for i, s, how in session_invocations(ev) if not how.startswith("Read(path)")]
    if not invs:
        return
    calls = model_calls(ev)
    for g in glob.glob(f[:-len(".jsonl")] + "/subagents/**/*.jsonl", recursive=True):
        try:
            with open(g, errors="ignore") as fh:
                calls.update(model_calls(events(fh.read())))
        except OSError:
            pass
    calls = sorted(calls.values())
    times, total = [ts for ts, _ in calls], [0, *itertools.accumulate(n for _, n in calls)]
    humans, starts = [j for j, e in enumerate(ev) if is_human(e)], {}
    for i, s in invs:
        starts.setdefault(s, []).append(i)
    for i, s in invs:  # until the next user message or the next invocation of the same skill
        end = min((l[k] for l in (humans, starts[s]) if (k := bisect.bisect_right(l, i)) < len(l)), default=None)
        t0, t1 = ev[i].get("timestamp", ""), "~" if end is None else ev[end].get("timestamp", "")  # "~" sorts last
        yield t0, s, total[bisect.bisect_left(times, t1)] - total[bisect.bisect_right(times, t0)]


def rank(v, q):
    """The nearest-rank q-quantile of v."""
    return sorted(v)[max(0, math.ceil(q * len(v)) - 1)]


def _costs_since(since_iso, f, raw):
    if '"name":"Skill"' not in raw and "<command-name>" not in raw:
        return []
    return [(s, n) for t0, s, n in costs(f, list(events(raw))) if t0 >= since_iso]


def list_costs(path, days):
    since = time.time() - days * 86400
    since_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since))
    spent = {}
    for found in scan(functools.partial(_costs_since, since_iso), files(".claude/projects", since)):
        for s, n in found:
            spent.setdefault(s, []).append(n)
    rows = sorted(((rank(v, .9), s, len(v), rank(v, .5), max(v)) for s, v in spent.items() if skill_file(s)),
                  reverse=True)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path + ".new", "w") as fh:
        fh.write(f"# input-equivalent tokens one Skill call or slash command spent, invocations of the {days} days "
                 f"to {time.strftime('%Y-%m-%d', time.gmtime())}; written by extract.py --cost, not edited\n"
                 "skill\tn\tmedian\tp90\tmax\n")
        for p90, s, n, med, mx in rows:
            fh.write(f"{s}\t{n}\t{med:.0f}\t{p90:.0f}\t{mx:.0f}\n")
    os.replace(path + ".new", path)  # dispatch.py never reads a half-written table
    print(open(path).read(), end="")


def spent_between(home, t0, t1):
    since = datetime.datetime.fromisoformat(t0).replace(tzinfo=datetime.timezone.utc).timestamp()
    calls = {}
    for f in glob.glob(os.path.join(home, ".claude", "projects") + "/**/*.jsonl", recursive=True):
        try:
            if os.path.getmtime(f) >= since:
                with open(f, errors="ignore") as fh:
                    calls.update(model_calls(events(fh.read())))
        except OSError:
            continue
    mine = [n for ts, n in calls.values() if t0 <= ts < t1]
    print(f"{len(mine)} model calls, {sum(mine):.0f} input-equivalent tokens")


def extract_codex(out_dir, skills, since):
    """<skill>.codex.txt for each skill some Codex rollout started since `since` read."""
    blocks = {s: [] for s in skills}
    for f, (start, cwd, turns, rows) in rollouts(since):
        if not start or start < time.strftime("%Y-%m-%dT%H:%M", time.gmtime(since)):
            continue
        for s in skills:
            mine = [r for r in rows if r[1] == s and r[2] in ("full", "part")]
            if not mine:
                continue
            full = sum(r[2] == "full" for r in mine)
            comp = [r for r in rows if r[2] == "compacted"]
            lines = [f"  turn {t}: {k}: {c}" if k != "compacted" else f"  turn {t}: COMPACTED"
                     for t, _, k, c, _ in sorted(mine + comp, key=lambda r: r[0])]
            blocks[s].append((start, f"======== {start[:16]} turns={turns} full_reads={full} "
                                     f"partial_reads={len(mine) - full} compactions={len(comp)} cwd={cwd}\n  {f}\n"
                                     + "\n".join(lines)))
    for s, b in blocks.items():
        if not b:
            continue
        with open(os.path.join(out_dir, f"{s}.codex.txt"), "w") as fh:
            fh.write(f"# {s}: {len(b)} Codex rollouts that read it (newest first). A turn is one tick; "
                     "hash checks are not listed.\n")
            lc = last_commit(s)
            if lc:
                fh.write(f"# skill directory last committed {lc[0]} ({lc[1]}): "
                         f"{sum(st >= lc[0][:16] for st, _ in b)} rollouts started after it\n")
            fh.write("\n")
            fh.write("\n\n".join(x for _, x in sorted(b, reverse=True)) + "\n")
        print(s, "codex rollouts", len(b), flush=True)


def _traced(skills, f, raw):
    """(skill, time, path, how, request, what the session did next) per invocation of `skills` in transcript `f`."""
    hit = [s for s in skills if f':{s}"' in raw or f'"skill":"{s}"' in raw or f"/{s}</command-name>" in raw
           or f"{s}/SKILL.md" in raw]
    if not hit:
        return []
    ev, out = list(events(raw)), []
    for i, s, how in session_invocations(ev):
        if s not in hit:
            continue
        req = ""
        for j in range(i, max(-1, i - 40), -1):
            if is_human(ev[j]):
                req = text_of(ev[j].get("message", {}).get("content"), 1200).replace("\n", " ")
                break
        body, humans = [], 0
        for n, e in enumerate(ev[i + 1:], 1):
            humans += is_human(e)
            body.extend(render(e))
            if humans >= 3 or n >= MAX_EVENTS:
                break
        txt = "\n".join(body)
        if len(txt) > MAX_CHARS_PER_INV:
            txt = txt[:MAX_CHARS_PER_INV // 2] + "\n…[cut]…\n" + txt[-MAX_CHARS_PER_INV // 2:]
        out.append((s, ev[i].get("timestamp", ""), f, how, req, txt))
    return out


def extract(out_dir, skills, days, keep):
    invs = {s: [] for s in skills}
    for found in scan(functools.partial(_traced, skills), files(".claude/projects", time.time() - days * 86400)):
        for s, *inv in found:
            invs[s].append(inv)
    for s in skills:
        L = sorted(invs[s], key=lambda x: x[0], reverse=True)
        path = os.path.join(out_dir, f"{s}.txt")
        with open(path, "w") as fh:
            by_path = sum(x[2].startswith("Read(path)") for x in L)
            fh.write(f"# {s}: {len(L)} invocations in the last {days} days (newest first; {min(len(L), keep)} kept): "
                     f"{len(L) - by_path} Skill calls or slash commands, {by_path} Read(path)\n")
            lc = last_commit(s)
            if lc:
                after = [x for x in L if x[0] >= lc[0]]
                fh.write(f"# skill directory last committed {lc[0]} ({lc[1]}): {len(after)} invocations after it"
                         + (f" (#0-#{len(after) - 1}), {sum(x[2].startswith('Read(path)') for x in after)} of them Read(path)" if after else "")
                         + "\n")
            for c in copies(s):
                fh.write(f"# INDEPENDENT COPY (a real directory, not a link to the skill; it drifts, put it in the report): {c}\n")
            for k, (ts, f, how, req, txt) in enumerate(L[:keep]):
                fh.write(f"\n\n======== #{k} {ts} {f}\nINVOKED: {how}\nREQUEST: {req}\n{txt}\n")
        print(s, len(L), os.path.getsize(path), flush=True)


NOTE = re.compile(r"<(status|summary)>(.*?)</\1>", re.S)


def tool_calls(path):
    """([time, tool, whole input, result] per tool call, [(calls before it, time, who, text)] per message
    of the user or the model) of a Claude transcript or a Codex rollout; a forked subagent's own only."""
    calls, by_id, texts, own = [], {}, [], None
    with open(path, errors="ignore") as fh:
        raw = fh.read()
    for e in events(raw):
        p, ts = e.get("payload") or {}, e.get("timestamp", "")
        if e.get("type") == "session_meta" and own is None:  # rows below it are the parent's, as in rollout()
            own = p.get("subagent_history_start_ordinal") or 0
        if own and e.get("ordinal", own) < own:
            continue
        t = typed(e.get("message", {}).get("content")).strip() if e.get("type") == "user" else ""
        if t.startswith("<task-notification>"):
            texts.append((len(calls), ts, "user", "<task-notification> " + " | ".join(
                m.group(2).strip() for m in NOTE.finditer(t))))
        elif is_human(e):
            texts.append((len(calls), ts, "user", t))
        elif p.get("type") == "message" and p.get("role") in ("user", "assistant"):
            t = "\n".join(b.get("text", "") for b in p.get("content") or [] if isinstance(b, dict)).strip()
            if t:
                texts.append((len(calls), ts, "model" if p["role"] == "assistant" else "user", t))
        if e.get("type") == "assistant":
            for b in e.get("message", {}).get("content", []) or []:
                if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip():
                    texts.append((len(calls), ts, "model", b["text"].strip()))
                elif isinstance(b, dict) and b.get("type") == "tool_use":
                    inp = b.get("input") or {}
                    text = inp.get("command") if b.get("name") == "Bash" else json.dumps(inp, ensure_ascii=False)
                    by_id[b.get("id")] = len(calls)
                    calls.append([ts, b.get("name", ""), str(text), ""])
        elif e.get("type") == "user":
            for b in e.get("message", {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in by_id:
                    calls[by_id[b["tool_use_id"]]][3] = text_of([b], 10 ** 7)
        elif p.get("type") in ("custom_tool_call", "function_call"):
            by_id[p.get("call_id")] = len(calls)
            calls.append([ts, p.get("name", ""), str(p.get("input") or p.get("arguments") or ""), ""])
        elif p.get("type") in ("custom_tool_call_output", "function_call_output") and p.get("call_id") in by_id:
            out = p.get("output")
            calls[by_id[p["call_id"]]][3] = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
    return calls, texts


def got_skill(calls, texts, skill):
    """How many calls came before the session had the skill, None when it never did."""
    named = re.compile(rf"/{re.escape(skill)}/SKILL\.md")
    handed = re.compile(rf'"skill": "(?:[\w-]+:)?{re.escape(skill)}"')
    slash = re.compile(rf"<command-name>/(?:[\w-]+:)?{re.escape(skill)}</command-name>")
    at = [i for i, c in enumerate(calls) if named.search(c[2]) or c[1] == "Skill" and handed.search(c[2])][:1]
    at += [n for n, _, who, t in texts if who == "user" and slash.search(t)][:1]
    return min(at) if at else None


def show_user(path, texts, pat):
    """What the user typed, each message after the last ANSWERED characters of the model's text before it."""
    print(f"## {path}")
    before = ""
    for _, ts, who, t in texts:
        if who == "model":
            before = t
        elif not t.startswith("<task-notification>") and (pat is None or pat.search(t)):
            if before:
                print("[model] …" + before[-ANSWERED:] if len(before) > ANSWERED else "[model] " + before)
            print(f"[user] {ts}\n{t}\n")
            before = ""


def show_calls(args):
    def pattern(name):
        said = opt(args, name, "")
        return re.compile(said) if said else None

    def flag(name):
        return name in args and not args.remove(name)

    pat, in_result, after = pattern("--grep"), pattern("--grep-result"), opt(args, "--after", "")
    results = opt(args, "--results", 0)
    with_text, count, only_user = flag("--text"), flag("--count"), flag("--user")
    totals = [0, 0, 0]
    for path in args:
        calls, texts = tool_calls(path)
        start = got_skill(calls, texts, after) if after else 0
        if start is None:
            continue
        if only_user:
            show_user(path, [x for x in texts if x[0] >= start], pat)
            continue
        said = [x for x in texts if with_text and x[0] >= start and (pat is None or pat.search(x[3]))]
        hits = [(i, c) for i, c in enumerate(calls) if i >= start and (pat is None or pat.search(c[2]))
                and (in_result is None or in_result.search(c[3]))]
        if count:
            print(f"{len(hits)} of {len(calls) - start}  {path}")
            totals = [totals[0] + bool(hits), totals[1] + 1, totals[2] + len(hits)]
            continue
        print(f"## {path}")
        rows = sorted([(n, 0, ts, f"[{who}] {ts}\n{t}\n") for n, ts, who, t in said]
                      + [(i, 1, c[0], f"[{i}] {c[0]} {c[1]}\n{c[2]}\n" + (
                          "R: " + c[3][:results] + (f" …[+{len(c[3]) - results}]" if len(c[3]) > results else "") + "\n"
                          if results else "")) for i, c in hits], key=lambda r: r[:2])
        for r in rows:
            print(r[3])
        print(f"calls matched: {len(hits)} of {len(calls)}"
              + (f"; texts matched: {len(said)} of {len(texts)}" if with_text else ""))
    if count:
        print(f"files with a match: {totals[0]} of {totals[1]}; calls matched: {totals[2]}")


def main():
    args = sys.argv[1:]
    if args[:1] == ["--calls"] and len(args) > 1:
        return show_calls(args[1:])
    if args[:1] == ["--spent"] and len(args) == 4:
        return spent_between(*args[1:])
    if args[:1] == ["--cost"] and len(args) > 1:
        days = opt(args, "--days", 30)
        announce()
        return list_costs(args[1], days)
    listing = "--list" in args
    if listing:
        args.remove("--list")
    days = opt(args, "--days", 7 if listing else 60)
    keep = opt(args, "--keep", 60)
    if not args or (not listing and len(args) < 2):
        sys.exit(__doc__)
    if args[0].startswith("-"):  # a misspelt option once became a directory of that name
        sys.exit(f"{args[0]}: not an output directory (--calls comes first)")
    os.makedirs(args[0], exist_ok=True)
    announce()
    if listing:
        list_skills(args[0], days)
    else:
        extract(args[0], args[1:], days, keep)
        extract_codex(args[0], args[1:], time.time() - days * 86400)


if __name__ == "__main__":
    main()
