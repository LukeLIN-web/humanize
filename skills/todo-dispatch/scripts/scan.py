"""The start of every dispatcher round: what changed since the last round, which is all the round
has to act on. When nothing did, it prints one line starting 「无变化」 and the round ends there.

    python3 scan.py [<repo>] [--todo docs/todo.md] [--state <file>]     # a repo's dispatcher
    python3 scan.py --lead [<repo> ...] [--state <file>]                # the lead

The fleet config read is $HUMANIZE_FLEET_CONFIG, else ~/.humanize/fleet.yaml. A repo's
dispatcher scans its repo (default: the current checkout): the ledger, git, CI, the repo's cards and
their GPU queue. The lead scans the board-wide part: board hosts, Fable, GPUs, the GPU plan, and
each repo's dispatcher card (`<repo dir>-dispatcher`; repos default to `dispatch.repos` of the
fleet config). It writes nothing but its state file (default .humanize/dispatch-scan/state.json in
the repo, lead.json in the current checkout for the lead, in a directory that git-ignores itself).
git, gh and the board are only read. What it compares with the last round:

- the ledger in the work tree: open items with no claim that are new or edited, items done since
  (a queued item may be free now); an item whose work-tree line differs from HEAD is being edited
  and is held back until it is committed;
- (a dispatcher) the relay logs (`relay.<host>.log` of orchestrate's relay-watch.sh) that the
  ledger's open items name: SEND_FAILED (with the lines it did not send) and RELAY_END logged since
  the last round; a log with no line for RELAY_QUIET and no RELAY_END, once until it moves again,
  with the command its RELAY_START line gives to start it again;
- the default branch against origin (ls-remote), once its oldest unpushed commit is PUSH_AFTER old, an open
  PR waits or only origin moved, and listed again only once HEAD or origin moved;
  and the commits since last round that look like friction: a revert, someone else's merge of origin;
- the newest run of each CI workflow on the default branch, when it newly failed;
- the repo's cards (cwd in the repo, or named `<repo dir>-…`; not the lead's, scan_lead): appeared,
  gone while an open item is still claimed under its name or session, asking (a turn ending on 【等 user 定】), on a dialog, stalled, a turn ended; a person typing
  into one (one line per card), Stop hook feedback looping one, one stopped on a usage limit or a lost
  login; the lead: the same for each dispatcher card, one that is not on the board or stopped, any card
  hitting the Fable limit;
- (a dispatcher) the lead's card (lead_name), every round it is not on the board or stopped, with what
  reopens it: nobody above the lead would (2026-12-20 it answered 「Not logged in」 for 22 hours);
- of all those cards, the ones whose account is on hold (scan_on_hold), apart from the stopped ones and with
  no command to reopen them: once, and again on the first round of a day;
- its own card, first of all, when its session name is not the one the lead or the other cards look for,
  with the command that renames it (not with --state: that is someone having a look);
- what waits on the user, each thing once: a card when it starts asking, a row of the GPU plan's
  「待 user 拍板」 when it is new or edited; the first round of a day lists again every card still
  asking and every row, so the report's 等 user part is this output and nothing kept in mind; a
  round that lists other things ends with the count of the old ones it did not list, and that
  they stay out of the report;
- (the lead) cards still on Fable whose account's Fable week has reached FABLE_SWITCH (before the
  limit: a dispatcher's card, the lead's own included, cannot switch itself once it hits it);
- (a dispatcher) a card to open that runs /idea2todo, once the previous one
  (`<repo dir>-idea2todo-…`; a Codex card by the --name dispatch.py kept for it) stopped working and
  IDEA2TODO passed since it was opened (its run record says when); each round that wrote no new item
  into the ledger doubles that, up to IDEA2TODO_MAX, and a round that did, or a card opened with
  `--note` (the user's answer), sets it back;
- (a dispatcher) the repo's cards whose gpu_wait has been queued 5 hours (the 5-hour rule). Whose a
  GPU process, claim or gpu_wait is: the card of the session that started it, else, for one started
  over ssh (it carries no session), every card whose tool calls name its working directory;
- (a dispatcher) what the card's own turns show (see `turns`), each once per stretch: a card whose
  replies ask the person to choose, with no answer in between, three in a row (a reply that carries
  【等 user 定】 once, when the board shows the card working because a watch is armed); a card woken
  only by watches that ran out and the like, three times or more, for 2 hours and again at 5 hours
  (空等), with no GPU process, claim or queued gpu_wait of its own (one that has them is running a
  job or queued, which the line above covers);
- (the lead) per GPU host: free cards, gpu_wait claims (one per holder, its cards as spans) and the
  queue; any gpu_wait queued
  an hour on one host while another host has idle cards, once until it stops being so (a launcher
  that waits on one card type only leaves the other type idle); the rows of the GPU plan's 「接下来」
  whose time came; on the first round of a day, what to clear out of the plan (plan_chores); the command that
  renews the deferrals that ran out (gpu_decide.py block);
- todo-dispatch's SKILL.md, and for the lead gpu-priority's, edited since (scan_skills: the lines that changed
  at once, and RELOAD_AFTER later the call that loads the new body); the first round of a local day.
"""
import argparse
import datetime as dt
import difflib
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import dispatch
import gpu_decide
import gpu_queue

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "gpu-priority", "scripts"))
import board_gpus  # noqa: E402  its free_cards is what a free card is (no job, no claim; MPS daemons are no job)
DISPATCH = f"python3 {os.path.join(HERE, 'dispatch.py')}"
SKILLS = {"todo-dispatch": os.path.join(HERE, "..", "SKILL.md"),
          "gpu-priority": os.path.join(HERE, "..", "..", "gpu-priority", "SKILL.md")}
ITEM = re.compile(r"^(\s*)- \[([ xX])\] (?:\[认领 ([^\]\n]*)\] )?(.*)$")
FRICTION = re.compile(r"^(退回|revert)|误带|冲突取|并入 origin", re.I)  # 退回 and revert only as the subject's verb (git's own reverts start "Revert"): elsewhere they are words of the project
PUSH_AFTER = 3600  # how long a commit may wait for the ones after it to go in the same push (user 2026-12-29)
CI_FAILED = {"failure", "timed_out", "startup_failure"}
NEED = re.compile(r"--(?:need-gb|num-gpus) \S+")
# a time in a row of the plan's 「接下来」; one whose clause says 已 (已放、已提醒) is a past fact
CLOCK = re.compile(r"(?:(\d{1,2})-(\d{1,2}) )?\b([01]?\d|2[0-3]):([0-5]\d)\b(?![^，。；\n]*已)")
STILL = 5 * 3600  # a card queued this long for GPUs is wrapped up and closed (the 5-hour rule)
ELSEWHERE = 3600  # a gpu_wait queued this long while another host has idle cards is listed once
IDLE = 2 * 3600  # a card woken with nothing new this long, with no GPU work of its own, is listed (空等)
FABLE_SWITCH = 95  # percent of an account's Fable week at which its Fable cards go to Opus (user 2026-12-22)
ON_HOLD_DO = "不会自己恢复，连它停在哪一步写进【等 user 定】问怎么办，答复前不重开、不关"  # the user has not ruled yet (2027-01-02)
RELOAD_AFTER = 3600  # a Skill call soon after an edit can still return the old body (2027-01-02: two calls did)
IDEA2TODO = 2 * 3600  # from one card that runs /idea2todo to a repo's next; doubled, up to the cap, by each round that added
IDEA2TODO_MAX = 8 * 3600  # no item to the ledger, back to the first once one did or the user answered (user 2026-12-25)
PLAN_CHORES = ("user 裁定", "主机约束", "常驻服务", "接下来", "没排的", "待 user 拍板")  # sections the lead clears once a day
PLAN_AGES = PLAN_CHORES[3:]  # those whose rows should not get old: the first three hold what stays true
STALE_ROW = 7 * 86400
REWRITE = 0.4  # an item under a new title this alike to one the same commit took out is that item, reworded
RELAY_QUIET = 20 * 60  # relay-watch.sh logs a line after every ten-minute run of its watch: this long with none, it died or hangs
RELAY_LOG = re.compile(r"(?<![\w.~/$}-])[~/][^\s`'\"，。；、（）()「」【】《》]*/relay\.[\w.-]+\.log")  # an absolute path
RELAY_MARK = re.compile(r"^\d{4}-\d\d-\d\dT\S+ (RELAY_START|RELAY_END|SEND_FAILED|watch rc=)")
AGAIN = 3  # replies in a row (or wakes in a row) before an unmarked ask (or 空等) counts as repeated
ASK_MARK = "【等 user 定】"
# A sentence that asks the person to choose. Words like 你选 also report a choice already made
# (你选了、照你选的), so those forms are left out, and NOT_ASKING drops a sentence that says nothing is
# asked; a report may still ask in passing, which is why an unmarked ask counts only AGAIN in a row.
ASKING = re.compile(
    r"your call|up to you|(?:choice|decision) (?:is|stays) (?:still )?(?:yours|open|with you)|still with you"
    r"|choice for you|(?:waiting (?:on|for)|need) your (?:call|decision)|(?:do|would) you (?:want|like|prefer)"
    r"|should I\b|want me to|tell me (?:to|whether|which|if)|let me know (?:whether|which|if)"
    r"|(?<![照按依])你(?:来)?(?:定|选|决定)(?![了的过])|由 ?(?:你|user) ?(?:来)?(?:定|选|拍板|决定)"
    r"|等 ?(?:你|user) ?(?:定|选|拍板|回|答|决定)|请 ?(?:你|user) ?(?:定|选|拍板)|(?:要|请|等)你拍板|要不要[^。\n]*[？?]",
    re.I)
NOT_ASKING = re.compile(r"没有[^。\n]{0,8}(?:你|user)|不用你|无需你|不必你|不需要(?:你)?拍板|nothing[^.\n]{0,20}for you"
                        r"|no (?:decision|choice|question)", re.I)
SENTENCE = re.compile(r"[^。！？!?\n]+?(?:[。！？!?]|\.(?=\s|$)|$)", re.M)
# A background task's notice that brings nothing new: a watch that ran out or saw no sign of life,
# or orchestrate's watch-job.py reporting on its own (re)arming. A finished task or a watched line
# is news, and so is 「Goal check-in: background work still running」 (work of the card's own runs).
NOTHING_NEW = re.compile(r"EXPIRED|expired after|no events delivered|STALL|no sign of life|CHECK on first arm"
                         r"|NOT IN --log")
SESSION_SAID = re.compile(r"Another Claude session sent a message")


def git(*args: str, check: bool = True) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True, timeout=120)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def run(*cmd: str) -> subprocess.CompletedProcess:
    """A network read (ls-remote, gh) that fails as a return code, never as an exception."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def short(text: str, n: int = 70) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1] + "…"


def digest(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def ledger(text: str) -> dict[str, dict]:
    """The ledger's items by title: line number, state (' ', 'x' or the claim), whether it has
    sub-items, and its text (the line and the more-indented non-item lines under it)."""
    lines = text.splitlines()
    items: dict[str, dict] = {}
    rows = [(i, m) for i, line in enumerate(lines) if (m := ITEM.match(line))]
    for k, (i, m) in enumerate(rows):
        indent = len(m[1])
        body = [lines[i]]
        for line in lines[i + 1:]:
            if ITEM.match(line) or not line.strip() or len(line) - len(line.lstrip()) <= indent:
                break
            body.append(line)
        nxt = rows[k + 1][1] if k + 1 < len(rows) else None
        bold = re.search(r"\*\*(.+?)\*\*", m[4])
        title = (bold[1] if bold else m[4]).replace("`", "").strip()
        key, n = title, 2
        while key in items:  # the same title twice keeps both
            key, n = f"{title} #{n}", n + 1
        items[key] = {"line": i + 1, "state": "x" if m[2] in "xX" else (m[3] or " "),
                      "parent": bool(nxt and len(nxt[1]) > indent), "text": "\n".join(body)}
    return items


def scan_todo(path: str, last: dict, out: list[str], keep: dict) -> str:
    with open(path, encoding="utf-8") as f:
        now = ledger(f.read())
    head = ledger(git("show", f"HEAD:{path}", check=False))
    seen = last.get("open", {})
    opened, editing = [], []
    keep["open"] = {}
    for title, it in now.items():
        if it["state"] != " " or it["parent"]:
            continue
        if head.get(title, {}).get("text") != it["text"]:
            editing.append(f'L{it["line"]} {short(title)}')
            if title in seen:
                keep["open"][title] = seen[title]  # reported once it is committed
            continue
        keep["open"][title] = digest(it["text"])
        if seen.get(title) != keep["open"][title]:
            opened.append(f'L{it["line"]} {short(title)}{"" if title not in seen else "（改过）"}')
    was = last.get("state", {})
    done = [short(t) for t, it in now.items() if it["state"] == "x" and was.get(t, "x") != "x"]
    keep["state"] = {t: it["state"] for t, it in now.items()}
    if "state" in last and opened:
        out.append("todo 新的或改过的未认领条目：" + "；".join(opened))
    elif opened:
        out.append(f"todo 未认领 {len(opened)} 条（第一次扫描，全部分类）：" + "；".join(opened))
    if done:
        out.append("todo 做完了（排在它后面的条目看能不能派了）：" + "；".join(done))
    return f"未认领 {len(keep['open'])} 条" + (f"（有人在改、没提交，跳过：{'；'.join(editing)}）" if editing else "")


def github_repo() -> str | None:
    """owner/name of origin, or None when it is not on GitHub."""
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", git("remote", "get-url", "origin").strip())
    return m[1] if m else None


def push_wait(branch: str, base: str) -> int:
    """Minutes the unpushed commits still wait for company, 0 when the push is due. A push that failed stays due:
    its commits only get older."""
    times = git("log", "--format=%ct", f"{base}..HEAD").split()
    left = PUSH_AFTER - (time.time() - min(map(int, times))) if times else 0
    if left <= 0:
        return 0
    repo = github_repo()
    if repo and run("gh", "pr", "list", "-R", repo, "-B", branch, "--search", "draft:false", "--json", "number",
                    "-q", ".[].number").stdout.strip():
        return 0  # its merge waits for what is here
    return -int(-left // 60)


def scan_git(branch: str, last: dict, out: list[str], keep: dict, notes: list[str]) -> str:
    keep["head"] = head = git("rev-parse", "HEAD").strip()
    r = run("git", "ls-remote", "origin", f"refs/heads/{branch}")
    origin = r.stdout.split()[0] if r.returncode == 0 and r.stdout.split() else f"origin/{branch}"
    if r.returncode:
        notes.append(f"origin 没读到（{short(r.stderr, 50)}），按上次 fetch 的 origin/{branch} 比")
    if subprocess.run(["git", "cat-file", "-e", f"{origin}^{{commit}}"], capture_output=True).returncode == 0:
        ahead = int(git("rev-list", "--count", f"{origin}..HEAD"))
        behind = int(git("rev-list", "--count", f"HEAD..{origin}"))
        sync, base = f"比 origin 多 {ahead}、少 {behind}" if ahead or behind else "", origin
    else:
        sync, base = "origin 有本地还没有的提交", f"origin/{branch}"
    wait = push_wait(branch, base) if sync else 0
    keep["sync"] = None if wait else [head, origin]
    if wait:
        notes.append(f"{branch} {sync}，{wait} 分钟后再推")
    elif sync and last.get("sync") != keep["sync"]:
        out.append(f"推送：{branch} {sync}，跑第 5 步")
    elif sync:
        notes.append(f"{branch} {sync}，同上一轮：上一轮推送没成，照它的退出码办")
    prev = last.get("head")
    if prev and prev != head and subprocess.run(["git", "merge-base", "--is-ancestor", prev, head],
                                                capture_output=True).returncode == 0:
        hits = [f"{sha} {short(subject, 60)}" for sha, subject in
                (line.split("\t", 1) for line in git("log", "--format=%h\t%s", f"{prev}..{head}").splitlines())
                if FRICTION.search(subject) and subject != f"并入 origin/{branch}"]
        if hits:
            out.append("摩擦提交：" + "；".join(hits))
    elif prev and prev != head:
        out.append(f"HEAD 不再包含上一轮的 {prev[:7]}（历史被改写？）")
    return "" if sync else f"{branch} 与 origin 一致"


def scan_ci(branch: str, last: dict, out: list[str], keep: dict, notes: list[str]) -> None:
    repo = github_repo()
    keep["ci_reported"] = reported = last.get("ci_reported", [])
    if not repo:
        return
    r = run("gh", "run", "list", "-R", repo, "-b", branch, "-L", "20", "--json",
            "databaseId,name,status,conclusion,headSha,createdAt")
    if r.returncode:
        notes.append(f"CI 没读到（{short(r.stderr, 60)}）")
        return
    newest: dict[str, dict] = {}
    for job in json.loads(r.stdout):
        if job["status"] == "completed":
            newest.setdefault(job["name"], job)
    red = [x for x in newest.values() if x["conclusion"] in CI_FAILED and x["databaseId"] not in reported]
    for x in red:
        out.append(f'CI 红：{x["name"]} {x["createdAt"][5:16]} {x["headSha"][:7]}（run {x["databaseId"]}）')
    keep["ci_reported"] = (reported + [x["databaseId"] for x in red])[-50:]


def card_class(w: dict) -> str:
    """What a card is doing, as far as the dispatcher acts on it; 'working' carries no detail,
    so a busy card's changing reason never reads as news."""
    reason = w.get("triage_reason") or ""
    if w.get("status") == "waiting":
        return f"等对话框：{w.get('waiting_for') or ''}"
    if w.get("triage") == "asking" or reason.startswith("在问"):
        return f"在问：{reason.removeprefix('在问：')}"
    if w.get("triage") == "stalled":
        return f"停住：{reason}"
    if w.get("triage") in ("completed", "closeable"):
        return f"一轮结束：{reason}"
    return "working"


def scan_hosts(snap: dict, last: dict, out: list[str], keep: dict) -> set[str]:
    """Board hosts that stopped answering since the last round; returns the ones down now."""
    down = {p["host"] for p in snap.get("peers", []) if not p.get("online") or p.get("stale")}
    keep["down"] = sorted(down)
    for h in sorted(down - set(last.get("down", []))):
        out.append(f"board 主机 {h} 不应答（它的卡看不到）")
    return down


def in_repo(top: str):
    """A repo's cards: cwd in the repo or named `<repo dir>-…`; not this session's, not the lead's."""
    me = dispatch.session_id()
    base = os.path.basename(top) + "-"

    def pick(w: dict) -> bool:
        name = w.get("name") or ""
        return w.get("session_id") != me and not re.search("-lead(-|$)", name) and (
            os.path.realpath(w.get("cwd") or "/").startswith(top) or name.startswith(base))
    return pick


def scan_cards(snap: dict, pick, down: set[str], last: dict, out: list[str], keep: dict, again: bool) -> dict:
    """The cards `pick` takes: appeared, gone with an open item of the ledger still claimed (most of the
    others the dispatcher closed itself), or now doing something the dispatcher acts on; with
    `again` (the day's first round) also the ones still asking the user what they asked before."""
    prev = last.get("cards", {})
    keep["cards"] = cards = {}
    for w in snap["windows"]:
        if w.get("hidden") or not pick(w):
            continue
        cls, p = card_class(w), prev.get(w["key"])
        # the board's page fills {idle} with a running clock; the class keeps it as is, or every round is news
        said = re.sub(r"，空闲 \{idle\}|空闲 \{idle\}。?", "", cls)
        name = w.get("name") or w["key"]
        cards[w["key"]] = {"name": name, "host": w.get("host"), "class": cls,
                           "platform": w.get("platform"), "session_id": w.get("session_id")}
        if not p:
            if "cards" in last:
                out.append(f"卡 新出现：{name}（{w.get('host')}）{'' if cls == 'working' else short(said, 90)}")
        elif cls != p["class"] and cls != "working":
            out.append(f"卡 {name}：{short(said, 110)}")
        elif cls.startswith(("在问", "等对话框")):
            if again:
                out.append(f"卡 {name}：{short(said, 110)}（以前列过、还没答，今天重列一次）")
            else:
                keep["old_asks"] = keep.get("old_asks", 0) + 1
    gone = [p for key, p in prev.items() if key not in cards and p.get("host") not in down]
    claims = lambda p: dispatch.open_claims({**p, "cwd": "."})
    held = {item for p in cards.values() for item in claims(p)} if gone else set()  # by a card open again, or the next hmz run
    for p in gone:
        if left := [item for item in claims(p) if item not in held]:
            out.append(f"卡 不见了，留着认领：{p['name']}（{p.get('host')}）：{'；'.join(left)}")
    return cards


def scan_relays(path: str, last: dict, out: list[str], keep: dict, now: float) -> None:
    """The relay logs that the ledger's open items name (orchestrate「长 GPU 作业」step 5 hands a
    long job to the dispatcher through one): what each logged since the last round, and one gone quiet."""
    with open(path, encoding="utf-8") as f:
        items = ledger(f.read())
    was = last.get("relays", {})
    keep["relays"] = {}
    for title, it in items.items():
        for log in RELAY_LOG.findall(it["text"]) if it["state"] != "x" else []:
            if log in keep["relays"]:
                continue
            off, quiet, *unread = was.get(log, [None, False])
            try:
                with open(os.path.expanduser(log), "rb") as f:
                    data = f.read()
                age = now - os.path.getmtime(os.path.expanduser(log))
            except OSError:
                if not unread:
                    out.append(f"接力日志读不到（{short(title)}）：{log}，路径写错或这台读不到，照它 issue 里的交接核")
                keep["relays"][log] = [off, quiet, True]
                continue
            lines = data.decode(errors="replace").split("\n")
            marks = [(i, m[1]) for i, ln in enumerate(lines) if (m := RELAY_MARK.match(ln))]
            if off is None:  # the first round that reads it: what earlier relays in this directory logged is not news
                first = max((i for i, m in marks if m == "RELAY_START"), default=0)
            else:
                first = data[:off].count(b"\n") if len(data) >= off else 0
            for k, (i, mark) in enumerate(marks):
                if i < first:
                    continue
                if mark == "SEND_FAILED":
                    sent_from = next((j for j, m in reversed(marks[:k]) if m == "watch rc="), -1) + 1
                    out.append(f"接力没发出去（{short(title)}）：这几行照收到了办：" + " ／ ".join(lines[sent_from:i])[:600]
                               + f"（全文：{log} 第 {sent_from + 1}–{i} 行）")
                elif mark == "RELAY_END" and lines[i].endswith("stopped by TERM"):
                    if "RELAY_START" in [m for _, m in marks[k + 1:]]:
                        continue  # stopped to be started again
                    out.append(f"接力被停掉（{short(title)}）：{log} 记了 {lines[i]}，不是作业的信号，不开卡。"
                               "认领的卡或交接写了是自己停的就不用管；没人认的（外部清场、关机），"
                               "照日志里最后一行 RELAY_START 的 restart: 后面那条命令在原机重起")
                elif mark == "RELAY_END":
                    out.append(f"接力结束（{short(title)}）：{lines[i]}。交接写的信号到了，照交接开卡；"
                               "接力发来的那条和这行是同一次结束，只开一张卡")
            ends = [m for _, m in marks if m in ("RELAY_START", "RELAY_END")]
            stopped = age > RELAY_QUIET and ends[-1:] != ["RELAY_END"]
            if stopped and not quiet:
                start = next((lines[i] for i, m in reversed(marks) if m == "RELAY_START"), "")
                again = start.split(" restart: ", 1)[1] if " restart: " in start else "交接里起接力的那条命令"
                host = os.path.basename(log)[len("relay."):-len(".log")]
                out.append(f"接力停了（{short(title)}）：{log} {age / 60:.0f} 分钟没有新行、也没有 RELAY_END。"
                           f"在 {host} 上先 `cd {os.path.dirname(log)}; pgrep -g \"$(cat relay.pgid)\" -f relay-watch.sh >/dev/null"
                           " && kill -TERM -- -$(cat relay.pgid)`（挂住没死的也停掉，免得两个接力共用一个 --state；"
                           f"组里已没有 relay-watch.sh 就不杀，那个组号可能已经给了别的进程），再起：{again}；"
                           "起完看日志末尾多了一行 RELAY_START，没多就是没起来")
            keep["relays"][log] = [len(data), stopped]


def added_items(todo: str, since: float) -> list[str]:
    """The titles of the open items that the commits since `since` whose message names idea2todo put into
    the ledger. An item moved, claimed or reworded (REWRITE) is not new."""
    new = []
    for commit in git("log", "--no-merges", "-i", "--grep=idea2todo", f"--since={int(since)}", "--format=%H", "--", todo).split():
        was, now = (ledger(git("show", f"{c}:{todo}", check=False)) for c in (commit + "^", commit))
        gone = [it["text"][:400] for title, it in was.items() if title not in now]
        for title, it in now.items():
            if title in was or it["state"] == "x":
                continue
            alike = {t: difflib.SequenceMatcher(None, t, it["text"][:400], autojunk=False).ratio() for t in gone}
            if alike and max(alike.values()) >= REWRITE:
                gone.remove(max(alike, key=alike.get))
            else:
                new.append(title)
    return new


def scan_idea2todo(cards: dict, top: str, todo: str, last: dict, out: list[str], keep: dict, now: float) -> None:
    """When a card named `<repo dir>-idea2todo-…` is due to run /idea2todo on the repo: IDEA2TODO after the
    last one was opened, longer when that round added nothing (see IDEA2TODO_MAX). `idea2todo` is when this
    line was last printed, `idea2todo_gap` the wait that led up to it. While the last card is still working
    it waits for it. Never due for a repo in the fleet config's `dispatch.no_idea2todo` (path: why it is paused)."""
    keep["idea2todo"], keep["idea2todo_gap"] = last.get("idea2todo", 0), last.get("idea2todo_gap", IDEA2TODO)
    if top in (dispatch.FLEET.get("dispatch", {}).get("no_idea2todo") or {}):
        return
    name = os.path.basename(top) + "-idea2todo-"
    mine = [c for c in cards.values() if c["name"].startswith(name)]
    if now - keep["idea2todo"] < IDEA2TODO or any(c["class"] == "working" for c in mine):
        return
    gap, why = IDEA2TODO, ""
    if records := sorted(glob.glob(os.path.join(glob.escape(top), ".humanize", "runs", f"*-{glob.escape(name)}*"))):
        began = dispatch.runs.events(records[-1])[0]
        opened = dt.datetime.fromisoformat(began["at"].replace("Z", "+00:00")).timestamp()
        if not added_items(todo, opened):
            answered = dispatch.IDEA2TODO_PROMPT.replace("{note}", "").rpartition("{host}")[2] not in began["task"]
            gap = min(2 * (IDEA2TODO if answered else keep["idea2todo_gap"]), IDEA2TODO_MAX)
            why = f"上一轮没给台账加新条目，隔了 {gap // 3600} 小时；"
        if now - opened < gap:
            return
    keep["idea2todo"], keep["idea2todo_gap"] = now, gap
    out.append(f"idea2todo 到点：{why}`{DISPATCH} idea2todo {top}`，user 答过上一张的问题才加 `--note <原话和时间>`"
               + (f"（上一张还在：{'、'.join(c['name'] for c in mine)}，先照「idea2todo 定时一张」关掉）" if mine else ""))


def lead_name() -> str | None:
    """The lead's session name: `<dir of the first of dispatch.repos>-lead`, the repo its card works in; None
    in a fleet that lists no repos, which has no lead."""
    repos = dispatch.FLEET.get("dispatch", {}).get("repos")
    return os.path.basename(repos[0].rstrip("/")) + "-lead" if repos else None


def scan_name(snap: dict, want: str | None, out: list[str]) -> None:
    """This session's own card under another name than `want` (the lead's may go on: `…-lead-<what>`)."""
    sid = dispatch.session_id()
    own = next((w for w in snap["windows"] if sid and w.get("session_id") == sid), None)
    if own and want and not re.fullmatch(re.escape(want) + ("(-.*)?" if want == lead_name() else ""), own.get("name") or ""):
        out.insert(0, f"会话名不对：你这张卡（{own['key']}）叫 {own.get('name') or '（没有名）'}，该叫 {want}："
                      f"跑 `{DISPATCH} rename {own['key']} {want}`")


def is_lead(w: dict) -> bool:
    name = lead_name()
    return bool(name and re.fullmatch(re.escape(name) + "(-.*)?", w.get("name") or ""))


def on_hold(w: dict) -> str | None:
    return dispatch.notice(w.get("current_task"), dispatch.ON_HOLD)


def scan_on_hold(snap: dict, pick, last: dict, out: list[str], keep: dict, again: bool) -> None:
    """The cards `pick` takes whose last words are that their account is on hold, once each; with `again` (the day's
    first round) every one."""
    held = {w["key"]: w for w in snap["windows"] if not w.get("hidden") and pick(w) and on_hold(w)}
    keep["on_hold"] = sorted(held)
    out.extend(f"账号被停用：{w.get('name') or key}（{w.get('host')}）「{short(on_hold(w), 60)}」：{ON_HOLD_DO}"
               for key, w in held.items() if again or key not in last.get("on_hold", []))


def scan_lead(snap: dict, down: set[str], last: dict, out: list[str], keep: dict) -> None:
    """A dispatcher's view of the lead's card: every round it is gone (unless its host stopped
    answering) or stopped on a notice, with the command that reopens it. A lead under a longer name
    (`…-lead-<what>`, opened while the old card still held the name) counts as the lead."""
    name = lead_name()
    if not name:
        return
    cards = [w for w in snap["windows"] if is_lead(w)]
    keep["lead"] = str(cards[0].get("host")) if cards else last.get("lead")
    if any(on_hold(w) or not dispatch.notice(w.get("current_task")) for w in cards) or not cards and keep["lead"] in down:
        return
    top, w = dispatch.FLEET["dispatch"]["repos"][0], cards[0] if cards else None
    out.append((f"主派单员停了：{w['name']}（{w['key']}）「{short(w['current_task'], 60)}」" if w else f"主派单员停了：{name} 不在 board 上")
               + "。你当轮换账号重开，不问 user："
               + (f"先 `{DISPATCH} tl {w['key']} 60 1500` 抄出它停着时收到、没处理的话，再 " if w else "")
               + f"`{DISPATCH} auto {top} <派单文件> --name {name} --autocompact 180000`（"
               + ("它跳过停着那张的账号、关掉那张；" if w else "") + "别的派单员已经重开就拒开，那就不用再做）。派单单段："
               f"「我是 <你的会话名>（<主机>），派单员。你是主派单员 {name}，接着停了的上一张干：用 Skill 调 humanize:todo-dispatch "
               "整篇读完，照「主派单员」那层做，再用 Skill 调 humanize:gpu-priority 读一次。起手：CronCreate 每 30 分钟、"
               "prompt `todo lead`、recurring，不起 wake.py。然后跑第一轮。<上一张没处理的话，连谁发的>」")


def scan_dispatchers(snap: dict, tops: list[str], down: set[str], last: dict, out: list[str], keep: dict,
                     again: bool) -> str:
    """The lead's view of each repo's dispatcher card: what scan_cards reports, and, every round until
    it is reopened, one not on the board (unless its host stopped answering) or stopped on a notice."""
    want = {os.path.basename(t) + "-dispatcher": t for t in tops}
    cards = scan_cards(snap, lambda w: w.get("name") in want, down, last, out, keep, again)
    there = {c["name"] for c in cards.values()}
    hidden = {p["name"] for p in last.get("cards", {}).values() if p.get("host") in down}
    for name, top in want.items():
        if name not in there | hidden:
            out.append(f"派单员不在：{name}（{top}）：照「主派单员」第 1 步开一张")
    for w in snap["windows"]:
        if w["key"] in cards and not on_hold(w) and (why := dispatch.notice(w.get("current_task"))):
            out.append(f"派单员停了：{w['name']}（{w['key']}）「{short(why, 60)}」：照「主派单员」第 1 步换账号重开")
    return f"派单员 {len(there)}/{len(want)} 张"


def scan_timelines(snap: dict, since_iso: str, outs: dict[str, list[str]], out: list[str], skip=None) -> dict:
    """What reached each card's timeline since the last round. For a card of `outs` (key -> the
    lines it goes to): stopping on a usage limit or a lost login, Stop hook loops and what a person typed;
    with `outs` empty (the lead), a card hitting the Fable limit that `skip` (a dispatcher's repo) does not take.
    Returns the timelines of the cards of `outs`, key -> events, oldest first."""
    me = dispatch.session_id()

    def timeline(w: dict) -> tuple[dict, list]:
        try:
            # A card that vanished between the snapshot and this call answers
            # with an error body that has no "events": treat it like no timeline.
            return w, dispatch.call("GET", f"/api/windows/{w['key']}/timeline").get("events", [])
        except OSError:
            return w, []

    with ThreadPoolExecutor(8) as pool:
        lines = list(pool.map(timeline, [w for w in snap["windows"] if w.get("session_id") != me
                                         and (outs and w["key"] in outs or not outs and not (skip and skip(w)))]))
    for w, events in lines:
        name, mine = w.get("name") or w["key"], outs.get(w["key"])
        fresh = sorted((e for e in events if since_iso and (e.get("ts") or "") > since_iso), key=lambda e: e["ts"])
        # only what the card itself wrote: one that reads another card's notice has not stopped
        hit = next((why for e in reversed(fresh) if e.get("kind") == "assistant_text"
                    and (why := dispatch.notice(e.get("text")))), None)
        # a Codex card stopping on its limit writes nothing to its timeline: the notice is its last_error
        # (2026-12-21: two cards sat stopped mid-run, unlisted, until the user noticed)
        changed = dt.datetime.fromtimestamp((w.get("updated_at") or 0) / 1000, dt.timezone.utc)
        if not hit and since_iso and changed.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z" > since_iso:
            hit = dispatch.notice(w.get("last_error"))
        if hit and not dispatch.notice(hit, dispatch.ON_HOLD) and (mine is not None or not outs and "fable limit" in hit.lower()):
            out.append(f"卡 撞限：{name}（{w.get('host')}）「{short(hit, 60)}」")
        if mine is None:
            continue
        spins = sum(1 for e in fresh if e.get("kind") == "user_text" and (e.get("text") or "").startswith("Stop hook"))
        if spins >= 3:
            mine.append(f"卡 空转：{name} 上一轮以来被 Stop hook 打回 {spins} 次")
        typed = [e for e in fresh if dispatch.person_typed(e)]
        if typed:
            mine.append(f"卡 {name} 收到 user 输入 {len(typed)} 条，最近一条（{typed[-1]['ts'][11:16]} UTC）："
                        f"「{short(typed[-1]['text'], 80)}」")
    return {w["key"]: sorted(events, key=lambda e: e.get("ts") or "") for w, events in lines if outs}


def started_by(e: dict) -> str | None:
    """What a timeline line that starts a turn says about the turn: 'input' (a person typed it, or
    another session sent it), 'idle' (nothing new: NOTHING_NEW, or a timer's prompt) or 'news' (a
    finished task, a watched line); None for a line that starts nothing (a compaction's summary, a
    skill's body, a system reminder)."""
    text = (e.get("text") or "").lstrip()
    if text.startswith("Stop hook"):
        return "idle"
    if SESSION_SAID.match(text) or not (e.get("extra") or {}).get("meta") and not text.startswith("<task-notification"):
        return "input"
    if text.startswith(("This session is being continued", "<system-reminder>", "Base directory for this skill",
                        "(Re-invocation")):
        return None
    if text.startswith(("后台任务", "<task-notification", "Goal check-in: background")):
        return "idle" if NOTHING_NEW.search(text) else "news"
    return "idle"


def turns(events: list[dict]) -> list[dict]:
    """A card's turns, oldest first: when each started, by what (`started_by`; 'input' when anyone
    typed into it mid-turn too) and the last thing it said."""
    out: list[dict] = []
    prev = ""
    for e in events:
        kind = e.get("kind")
        if kind == "user_text" and (by := started_by(e)):
            if not out or prev == "assistant_text":
                out.append({"ts": e.get("ts") or "", "by": by, "said": ""})
            elif by == "input":
                out[-1]["by"] = "input"
            prev = kind
        elif kind == "assistant_text" and out and (e.get("text") or "").strip():
            out[-1]["said"] = e["text"]
            prev = kind
        elif kind in ("tool_use", "tool_result"):
            prev = kind
    return out


def asked(text: str) -> tuple[str, bool]:
    """What `text` asks the person, and whether it says so with ASK_MARK: its line that starts with
    the mark (as the board reads it; the line above, when the mark stands alone), else its first
    sentence that asks (ASKING); ("", False) when none."""
    above = ""
    for line in text.splitlines():
        line = line.strip().lstrip("*#>- ").strip()
        if line.startswith(ASK_MARK):
            return line[len(ASK_MARK):].strip(" ：:*") or above or ASK_MARK, True
        above = line or above
    return next((s.strip() for s in SENTENCE.findall(text) if ASKING.search(s) and not NOT_ASKING.search(s)), ""), False


def epoch(ts: str) -> float:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def gpu_owners(snap: dict, events: dict[str, list]):
    """Which of the cards of `events` (key -> timeline) a GPU process, claim or gpu_wait is for: the
    board's answer (the card of the session that started it), else, for one started over ssh, which
    carries no session, every card whose tool calls named its working directory by the time it
    started (a launch comes before what it starts; a card looking into someone else's job names it
    after). A directory less than four deep (a home, /tmp) or a card's own checkout names no one."""
    checkouts = {os.path.realpath(w.get("cwd") or "/") for w in snap["windows"]}
    calls = {k: [(epoch(e["ts"]), json.dumps(e.get("extra") or {}, ensure_ascii=False) + (e.get("text") or ""))
                 for e in evs if e.get("kind") == "tool_use"] for k, evs in events.items()}
    first: dict[str, dict[str, float]] = {}  # cwd -> card -> when its tool calls first named it

    def owners(p: dict) -> set[str]:
        if p.get("card"):
            return {p["card"]} & calls.keys()
        cwd = (p.get("cwd") or "").rstrip("/")
        if cwd.count("/") < 4 or cwd in checkouts:
            return set()
        if cwd not in first:
            named = re.compile(re.escape(cwd) + r"(?![\w.-])")
            first[cwd] = {k: t for k, cs in calls.items()
                          if (t := next((t for t, text in cs if named.search(text)), None)) is not None}
        return {k for k, t in first[cwd].items() if t <= (p.get("started_at") or float("inf")) + 60}
    return owners


def scan_turns(snap: dict, cards: dict, events: dict, owners, last: dict, out: list[str], keep: dict,
               now: float, again: bool) -> None:
    """Per card of the repo, what its turns show, each once per stretch: replies that ask the person
    with no answer since (AGAIN in a row, or one with ASK_MARK the board hides behind an armed
    watch); turns woken with nothing new, AGAIN or more in a row, IDLE and then STILL long, on a card
    with no GPU process, claim or gpu_wait of its own (空等). `again` (the day's first round) lists
    a card still asking again."""
    gpu = {k for h in snap.get("gpus", []) for p in [*(p for c in h["cards"] for p in c["procs"]),
                                                     *h["claims"], *h["waiting"]] for k in owners(p)}
    prev = last.get("turns", {})
    keep["turns"] = state = {}
    for key, evs in events.items():
        card, p, s = cards[key], prev.get(key, {}), {}
        ts = turns(evs)
        k = next((i for i in range(len(ts) - 1, -1, -1) if ts[i]["by"] == "input"), 0)
        asks = []
        for t in reversed(ts[k:]):
            q = asked(t["said"])
            if not q[0]:
                break
            asks.append(q)
        if asks and not card["class"].startswith(("在问", "等对话框")) and (asks[0][1] or len(asks) >= AGAIN):
            # once per stretch with no answer, and per question when it carries the mark
            s["ask"] = ts[k]["ts"] + ("|" + digest(asks[0][0]) if asks[0][1] else "")
            why = ("带【等 user 定】，挂着监视器、board 显示在跑" if asks[0][1]
                   else f"没带【等 user 定】，连着 {len(asks)} 次回话都在问、没人答")
            line = f"卡 {card['name']} 在问 user（{why}）：「{short(asks[0][0], 110)}」"
            if p.get("ask") != s["ask"]:
                out.append(line)
            elif again:
                out.append(line + "（以前列过、还没答，今天重列一次）")
            else:
                keep["old_asks"] = keep.get("old_asks", 0) + 1
        j = len(ts)
        while j and ts[j - 1]["by"] == "idle":
            j -= 1
        run = ts[j:]
        if len(run) >= AGAIN and key not in gpu and (hours := now - epoch(run[0]["ts"])) >= IDLE:
            s["idle"] = [run[0]["ts"], STILL if hours >= STILL else IDLE]
            if s["idle"][1] > (p["idle"][1] if p.get("idle", [""])[0] == s["idle"][0] else 0):
                said = next((t["said"] for t in reversed(run) if t["said"]), "")
                what = (f"{card['name']}（{card['host']}）{hours / 3600:.1f} 小时里只被到期的监视器、定时器这类叫醒 "
                        f"{len(run)} 次，没人输入，名下没有在跑、在排的 GPU 作业；最近一句：「{short(said, 80)}」")
                out.append(f"卡 空等 5 小时：{what}：在等卡（排队或机器不应答）就照 close-cards.md「等卡 5 小时以上」收尾" if s["idle"][1] == STILL
                           else f"卡 空等：{what}：照 close-cards.md「等卡 5 小时以上」读它在等什么")
        if s:
            state[key] = s


def scan_fable(snap: dict, out: list[str], notes: list[str]) -> None:
    me = dispatch.session_id()
    on_fable = [w for w in snap["windows"] if "fable" in (w.get("model") or "").lower()]
    groups = [set(map(str, g)) for g in dispatch.FLEET.get("dispatch", {}).get("shared_accounts", [])]
    accounts: dict[str, list[dict]] = {}
    for w in on_fable:
        h = str(w.get("host"))
        accounts.setdefault(min(next((g for g in groups if h in g), {h})), []).append(w)

    def used(host: str) -> float | None:
        try:
            r = dispatch.usage(host)
        except OSError as e:
            r = {"error": str(e)}
        if "limits" not in r:
            notes.append(f"{host} 的用量没读到（{short(str(r.get('error') or r), 40)}）")
            return None
        limits = r["limits"]
        return next((x.get("used", 0) for x in limits if x.get("label") == "Current week (Fable)"), 0)

    with ThreadPoolExecutor(8) as pool:
        reads = dict(zip(accounts, pool.map(used, accounts)))
    for acct, ws in accounts.items():
        pct = reads[acct]
        if pct is None:
            continue
        def own(w: dict) -> str:
            return "（自己）" if w.get("session_id") == me else "（派单员）" if (
                w.get("name") or "").endswith("-dispatcher") else ""

        if pct >= FABLE_SWITCH:
            out.append(f"Fable 周额度 {pct:.0f}%（{acct} 的账号）：切 Opus " +
                       "、".join(f"{w.get('name') or w['key']}{own(w)}" for w in ws))


def spans(ids: set[int]) -> str:
    """{0, 1, 2, 4} as 0–2,4."""
    runs: list[list[int]] = []
    for i in sorted(ids):
        if runs and i == runs[-1][1] + 1:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    return ",".join(str(a) if a == b else f"{a}–{b}" for a, b in runs)


def gpu_state(snap: dict) -> dict:
    names = {w["key"]: w.get("name") or w["key"] for w in snap["windows"]}

    def who(p: dict) -> str:
        return p.get("gpu_request") or names.get(p.get("card"), "") or os.path.basename((p.get("cwd") or "?").rstrip("/"))

    def claims(h: dict) -> list[str]:
        held: dict[str, set[int]] = {}
        for c in h["claims"]:
            held.setdefault(who(c), set()).update(c["cuda"])
        return sorted(f"{name} cuda {spans(ids)}" for name, ids in held.items())

    return {h["host"]: {
        "stale": bool(h["stale"]),
        "free": board_gpus.free_cards(h),
        "claims": claims(h),
        "waits": sorted(" ".join([who(w), *NEED.findall(w["cmd"])]) for w in gpu_queue.waiters(h))}
        for h in snap.get("gpus", [])}


def plan_rows(plan: str, title: str) -> list[str]:
    section = re.search(rf"^## {title}[^\n]*\n(.*?)(?=^## |\Z)", plan, re.M | re.S)
    return section[1].splitlines() if section else []


def plan_chores(path: str, plan: str, now: float) -> str:
    """What the day's first round clears out of the plan (its text): the bytes of each section of PLAN_CHORES, and
    the rows of those in PLAN_AGES that no commit changed for STALE_ROW: the bytes alone cleared nothing on three
    first rounds in a row (2026-12-27 to 12-29), with the row of an issue closed a month before still there."""
    said = [f"{t} {sum(len(row.encode()) + 1 for row in rows):,} B" for t in PLAN_CHORES if (rows := plan_rows(plan, t))]
    if long := sum(len(row.encode()) > 400 for row in plan_rows(plan, "主机约束")):
        said.append(f"主机约束里超过 400 字节的 {long} 行")
    blame = run("git", "-C", os.path.dirname(path) or ".", "blame", "--line-porcelain", "--", os.path.basename(path)).stdout
    at = {text: int(t) for t, text in re.findall(r"^committer-time (\d+)\n(?:[^\t\n][^\n]*\n)*\t(.*)$", blame, re.M)}
    old = [f"{t}「{short(row.lstrip('- '), 30)}」{(now - at[row]) / 86400:.0f} 天" for t in PLAN_AGES
           for row in plan_rows(plan, t) if row.startswith("- ") and now - at.get(row, now) > STALE_ROW]
    return (f"清 plan.md（{'、'.join(said)}）：照 gpu-priority「在 todo-dispatch 的循环里」第 1 步"
            + (f"。{STALE_ROW // 86400} 天没改过、逐条看过期没有的：{'；'.join(old)}" if old else ""))


def scan_asks(plan: str, last: dict, out: list[str], keep: dict, again: bool) -> None:
    """The rows of the plan's 「待 user 拍板」 not listed before (a new or an edited row); with `again`
    (the day's first round) all of them."""
    rows = [short(row.lstrip("- "), 300) for row in plan_rows(plan, "待 user 拍板") if row.startswith("- ")]
    keep["asks"] = [digest(row) for row in rows]
    seen = last.get("asks", [])
    for row in rows:
        if digest(row) not in seen:
            out.append(f"待 user 拍板 新增：{row}")
        elif again:
            out.append(f"待 user 拍板（以前列过、还没答，今天重列一次）：{row}")
        else:
            keep["old_asks"] = keep.get("old_asks", 0) + 1


def scan_queued(snap: dict, ours: dict[str, str], owners, last: dict, out: list[str], now: float) -> None:
    """A card of the repo (`ours`: key -> name) whose gpu_wait (whose: `gpu_owners`) has been
    queued 5 hours, once."""
    queued: dict[str, list[tuple[float, str]]] = {}
    for h in snap.get("gpus", []):
        for x in (x for x in h["waiting"] if x.get("started_at")):
            for key in owners(x) & ours.keys():
                queued.setdefault(key, []).append((x["started_at"], h["host"]))
    for key, xs in queued.items():
        t0 = min(t for t, _ in xs)
        if now - t0 >= STILL > last.get("now", 0) - t0:
            out.append(f"GPU 排队 5 小时：{ours[key]}（{'、'.join(sorted({h for _, h in xs}))}，"
                       f"排了 {(now - t0) / 3600:.1f} 小时）：照 close-cards.md「等卡 5 小时以上」收尾")


def scan_gpus(snap: dict, plan: str, last: dict, out: list[str], keep: dict, now: float) -> str:
    """Per GPU host what changed; a gpu_wait queued an hour while another host has idle cards,
    once; the rows of the plan (its text) whose time came."""
    keep["gpus"] = cur = gpu_state(snap)
    prev, before = last.get("gpus"), len(out)
    for host, g in cur.items():
        p = (prev or {}).get(host)
        if prev is None or p == g:
            continue
        if p is None:
            out.append(f"GPU {host} 新出现在 board 上")
            continue
        bits = []
        if g["stale"] != p["stale"]:
            bits.append("不应答" if g["stale"] else "又应答了")
        freed, taken = [x for x in g["free"] if x not in p["free"]], [x for x in p["free"] if x not in g["free"]]
        if freed:
            bits.append("空出 smi " + ",".join(map(str, freed)))
        if taken:
            bits.append("被占 smi " + ",".join(map(str, taken)))
        was, held = (dict(x.rsplit(" cuda ", 1) for x in c["claims"]) for c in (p, g))
        bits += [f"锁 +{n} cuda {held[n]}" if n not in was else f"锁 -{n} cuda {was[n]}" if n not in held
                 else f"锁 {n} cuda {was[n]} → {held[n]}" for n in sorted(was | held) if was.get(n) != held.get(n)]
        bits += [f"排队 +{x}" for x in g["waits"] if x not in p["waits"]] + [f"排队 -{x}" for x in p["waits"] if x not in g["waits"]]
        out.append(f"GPU {host}：" + "；".join(bits))
    names = {w["key"]: w.get("name") for w in snap["windows"]}
    free = {h["host"]: [c for c in h["cards"] if c["index"] in board_gpus.free_cards(h)] for h in snap.get("gpus", []) if not h["stale"]}
    keep["elsewhere"] = []
    for h in snap.get("gpus", []):
        for x in h["waiting"]:
            if not x.get("started_at") or now - x["started_at"] < ELSEWHERE:
                continue
            idle = [f"{o} smi {','.join(str(c['index']) for c in cs)}（{cs[0]['total_mb'] // 1024}G）"
                    for o, cs in free.items() if o != h["host"] and cs]
            if not idle:
                continue
            who = " ".join([names.get(x.get("card")) or os.path.basename((x.get("cwd") or "?").rstrip("/")),
                            *NEED.findall(x["cmd"])])
            key = digest(f"{h['host']} {who}")
            keep["elsewhere"].append(key)
            if key not in last.get("elsewhere", []):
                out.append(f"GPU 别处有空卡：{who} 在 {h['host']} 排了 {(now - x['started_at']) / 3600:.1f} 小时，"
                           f"空着的有 {'；'.join(idle)}：跑得了那类卡就让它也挂上（gpu-priority「只在别类卡上排着的活也算」）")
    if last.get("now"):
        start, end = dt.datetime.fromtimestamp(last["now"]), dt.datetime.fromtimestamp(now)
        for row in plan_rows(plan, "接下来"):
            for m in CLOCK.finditer(row):
                try:
                    days = [dt.date(end.year, int(m[1]), int(m[2]))] if m[1] else [end.date(), start.date()]
                except ValueError:  # 0-3 09:30 is cards 0 to 3, not a date
                    days = [end.date(), start.date()]
                if any(start < dt.datetime.combine(d, dt.time(int(m[3]), int(m[4]))) <= end for d in days):
                    out.append(f"GPU 排程到点（{m[0]}）：{short(row.lstrip('- '), 100)}")
                    break
    return f"GPU {len(cur)} 台" + ("同上轮" if prev is not None and len(out) == before else "")


def only_in(text: str, other: str, size: int = 30) -> str | None:
    """The first run of `size` characters within a line of `text` that `other` does not hold."""
    return next((s for line in text.splitlines() if line not in other for i in range(max(1, len(line) - size + 1))
                 if (s := line[i:i + size]) not in other), None)


def scan_skills(names: list[str], last: dict, out: list[str], keep: dict, now: float) -> None:
    """Each SKILL.md of `names` against the text the last round kept. An edit is listed with its lines, to act on
    at once. RELOAD_AFTER later the Skill call is due, so that a compaction brings the new body back and not the
    one the last call returned, with a piece of text that tells the two apart. The call takes an argument: without
    one the tool may answer "already loaded" with no body."""
    keep["skills"], keep["reload"] = {}, {}
    for k in names:
        path = os.path.realpath(SKILLS[k])
        with open(path, encoding="utf-8") as f:
            text = keep["skills"][k] = f.read()
        old, due = last.get("skills", {}).get(k, text), last.get("reload", {}).get(k)
        if old != text:
            old = old if isinstance(old, str) else ""  # a state file of before 2027-01-02 holds the mtime
            new, gone = only_in(text, old), only_in(old, text)
            keep["reload"][k] = {"at": now, "tell": f"回来的正文里没有「{new}」" if old and new else
                                 f"回来的正文里还有「{gone}」" if gone else "回来的不是现在这一版"}
            diff = [x for x in list(difflib.unified_diff(old.splitlines(), text.splitlines(), lineterm="", n=0))[2:]
                    if not x.startswith("@@")]
            out.append(f"重读 skill：{k} 的 SKILL.md 改过，" + (
                f"用 Read 整篇读 {path}，这一轮照它做" if sum(map(len, diff)) > len(text) / 2 else
                "增删的行在下面，这一轮照它做，不用重调（满 1 小时后扫描再列一次，那时重调）：\n" + "\n".join("  " + x for x in diff)))
        elif due and now - due["at"] < RELOAD_AFTER:
            keep["reload"][k] = due
        elif due:
            out.append(f"重读 skill：{k} 改过满 1 小时，用 Skill 工具重调一次、带一个参数（例如「循环里重读正文」），压缩后带回来的"
                       f"才是新版。{due['tell']}、只回一句「已加载」、或没有 Skill 工具，就用 Read 整篇读 {path}")


def state_of(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("repos", nargs="*", help="the repo to scan (default: the current checkout); with --lead, the repos "
                                             "whose dispatchers the lead watches (default: dispatch.repos)")
    ap.add_argument("--lead", action="store_true", help="the lead's round: the board-wide part and the dispatchers")
    ap.add_argument("--todo", default="docs/todo.md", help="the ledger, relative to the repo's top")
    ap.add_argument("--state", help="the state file (default <repo>/.humanize/dispatch-scan/state.json, "
                                    "for the lead lead.json in the current checkout)")
    a = ap.parse_args()
    if len(a.repos) > 1 and not a.lead:
        ap.error("a dispatcher scans one repo; the lead (--lead) watches several")
    repos = a.repos or (dispatch.FLEET.get("dispatch", {}).get("repos", []) if a.lead else ["."])
    tops = list(dict.fromkeys(git("-C", os.path.expanduser(r), "rev-parse", "--show-toplevel").strip() for r in repos))
    home = git("rev-parse", "--show-toplevel").strip() if a.lead else tops[0]
    path = os.path.abspath(a.state) if a.state else os.path.join(
        home, ".humanize", "dispatch-scan", "lead.json" if a.lead else "state.json")
    last = state_of(path)
    now = time.time()
    keep: dict = {"ts": dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(timespec="milliseconds")[:-6] + "Z",
                  "now": now,
                  "date": dt.date.today().isoformat()}
    out: list[str] = []
    notes: list[str] = []
    again = last.get("date") != keep["date"]
    plan_path = dispatch.FLEET.get("gpu", {}).get("plan") or os.devnull
    plan = gpu_queue.read_plan(Path(plan_path)) if a.lead else ""
    if again:
        out.append(f"今天第一轮（{keep['date']}）" + ("：台账所有 open 条目从头分类" if not a.lead else
                                              f"：{plan_chores(plan_path, plan, now)}" if plan else ""))
    scan_skills(list(SKILLS) if a.lead else ["todo-dispatch"], last, out, keep, now)
    if not a.lead:
        os.chdir(tops[0])
        branch = git("symbolic-ref", "--short", "HEAD").strip()
        summary = [scan_todo(a.todo, last, out, keep), scan_git(branch, last, out, keep, notes)]
        scan_ci(branch, last, out, keep, notes)
        scan_relays(a.todo, last, out, keep, now)
    gpu_queue.scan(dispatch.FLEET.get("gpu", {}).get("plan"), None if a.lead else os.path.basename(tops[0]),
                   last, keep, out, now)
    try:
        snap = dispatch.call("GET", "/api/windows")
    except OSError as e:
        for item in out:
            print(item)
        sys.exit(f"board 没读到（{e}）：这一轮不比，照七步走")
    if not a.state:
        scan_name(snap, lead_name() if a.lead else os.path.basename(tops[0]) + "-dispatcher", out)
    if a.lead:
        out.extend(gpu_decide.renewal(keep.get("requests", {})))
        down = scan_hosts(snap, last, out, keep)
        summary = [scan_dispatchers(snap, tops, down, last, out, keep, again)]
        scan_on_hold(snap, lambda w: w["key"] in keep["cards"], last, out, keep, again)
        repo_of = [in_repo(t) for t in tops]
        scan_timelines(snap, last.get("ts", ""), {}, out, lambda w: any(p(w) for p in repo_of))
        scan_fable(snap, out, notes)
        scan_asks(plan, last, out, keep, again)
        out.extend(gpu_queue.contention(snap, now))
        summary.append(scan_gpus(snap, plan, last, out, keep, now))
    else:
        down = scan_hosts(snap, last, [], keep)  # only to tell a card gone from its host not answering
        cards = scan_cards(snap, in_repo(tops[0]), down, last, out, keep, again)
        summary.append(f"本仓 {len(cards)} 张卡")
        scan_lead(snap, down, last, out, keep)
        scan_on_hold(snap, lambda w: w["key"] in cards or is_lead(w), last, out, keep, again)
        scan_idea2todo(cards, tops[0], a.todo, last, out, keep, now)
        events = scan_timelines(snap, last.get("ts", ""), {k: out for k in cards}, out)
        owners = gpu_owners(snap, events)
        scan_queued(snap, {k: c["name"] for k, c in cards.items()}, owners, last, out, now)
        scan_turns(snap, cards, events, owners, last, out, keep, now, again)
    tail = "，".join(filter(None, summary)) + (f"（{'；'.join(notes)}）" if notes else "")
    if out:
        print(f"要处理 {len(out)} 项：")
        print("\n".join(f"- {x}" for x in out))
        print(f"其余：{tail}")
        if keep.get("old_asks"):
            print(f"等 user 的旧问题 {keep['old_asks']} 件（今天第一轮列过、还没答）：这一轮的汇报里一个字不写")
    else:
        print(f"无变化：{tail}。这一轮到此收尾。")
    if a.state:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    else:
        dispatch.ignored_dir(os.path.dirname(path))
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False, indent=1)
    os.replace(path + ".new", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
