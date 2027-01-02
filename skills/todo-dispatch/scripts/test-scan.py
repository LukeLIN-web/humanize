#!/usr/bin/env python3
"""Offline tests for scan.py: a throwaway git repo with a ledger and a bare origin, and a fake
board (dispatch.call patched) whose cards, timelines, usage and GPU rows each test sets. Every
test runs the scan twice or more and checks what the later round reports: what changed since the
round before, and 「无变化」 once nothing did.

Run:  python3 skills/todo-dispatch/scripts/test-scan.py   (exit 0 = all pass)
"""
import atexit
import contextlib
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
atexit.register(shutil.rmtree, TMP, True)
os.makedirs(os.path.join(TMP, "board", "scripts"))
with open(os.path.join(TMP, "board", "scripts", "env.sh"), "w") as f:
    f.write("PORT=1\nFLEET_API_TOKEN=t\n")
os.environ.update(HUMANIZE_FLEET_CONFIG=os.path.join(TMP, "no-fleet.yaml"), CLAUDE_BOARD_DIR=os.path.join(TMP, "board"),
                  CLAUDE_BOARD_URL="http://127.0.0.1:1", CLAUDE_CODE_SESSION_ID="me")
try:
    import yaml  # noqa: F401  (dispatch.py needs it only to read a fleet config, absent here)
except ImportError:
    sys.modules["yaml"] = types.ModuleType("yaml")
sys.path.insert(0, HERE)
import scan  # noqa: E402

JOB = {"pid": 1, "cmd": "python3 job.py"}  # a process on a card, as the board reports one
LEDGER = """# todo

- [ ] **open item A**：do A
- [ ] [认领 #3] **claimed item B**
- [ ] **parent C**
  - [ ] **leaf C1**：do C1
- [x] **done item D**
"""


def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True, text=True).stdout


def at(t: float, kind: str, text: str, **extra) -> dict:
    """A timeline line at epoch `t`."""
    return {"ts": dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"), "kind": kind,
            "text": text, "extra": extra}


def timeline(t0: float, steps: list[tuple[int, str, str]]) -> list[dict]:
    """A card's timeline from (minute after t0, what woke it, what it said): a background task's
    notice (后台任务…) is the harness's, anything else a message from the dispatcher."""
    return [e for m, woke, said in steps for e in (
        at(t0 + m * 60, "user_text", woke, **({"meta": True} if woke.startswith("后台任务") else {"by": "dispatcher"})),
        at(t0 + m * 60 + 30, "assistant_text", said))]


# The regression case: a card waiting on a host whose card check hangs, which the scan missed for
# twenty-odd rounds. It answers the dispatcher, then is woken only by watches that run out, every
# half hour, for nine hours, and asks the person to choose again and again without 【等 user 定】;
# the board shows it working all along, since a watch is always armed.
RAN_OUT = ('后台任务 failed：Monitor "training on <host>: waiting for a card, then the chain" script failed (exit 1) — '
           'EXPIRED after 29 min (+1 log lines, last sign of life 27 min ago)')
NO_EVENTS = ('后台任务：Monitor event: "<host>: card check resumes" — [Monitor expired after 30m with no events '
             'delivered. Re-arm it if you still need the watch]')
STUCK = ([(0, "我是 proj-dispatcher。另一台机空着三张卡，你在 <host> 等卡已经几小时：能不能换过去训？",
           "不能：那类卡上反向跑不起来。不放开的话我就一直等。")]
         + [(m, RAN_OUT, "Training is still waiting for a card on <host>. Whether to allow one of cards 1, 3, 4 or 6 "
                         "is still up to the dispatcher. I've restarted the watch.") for m in range(10, 340, 29)]
         + [(361, '后台任务：Monitor event: "<host>: wake when the card check resumes" — CHECK on first arm (3 files, '
                  '442 lines already in --log; shown once per --state)', "Nothing new: the card check is still stuck."),
            (364, '后台任务：Monitor event: "<host>: wake when the card check resumes" — STALL: no sign of life for 31 min',
             "No job can start a GPU process on <host> until its GPU-sharing service recovers.")]
         + [(m, NO_EVENTS, said) for m, said in (
             (420, "<host> is still stuck. I've set the watch again."),
             (450, "If you want the dispatcher to find a card on another machine, say so."),
             (480, "It's still with you whether to wait for <host> to recover or have the dispatcher find a card "
                   "on another machine."),
             (510, "I'm waiting until you choose, or you tell me to have the dispatcher find a card on another machine."),
             (540, "There's still a choice for you: wait for <host> to recover, or have the dispatcher find a card "
                   "on another machine."))])


class Board:
    """What dispatch.call answers: the /api/windows snapshot, each card's timeline, usage."""

    def __init__(self):
        self.windows: list[dict] = []
        self.gpus: list[dict] = []
        self.events: dict[str, list[dict]] = {}
        self.fable: dict[str, int] = {}

    def call(self, method: str, path: str, body: dict | None = None):
        if path == "/api/windows":
            return {"windows": self.windows, "gpus": self.gpus, "peers": []}
        if path.endswith("/timeline"):
            return {"events": self.events.get(path.split("/")[3], [])}
        if path == "/api/usage":
            return {"limits": [{"label": "Current week (Fable)", "used": self.fable.get(body["host"], 0)}]}
        raise AssertionError(path)


class Scan(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(dir=TMP)
        self.repo = os.path.join(self.root, "proj")
        origin = os.path.join(self.root, "origin.git")
        git(self.root, "init", "-q", "--bare", "-b", "main", origin)
        git(self.root, "init", "-q", "-b", "main", self.repo)
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "remote", "add", "origin", origin)
        os.makedirs(os.path.join(self.repo, "docs"))
        self.write(LEDGER)
        self.commit("start")
        git(self.repo, "push", "-q", "origin", "main")
        self.state = os.path.join(self.root, "state.json")
        self.board = Board()
        self.skill = os.path.join(self.root, "SKILL.md")
        open(self.skill, "w").close()

    def write(self, text: str, path: str = "docs/todo.md"):
        with open(os.path.join(self.repo, path), "w") as f:
            f.write(text)

    def commit(self, subject: str, *paths: str):
        git(self.repo, "add", *(paths or ["-A"]))
        git(self.repo, "commit", "-q", "-m", subject)

    def scan(self, *args: str) -> str:
        out = io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            with mock.patch.object(sys, "argv", ["scan.py", *(args or ["--state", self.state])]), \
                    mock.patch.object(scan.dispatch, "call", self.board.call), \
                    mock.patch.object(scan, "SKILLS", {"todo-dispatch": self.skill}), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(scan.main(), 0)
        finally:
            os.chdir(cwd)
        return out.getvalue()

    def lead(self, *repos: str) -> str:
        return self.scan("--lead", *(repos or [self.repo]), "--state", self.state + ".lead")

    def edit_state(self, path: str = "", **fields):
        path = path or self.state
        with open(path) as f:
            s = json.load(f)
        s.update(fields)
        with open(path, "w") as f:
            json.dump(s, f)

    def assertQuiet(self, out: str):
        self.assertTrue(out.startswith("无变化：") and "这一轮到此收尾" in out, out)

    def test_first_round_classifies_every_open_leaf_then_goes_quiet(self):
        out = self.scan()
        self.assertIn("今天第一轮", out)
        self.assertIn("第一次扫描", out)
        self.assertIn("open item A", out)
        self.assertIn("leaf C1", out)
        for skipped in ("claimed item B", "parent C", "done item D"):
            self.assertNotIn(skipped, out)
        self.assertQuiet(self.scan())

    def test_next_day_starts_with_a_full_round(self):
        self.scan()
        self.edit_state(date="2000-01-01")
        self.assertIn("今天第一轮", self.scan())

    def test_ledger_changes_are_reported_once_each(self):
        self.scan()
        self.write(LEDGER.replace("- [x] **done item D**", "- [ ] **new item E**\n- [x] **done item D**")
                   .replace("- [ ] **open item A**", "- [x] **open item A**")
                   .replace("[认领 #3] ", ""))
        self.commit("todo")
        out = self.scan()
        self.assertIn("new item E", out)
        self.assertIn("claimed item B", out)  # claim released: it can be dispatched again
        self.assertIn("做完了", out)
        self.assertIn("open item A", out.split("做完了")[1])
        self.assertQuiet(self.scan())

    def test_an_uncommitted_ledger_edit_waits_for_its_commit(self):
        self.scan()
        self.write(LEDGER.replace("do A", "do A better"))
        out = self.scan()
        self.assertQuiet(out)
        self.assertIn("有人在改", out)
        self.commit("todo: A")
        out = self.scan()
        self.assertIn("open item A（改过）", out)

    def test_a_local_commit_asks_for_one_push_an_hour_later(self):
        self.scan()
        self.write("x", "f.txt")
        with mock.patch.dict(os.environ, GIT_COMMITTER_DATE=f"@{int(time.time()) - scan.PUSH_AFTER + 90} +0000"):
            self.commit("work")
        out = self.scan()
        self.assertQuiet(out)
        self.assertIn("main 比 origin 多 1、少 0，2 分钟后再推", out)
        with mock.patch.object(scan, "PUSH_AFTER", scan.PUSH_AFTER - 90):  # the same HEAD, now old enough
            self.assertIn("推送：main 比 origin 多 1、少 0", self.scan())
        self.write("y", "f.txt")
        self.commit("newer")  # the oldest one counts
        with mock.patch.object(scan, "PUSH_AFTER", scan.PUSH_AFTER - 90):
            self.assertIn("推送：main 比 origin 多 2、少 0", self.scan())
            out = self.scan()  # the push failed and nothing moved: no new action, a note
        self.assertQuiet(out)
        self.assertIn("同上一轮", out)
        git(self.repo, "push", "-q", "origin", "main")
        self.assertNotIn("多 2", self.scan())

    def test_a_fresh_commit_is_pushed_at_once_for_an_open_pr_and_origin_alone_never_waits(self):
        self.scan()
        self.write("x", "f.txt")
        self.commit("work")
        run_, asked = scan.run, []
        def fake(*cmd):
            if cmd[:2] == ("gh", "pr"):
                asked.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "7\n", "")
            return subprocess.CompletedProcess(cmd, 0, "[]", "") if cmd[0] == "gh" else run_(*cmd)
        with mock.patch.object(scan, "run", fake), mock.patch.object(scan, "github_repo", lambda: "o/r"):
            self.assertIn("推送：main 比 origin 多 1、少 0", self.scan())
        self.assertEqual(asked[0][4:7], ("o/r", "-B", "main"))
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "reset", "-q", "--hard", "HEAD~1")
        self.assertIn("推送：main 比 origin 多 0、少 1", self.scan())

    def test_friction_commits_are_reported(self):
        self.scan()
        git(self.repo, "push", "-q", "origin", "main")
        self.write("y", "g.txt")
        self.commit("退回 误带的 g.txt")
        self.write(LEDGER.replace("**open item A**", "[认领 s@h 11-25 10:00] **open item A**"))
        self.write("z", "h.txt")
        self.commit("todo 认领：A")
        git(self.repo, "push", "-q", "origin", "main")
        out = self.scan()
        self.assertIn("摩擦提交", out)
        self.assertIn("退回 误带的 g.txt", out)
        self.assertNotIn("todo 认领", out)  # a claim commit carrying other files is not friction

    def test_a_subject_that_only_mentions_the_word_is_not_friction(self):
        self.scan()
        self.write("y", "g.txt")
        self.commit("图注删去正文已定义的认可、退回；另见「改、认可、退回」一节；第 5 次调用回 REVERT")
        git(self.repo, "push", "-q", "origin", "main")
        self.assertNotIn("摩擦提交", self.scan())

    def test_cards_report_what_the_dispatcher_acts_on(self):
        card = {"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-w01", "status": "busy",
                "triage": "working", "triage_reason": "running tests"}
        other = {"key": "h:2", "host": "h", "cwd": "/elsewhere", "name": "other-x", "status": "idle",
                 "triage": "asking", "triage_reason": "在问：which?"}
        self.board.windows = [card, other, {"key": "h:0", "host": "h", "cwd": self.repo,
                                            "session_id": "me", "triage": "asking"},
                              {"key": "h:9", "host": "h", "cwd": self.repo, "name": "proj-lead", "triage": "asking"}]
        self.scan()
        card["triage_reason"] = "editing scan.py"  # still working: no news
        self.assertQuiet(self.scan())
        card.update(status="idle", triage="asking", triage_reason="在问：A 还是 B？")
        self.assertIn("卡 proj-w01：在问：A 还是 B？", self.scan())
        self.assertQuiet(self.scan())
        for reason, said in (("空闲 {idle}。写完了", "一轮结束：写完了"), ("已完成，空闲 {idle}。推了", "一轮结束：已完成。推了")):
            card.update(triage="completed", triage_reason=reason)  # {idle} is the board page's running clock
            self.assertIn(f"卡 proj-w01：{said}", self.scan())

    def test_a_gone_card_is_listed_only_while_it_still_claims_an_item(self):
        def card(n, name, **more):
            return {"key": f"h:{n}", "host": "h", "cwd": self.repo, "name": name, "status": "busy", "triage": "working", **more}
        closed, w01 = card(1, "proj-w01"), card(2, "proj-w02")
        codex = card(3, "查一条评测", platform="codex", session_id="t-1")
        hmz = card(4, None, platform="hmz", session_id="run-1")
        self.write(LEDGER + "- [ ] [认领 proj-w02@h 12-29 01:00] **item E**\n- [ ] [认领 codex:t-1@h 12-29 01:00] **item F**\n"
                            "- [ ] [认领 hmz@h 12-29 01:00] **item G**\n")
        self.commit("claims")
        git(self.repo, "push", "-q", "origin", "main")
        self.board.windows = [closed, w01, codex, hmz]
        self.scan()
        self.board.windows = [w01, codex, hmz]
        self.assertQuiet(self.scan())  # the dispatcher closed it, its item done
        self.board.windows = [card(5, None, platform="hmz", session_id="run-2")]
        out = self.scan()
        self.assertRegex(out, r"卡 不见了，留着认领：proj-w02（h）：.*item E")
        self.assertRegex(out, r"卡 不见了，留着认领：查一条评测（h）：.*item F")
        self.assertNotIn("item G", out)  # the next run on that host claims under the same name

    def test_timeline_lines_since_the_last_round(self):
        card = {"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-w01", "triage": "working"}
        other = {"key": "g:1", "host": "g", "cwd": "/elsewhere", "name": "other-x", "triage": "working"}
        self.board.windows = [card, other]
        self.scan()
        self.lead()

        def line(text: str, by=None, kind="user_text"):
            return {"ts": dt.datetime.now(dt.timezone.utc).isoformat()[:23] + "Z", "kind": kind,
                    "text": text, "extra": {"by": by} if by else {}}

        self.board.events = {
            "h:1": [line("我是派单员，派你做 A", by="dispatcher"),
                  line("先看 B", by="web"), line("先别跑，等我看完", by="web"), line("Stop hook feedback: x"),
                  line("Stop hook feedback: x"), line("Stop hook feedback: x")],
            "g:1": [line("You've hit your Fable limit · resets 3am", kind="assistant_text")]}
        out = self.scan()
        self.assertEqual(out.count("收到 user 输入"), 1)
        self.assertRegex(out, r"卡 proj-w01 收到 user 输入 2 条，最近一条（\d\d:\d\d UTC）：「先别跑，等我看完」")
        self.assertNotIn("派你做 A", out)
        self.assertIn("空转：proj-w01", out)
        self.assertNotIn("other-x", out)  # a Fable limit outside the repo is the lead's
        self.assertQuiet(self.scan())  # the same lines are not news again
        self.board.events["g:1"].append(line("You've hit your Fable limit · resets 4am", kind="assistant_text"))
        self.board.events["h:1"].append(line("You've hit your Fable limit · resets 4am", kind="assistant_text"))
        out = self.lead()
        self.assertIn("撞限：other-x", out)
        self.assertNotIn("proj-w01", out)  # a repo's card is its dispatcher's
        self.assertIn("撞限：proj-w01", self.scan())
        # a card that reads another card's limit notice in a tool result has not hit one
        self.board.events["h:1"].append(line("--- You've hit your 5-hour limit · resets 12pm", kind="tool_result"))
        self.assertNotIn("撞限", self.scan())
        self.board.events["h:1"].append(line("proj-w02 停在「Not logged in · Please run /login」，换账号重开", kind="assistant_text"))
        self.assertNotIn("撞限", self.scan())  # nor has one that writes about another's
        self.board.events["h:1"].append(line("Not logged in · Please run /login", kind="assistant_text"))
        self.assertIn("撞限：proj-w01（h）「Not logged in · Please run /login」", self.scan())

    def test_fable_cards_on_a_used_up_account(self):
        self.board.windows = [{"key": "h:1", "host": "h", "cwd": "/x", "name": "a", "model": "claude-fable-5-2"},
                              {"key": "g:1", "host": "g", "cwd": "/x", "name": "b", "model": "claude-fable-5-2"},
                              {"key": "g:2", "host": "g", "cwd": "/x", "name": "me", "session_id": "me",
                               "model": "claude-fable-5-2"},
                              {"key": "g:3", "host": "g", "cwd": "/x", "name": "x-dispatcher",
                               "model": "claude-fable-5-2"}]
        self.board.fable = {"h": 100, "g": 96}
        self.assertNotIn("Fable", self.scan())  # the lead switches them
        out = self.lead()
        self.assertIn("Fable 周额度 100%（h 的账号）：切 Opus a", out)
        self.assertIn("Fable 周额度 96%（g 的账号）：切 Opus b、me（自己）、x-dispatcher（派单员）", out)
        self.board.fable = {"h": 94, "g": 94}
        self.assertNotIn("切 Opus", self.lead())

    def test_gpu_rows_and_plan_times(self):
        host = {"host": "h", "stale": False, "cards": [{"index": 0, "procs": []}, {"index": 1, "procs": [JOB]}],
                "claims": [], "waiting": []}
        self.board.gpus = [host]
        self.board.windows = [{"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-dispatcher"}]
        self.lead()
        self.assertQuiet(self.lead())
        self.scan()
        host["cards"][0]["procs"] = [JOB]
        host["waiting"] = [{"card": "", "cwd": "/w/job", "cmd": "gpu_wait --need-gb 40 --num-gpus 2 -- x"}]
        self.assertNotIn("GPU", self.scan())  # GPUs are the lead's
        out = self.lead()
        self.assertIn("GPU h：被占 smi 0；排队 +job --need-gb 40 --num-gpus 2", out)
        plan = os.path.join(self.root, "plan.md")
        soon = dt.datetime.now() - dt.timedelta(minutes=1)
        with open(plan, "w") as f:
            f.write(f"## 现在\n- 00:00 x\n## 接下来\n- 约 {soon:%H:%M} 放 0-3 给 job\n"
                    f"- {soon:%H:%M} 已提醒 job\n## 没排的\n")
        self.edit_state(self.state + ".lead", now=soon.timestamp() - 60)
        with mock.patch.dict(scan.dispatch.FLEET, {"gpu": {"plan": plan}}):
            out = self.lead()
        self.assertIn(f"GPU 排程到点（{soon:%H:%M}）：约 {soon:%H:%M} 放 0-3 给 job", out)
        self.assertNotIn("已提醒", out)

    def test_a_card_with_only_the_mps_daemon_is_free_elsewhere(self):
        mps = {"pid": 2, "cmd": "nvidia-cuda-mps-control -d"}
        wait = {"card": "", "cwd": "/w/job", "cmd": "gpu_wait --num-gpus 4 -- x",
                "started_at": time.time() - scan.ELSEWHERE - 60}
        self.board.gpus = [{"host": "h", "stale": False, "cards": [{"index": 0, "procs": [JOB]}], "claims": [],
                            "waiting": [wait]},
                           {"host": "m", "stale": False, "claims": [{"card": "", "cwd": "/w/x", "cuda": [2]}],
                            "waiting": [], "cards": [{"index": i, "total_mb": 275000, "procs": procs} for i, procs in
                                                     enumerate([[mps], [mps, JOB], [mps]])]}]
        out = self.lead()
        self.assertIn("GPU 别处有空卡：job --num-gpus 4 在 h 排了", out)
        self.assertIn("空着的有 m smi 0（268G）", out)  # the daemon is no job; card 1 runs one, card 2 is claimed

    def test_a_holders_claims_are_one_span_and_a_change_is_one_bit(self):
        host = {"host": "h", "stale": False, "cards": [], "waiting": [],
                "claims": [{"card": "", "cwd": "/w/eval", "cuda": [i]} for i in (0, 1, 2, 4)]}
        self.board.gpus = [host]
        self.lead()
        host["claims"] += [{"card": "", "cwd": "/w/train", "cuda": [5, 6]}]
        self.assertIn("GPU h：锁 +train cuda 5–6\n", self.lead())
        host["claims"] = host["claims"][1:4]
        self.assertIn("GPU h：锁 eval cuda 0–2,4 → 1–2,4；锁 -train cuda 5–6\n", self.lead())

    def test_a_card_that_does_not_go_by_its_name_is_told_first(self):
        me = {"key": "h:1", "name": "proj-3b", "session_id": "s-me"}
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s-me"}), \
                mock.patch.dict(scan.dispatch.FLEET, {"dispatch": {"repos": ["/x/first"]}}):
            for name, want, told in (("proj-3b", "proj-dispatcher", True), (None, "proj-dispatcher", True),
                                     ("proj-dispatcher", "proj-dispatcher", False), ("first-lead-2", "first-lead", False),
                                     ("proj-dispatcher-2", "proj-dispatcher", True)):
                out = ["今天第一轮"]
                scan.scan_name({"windows": [{"key": "h:2", "name": "x"}, {**me, "name": name}]}, want, out)
                self.assertEqual(len(out), 1 + told, name)
                if told:
                    self.assertRegex(out[0], rf"^会话名不对.*dispatch\.py rename h:1 {want}`$")
            scan.scan_name({"windows": [{"key": "h:2", "name": "x"}]}, "proj-dispatcher", out := [])
            self.assertEqual(out, [])

    def test_the_first_round_names_the_plan_rows_no_commit_changed_for_a_week(self):
        plan = os.path.join(self.root, "board", "plan.md")
        os.makedirs(os.path.dirname(plan))
        git(self.root, "init", "-q", "-b", "main", os.path.dirname(plan))
        rows = {"主机约束": ["- " + "x" * 400], "没排的": ["- #386 等 user", "- 新的一条"], "接下来": ["- 09:00 甲放 → 乙接"]}
        for days, upto in ((40, 1), (1, 2)):
            with open(plan, "w") as f:
                f.write("".join(f"## {t}\n" + "".join(r + "\n" for r in rs[:upto]) for t, rs in rows.items()))
            git(os.path.dirname(plan), "add", "-A")
            when = f"{int(time.time()) - days * 86400} +0000"
            with mock.patch.dict(os.environ, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when):
                git(os.path.dirname(plan), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "plan")
        with mock.patch.dict(scan.dispatch.FLEET, {"gpu": {"plan": plan}}):
            out = self.lead()
            self.assertIn("清 plan.md（主机约束 403 B、接下来 26 B、没排的 31 B、主机约束里超过 400 字节的 1 行）", out)
            self.assertIn("7 天没改过、逐条看过期没有的：接下来「09:00 甲放 → 乙接」40 天；没排的「#386 等 user」40 天\n", out)
            self.assertNotIn("清 plan.md", self.lead())

    def test_what_waits_on_the_user_is_listed_once_and_again_on_a_new_day(self):
        card = {"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-w01", "status": "idle",
                "triage": "asking", "triage_reason": "在问：A 还是 B？"}
        self.board.windows = [card]
        plan = os.path.join(self.root, "plan.md")
        with open(plan, "w") as f:
            f.write("## 接下来\n## 待 user 拍板\n- 给 job 两张\n")
        with mock.patch.dict(scan.dispatch.FLEET, {"gpu": {"plan": plan}}):
            self.scan()
            out = self.lead()
            self.assertIn("待 user 拍板 新增：给 job 两张", out)
            self.assertRegex(out, r"今天第一轮（[\d-]+）：清 plan.md（待 user 拍板 17 B）：照 gpu-priority.*第 1 步\n")
            self.assertQuiet(self.scan())
            self.assertNotIn("给 job", self.lead())
            with open(plan, "a") as f:
                f.write("- 给 eval 一台\n")
            out = self.lead()
            self.assertIn("待 user 拍板 新增：给 eval 一台", out)
            self.assertNotIn("给 job 两张", out)
            self.assertNotIn("清 plan.md", out)
            self.assertIn("等 user 的旧问题 1 件（今天第一轮列过、还没答）：这一轮的汇报里一个字不写", out)
            self.board.windows.append(dict(card, key="h:2", name="proj-w02", triage_reason="在问：C？"))
            out = self.scan()
            self.assertIn("卡 新出现：proj-w02", out)
            self.assertIn("等 user 的旧问题 1 件", out)
            self.board.windows.pop()
            self.scan()
            self.edit_state(date="2000-01-01")
            self.edit_state(self.state + ".lead", date="2000-01-01")
            self.assertIn("卡 proj-w01：在问：A 还是 B？（以前列过、还没答，今天重列一次）", self.scan())
            self.assertIn("待 user 拍板（以前列过、还没答，今天重列一次）：给 job 两张", self.lead())
            self.assertQuiet(self.scan())

    def test_a_card_queued_five_hours_for_gpus_is_reported_once(self):
        now = dt.datetime.now().timestamp()
        self.board.windows = [{"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-w01", "triage": "working"},
                              {"key": "h:2", "host": "h", "cwd": "/elsewhere", "name": "other-x"}]
        wait = {"card": "h:1", "cwd": "/w/job", "cmd": "gpu_wait --num-gpus 2 -- x", "started_at": now - 3600}
        self.board.gpus = [{"host": "h", "stale": False, "cards": [{"index": 0, "procs": [JOB]}], "claims": [],
                            "waiting": [wait, dict(wait, card="h:2")]},
                           {"host": "g", "stale": False, "cards": [], "claims": [],
                            "waiting": [dict(wait, started_at=now - scan.STILL - 60)]}]
        self.scan()
        self.assertQuiet(self.scan())  # queued an hour: nothing yet
        self.edit_state(now=now - 120)  # the last round saw it queued under 5 hours on g
        out = self.scan()
        self.assertEqual(out.count("GPU 排队 5 小时"), 1)
        self.assertIn("GPU 排队 5 小时：proj-w01（g、h，排了 5.0 小时）：照 close-cards.md「等卡 5 小时以上」收尾", out)
        self.assertNotIn("other-x", out)
        self.assertQuiet(self.scan())

    def rounds(self, t0: float, events: list[dict], minutes, name: str = "proj-w80") -> list[tuple[int, str]]:
        """Scan rounds at these minutes after t0, card h:1's timeline so far each time: the
        lines about `name`, by minute."""
        seen = []
        for m in minutes:
            now = t0 + m * 60
            self.board.events["h:1"] = [e for e in events if scan.epoch(e["ts"]) <= now]
            with mock.patch.object(scan, "time", types.SimpleNamespace(time=lambda: now)):
                out = self.scan()
            seen += [(m, x[2:]) for x in out.splitlines() if name in x]
        return seen

    def test_a_card_waiting_on_a_stuck_host_is_listed(self):
        t0 = time.time() - 12 * 3600
        self.board.windows = [{"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-w80", "triage": "working"}]
        seen = self.rounds(t0, timeline(t0, STUCK), range(0, 601, 30))
        self.assertEqual([m for m, _ in seen], [150, 330, 570], seen)
        self.assertRegex(seen[0][1], r"^卡 空等：proj-w80（h）2\.3 小时里只被到期的监视器、定时器这类叫醒 5 次，没人输入，"
                                     r"名下没有在跑、在排的 GPU 作业；最近一句：「Training is still waiting.*：照 close-cards.md「等卡 5 小时以上」读它在等什么")
        self.assertRegex(seen[1][1], r"^卡 空等 5 小时：proj-w80（h）5\.3 小时里.* 12 次.*：在等卡（排队或机器不应答）"
                                     r"就照 close-cards.md「等卡 5 小时以上」收尾$")
        self.assertTrue(seen[2][1].startswith("卡 proj-w80 在问 user（没带【等 user 定】，连着 3 次回话都在问、没人答）："
                                              "「There's still a choice for you: wait for <host> to recover"), seen)
        self.edit_state(date="2000-01-01")
        seen = self.rounds(t0, timeline(t0, STUCK), [600])
        self.assertEqual(len(seen), 1)  # the next day: still asking, listed again; still idle, not
        self.assertTrue(seen[0][1].endswith("（以前列过、还没答，今天重列一次）"), seen)
        steps = STUCK + [(570, "好，等它恢复。", "OK, I'll keep waiting for <host>.")]
        self.assertEqual(self.rounds(t0, timeline(t0, steps), [600, 630, 660, 690]), [])  # answered

    def test_a_card_with_a_job_of_its_own_is_not_idle(self):
        t0 = time.time() - 12 * 3600
        self.board.windows = [{"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-w80", "triage": "working"}]
        run = "/w/runs/proj/job-a"
        events = timeline(t0, STUCK) + [at(t0 + 5, "tool_use", "", command=f"cd {self.repo} && ssh g 'cd {run}/ && "
                                                                       f"setsid ./go.sh > /tmp/go.log'"),
                                         at(t0 + 7, "tool_use", "", command="ssh g 'ls /w/runs/other/job-b'")]
        proc = dict(JOB, card="h:1", cwd="/w/runs/proj/elsewhere", started_at=t0 + 60)
        host = {"host": "g", "stale": False, "cards": [{"index": 0, "procs": [proc]}], "claims": [], "waiting": []}
        self.board.gpus = [host]
        idle = [0, 150, 330]  # the rounds that list a card with nothing of its own
        self.assertEqual(self.rounds(t0, events, idle), [])  # its own process, by the board's session
        proc.update(card="", cwd=run)
        self.assertEqual(self.rounds(t0, events, idle), [])  # started over ssh: its tool calls name the directory
        # a prefix of it; too shallow; a card's checkout; someone else's job, named after it started
        for cwd, start in (("/w/runs/proj/job", t0 + 60), ("/tmp", t0 + 60), (self.repo, t0 + 60),
                           ("/w/runs/other/job-b", t0 - 3600)):
            proc.update(cwd=cwd, started_at=start)
            self.edit_state(turns={})
            self.assertEqual(len(self.rounds(t0, events, [150])), 1, cwd)
        host["cards"][0]["procs"] = []
        host["waiting"] = [{"card": "", "cwd": run, "cmd": "gpu_wait --num-gpus 1 -- x", "started_at": t0 + 600}]
        self.edit_state(turns={}, now=t0)
        seen = self.rounds(t0, events, [150, 330, 570])
        self.assertEqual([x for _, x in seen if "空等" in x], [])  # queued: the 5-hour rule's line instead
        self.assertEqual([(m, x[:33]) for m, x in seen if "排队" in x], [(330, "GPU 排队 5 小时：proj-w80（g，排了 5.3 小时）")])

    def test_a_card_whose_watch_brings_news_is_not_idle(self):
        t0 = time.time() - 8 * 3600
        steps = [(0, "我是 proj-dispatcher。派你跑整场评测。", "Launched; a watch is on it.")]
        for m in range(30, 420, 30):
            steps.append((m, RAN_OUT, "No faults in the last half hour; the watch is back on.") if m % 90 else
                         (m, '后台任务：Monitor event: "full run: finished tasks" — done: task_3 0 1', "Task 3 finished."))
        self.board.windows = [{"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-w80", "triage": "working"}]
        self.assertEqual(self.rounds(t0, timeline(t0, steps), range(0, 450, 30)), [])

    def test_asking_cards_the_board_does_not_show(self):
        t0 = time.time() - 8 * 3600
        card = {"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-w80", "triage": "working"}
        self.board.windows = [card]
        made = [(0, "我是 proj-dispatcher。照 user 选的 A 做。", "你选了 A，已写进 todo。")] + [
            (m, NO_EVENTS, "照你选的 A 在跑；你选了 A，不用你再定，没有要你定的事。") for m in (30, 45, 60, 75)]
        self.assertEqual(self.rounds(t0, timeline(t0, made), [80]), [])  # a choice made is not a question
        marked = made + [(90, NO_EVENTS, "停在第 2 步。\n\n【等 user 定】换 A 还是 B？"),
                         (100, NO_EVENTS, "还在等。\n\n【等 user 定】换 A 还是 B？")]
        seen = self.rounds(t0, timeline(t0, marked), [95, 105])
        self.assertEqual(seen, [(95, "卡 proj-w80 在问 user（带【等 user 定】，挂着监视器、board 显示在跑）：「换 A 还是 B？」")])
        alone = marked + [(110, NO_EVENTS, "要换成 C 吗\n【等 user 定】")]
        self.assertTrue(self.rounds(t0, timeline(t0, alone), [115])[0][1].endswith("：「要换成 C 吗」"))  # a new question
        card.update(status="idle", triage="completed", triage_reason="在问：要换成 C 吗")
        seen = self.rounds(t0, timeline(t0, alone), [120])
        self.assertEqual(seen, [(120, "卡 proj-w80：在问：要换成 C 吗")])  # the board shows it: scan_cards' line

    def test_idea2todo_is_due_every_interval_and_waits_for_the_last_one(self):
        self.assertIn(f"dispatch.py idea2todo {self.repo}`", self.scan())  # the first round: none has run yet
        self.assertQuiet(self.scan())
        card = {"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-idea2todo-1212-1300", "triage": "working"}
        self.board.windows = [card]
        self.scan()
        self.edit_state(idea2todo=time.time() - scan.IDEA2TODO - 1)
        self.assertQuiet(self.scan())  # the last one is still working
        card.update(status="idle", triage="completed", triage_reason="写完了")
        out = self.scan()
        self.assertIn("idea2todo 到点", out)
        self.assertIn("上一张还在：proj-idea2todo-1212-1300", out)
        self.assertQuiet(self.scan())

    def idea2todo_round(self, hours: float, gap: float = 2 * 3600, note: str = "") -> str:
        """A round `hours` after the last idea2todo card was opened, `gap` seconds after the one before it."""
        runs = os.path.join(self.repo, ".humanize", "runs")
        shutil.rmtree(runs, True)
        os.makedirs(os.path.join(runs, "20261212T210000.000Z-proj-idea2todo-1212-1300"))
        opened = time.time() - hours * 3600
        with open(os.path.join(runs, "20261212T210000.000Z-proj-idea2todo-1212-1300", "epic.jsonl"), "w") as f:
            json.dump({"event": "began", "at": dt.datetime.fromtimestamp(opened, dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                       "task": scan.dispatch.IDEA2TODO_PROMPT.format(me="proj-dispatcher", host="h", note=note)}, f)
        self.edit_state(idea2todo=opened, idea2todo_gap=gap)
        return self.scan()

    def test_idea2todo_waits_twice_as_long_after_each_round_that_added_no_item(self):
        self.scan()
        with open(self.state) as f:
            self.assertEqual(json.load(f)["idea2todo_gap"], 2 * 3600)
        for before, quiet, due in ((2, 3, 4), (4, 7, 8), (8, 7, 8)):
            self.assertNotIn("idea2todo 到点", self.idea2todo_round(quiet + 0.9, before * 3600))
            self.assertIn(f"上一轮没给台账加新条目，隔了 {due} 小时", self.idea2todo_round(due + 0.1, before * 3600))
            with open(self.state) as f:
                self.assertEqual(json.load(f)["idea2todo_gap"], due * 3600)

    def test_idea2todo_is_back_to_two_hours_once_the_user_answered(self):
        self.scan()
        self.assertNotIn("idea2todo 到点", self.idea2todo_round(3.9, 8 * 3600, "user 12-12 13:00「1a」。"))
        self.assertIn("隔了 4 小时", self.idea2todo_round(4.1, 8 * 3600, "user 12-12 13:00「1a」。"))

    def test_idea2todo_is_back_to_two_hours_once_a_round_added_an_item(self):
        self.scan()
        added = LEDGER + "- [ ] **new item E**：do E\n"
        for subject, text, new in (
                ("other work", added, False),  # not the round's commit
                ("idea2todo: claim, reorder", LEDGER.replace("- [ ] **open item A**：do A\n", "")
                 + "- [ ] [认领 s@h 12-12 13:00] **open item A**：do A\n", False),
                ("idea2todo: reword", LEDGER.replace("**open item A**：do A", "**open item A, once B is read**：do A"), False),
                ("idea2todo: done at once", LEDGER + "- [x] **new item E**：did E\n", False),
                ("idea2todo: reword and add", added.replace("**open item A**", "**open item A, once B is read**"), True)):
            with self.subTest(subject):
                git(self.repo, "reset", "-q", "--hard", "origin/main")
                self.write(text)
                self.commit(subject)
                out = self.idea2todo_round(2.1, 8 * 3600)
                (self.assertIn if new else self.assertNotIn)("idea2todo 到点", out)

    def test_idea2todo_is_not_due_in_a_repo_the_fleet_config_pauses(self):
        with mock.patch.dict(scan.dispatch.FLEET, {"dispatch": {"no_idea2todo": {self.repo: "user paused it"}}}):
            self.assertNotIn("idea2todo 到点", self.scan())
        self.assertIn("idea2todo 到点", self.scan())  # taken off the list, it is due again

    def test_a_relay_log_an_open_item_names_is_checked_every_round(self):
        log = os.path.join(self.root, "run", "relay.h1.log")
        os.makedirs(os.path.dirname(log))

        def put(*lines: str):
            with open(log, "a") as f:
                f.write("".join(ln + "\n" for ln in lines))
        put("2026-12-13T10:00:00-08:00 RELAY_START pgid=42 to=proj-dispatcher restart: cd /x; setsid nohup bash "
            "/s/relay-watch.sh /x/watch.sh proj-dispatcher t </dev/null >/dev/null 2>&1 &",
            "2026-12-13T10:10:00-08:00 watch rc=1, 0 lines to send")
        self.write(LEDGER.replace("do A", f"do A；等作业跑完再派（接力日志 `{log}`）"))
        self.commit("todo")
        self.scan()
        self.assertQuiet(self.scan())  # a relay that keeps logging is no news
        put("2026-12-13T10:20:00-08:00 watch rc=1, 1 lines to send", "logs/a.log: Traceback x",
            "2026-12-13T10:20:05-08:00 SEND_FAILED rc=1")
        out = self.scan()
        self.assertIn("接力没发出去（open item A）：这几行照收到了办：logs/a.log: Traceback x", out)
        self.assertQuiet(self.scan())
        old = time.time() - scan.RELAY_QUIET - 60
        os.utime(log, (old, old))
        out = self.scan()
        self.assertIn("接力停了（open item A）", out)
        self.assertIn(f"在 h1 上先 `cd {os.path.dirname(log)}; pgrep -g \"$(cat relay.pgid)\" -f relay-watch.sh", out)
        self.assertIn("再起：cd /x; setsid nohup bash /s/relay-watch.sh /x/watch.sh", out)
        self.assertQuiet(self.scan())  # once until it moves again
        put("2026-12-13T11:00:00-08:00 watch rc=0, 1 lines to send", "DONE: x", "2026-12-13T11:00:01-08:00 SENT",
            "2026-12-13T11:00:01-08:00 RELAY_END done")
        out = self.scan()
        self.assertIn("接力结束（open item A）：2026-12-13T11:00:01-08:00 RELAY_END done", out)
        self.assertNotIn("接力停了", out)
        os.utime(log, (old, old))
        self.assertQuiet(self.scan())  # a relay that ended is not one that stopped
        put("2026-12-13T11:30:00-08:00 RELAY_START pgid=43 to=proj-dispatcher restart: x",
            "2026-12-13T11:40:00-08:00 RELAY_END stopped by TERM")
        out = self.scan()
        self.assertIn("接力被停掉（open item A）", out)
        self.assertNotIn("接力结束", out)
        self.assertNotIn("接力停了", out)
        put("2026-12-13T11:50:00-08:00 RELAY_END stopped by TERM",
            "2026-12-13T11:50:05-08:00 RELAY_START pgid=44 to=proj-dispatcher restart: x")
        self.assertQuiet(self.scan())  # stopped to be started again
        self.write(LEDGER.replace("- [ ] **open item A**", "- [x] **open item A**")
                   .replace("do A", f"do A（接力日志 `{log}`）"))
        self.commit("todo")
        put("2026-12-13T12:00:00-08:00 RELAY_START pgid=43 to=proj-dispatcher restart: x",
            "2026-12-13T12:00:05-08:00 SEND_FAILED rc=1")
        self.assertNotIn("接力", self.scan())  # a done item's relay is no longer read

    def test_a_relay_log_that_cannot_be_read_is_listed_once(self):
        self.write(LEDGER.replace("do A", "do A（接力日志 `/nonexistent/run/relay.h1.log`；相对路径 run/relay.h2.log 不认）"))
        self.commit("todo")
        out = self.scan()
        self.assertIn("接力日志读不到（open item A）：/nonexistent/run/relay.h1.log", out)
        self.assertEqual(out.count("接力日志读不到"), 1)  # the relative path is not taken for one
        self.assertQuiet(self.scan())

    def test_a_relay_log_is_first_read_from_its_last_start_and_a_read_failure_hides_no_stop(self):
        log = os.path.join(self.root, "run", "relay.h1.log")
        os.makedirs(os.path.dirname(log))
        with open(log, "w") as f:
            f.write("2026-12-13T09:00:00-08:00 RELAY_START pgid=40 to=d restart: OLD\n"
                    "2026-12-13T09:00:01-08:00 RELAY_END watch exit 2\n"
                    "2026-12-13T09:05:00-08:00 RELAY_START pgid=41 to=d restart: NEW\n")
        self.write(LEDGER.replace("do A", f"do A（接力日志「{log}」）"))
        self.commit("todo")
        self.assertNotIn("接力结束", self.scan())  # an earlier relay's end in the same directory is not news
        os.rename(log, log + ".away")
        self.assertIn("接力日志读不到", self.scan())
        os.rename(log + ".away", log)
        old = time.time() - scan.RELAY_QUIET - 60
        os.utime(log, (old, old))
        self.assertIn("再起：NEW", self.scan())  # a round that could not read it hides no relay that died meanwhile

    def test_the_lead_watches_each_repos_dispatcher(self):
        side = os.path.join(self.root, "side")
        git(self.root, "init", "-q", "-b", "main", side)
        mine = {"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-dispatcher", "triage": "working"}
        worker = {"key": "h:2", "host": "h", "cwd": self.repo, "name": "proj-w01", "triage": "asking",
                  "triage_reason": "在问：A？"}
        self.board.windows = [mine, worker]
        self.lead(self.repo, side)
        out = self.lead(self.repo, side)
        self.assertIn(f"派单员不在：side-dispatcher（{side}）", out)  # every round until it is opened
        self.assertNotIn("proj-w01", out)  # a repo's other cards are its dispatcher's
        self.board.windows.append({"key": "g:1", "host": "g", "cwd": side, "name": "side-dispatcher",
                                   "triage": "working"})
        self.assertIn("卡 新出现：side-dispatcher", self.lead(self.repo, side))
        mine.update(triage="asking", triage_reason="在问：L12 做不做？")
        out = self.lead(self.repo, side)
        self.assertIn("卡 proj-dispatcher：在问：L12 做不做？", out)
        self.assertRegex(out, r"其余：派单员 2/2 张")
        with mock.patch.dict(scan.dispatch.FLEET, {"dispatch": {"repos": [self.repo, side]}}):
            self.assertQuiet(self.scan("--lead", "--state", self.state + ".lead"))
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                self.scan(self.repo, side)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_the_lead_lists_a_stopped_dispatcher_every_round_until_it_works_again(self):
        card = {"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-dispatcher", "triage": "working",
                "current_task": "派了两张卡"}
        self.board.windows = [card]
        self.lead()
        self.assertQuiet(self.lead())
        for said in ("You've hit your 5-hour limit · resets 3pm", "Not logged in · Please run /login",
                     "API Error: 403 Your role does not include access to this feature. Contact your administrator."):
            card["current_task"] = said
            for _ in range(2):
                self.assertIn("派单员停了：proj-dispatcher（h:1）「" + said[:40], self.lead())
        card["current_task"] = "side 那张停在「Not logged in · Please run /login」，已经换账号重开"
        self.assertQuiet(self.lead())

    def test_a_card_whose_account_is_on_hold_goes_to_the_person_and_is_not_reopened(self):
        side = {"key": "h:2", "host": "h", "cwd": self.repo, "name": "proj-w01", "triage": "working", "current_task": "在读"}
        boss = {"key": "h:1", "host": "h", "cwd": self.repo, "name": "proj-dispatcher", "triage": "working", "current_task": "派了"}
        lead = {"key": "g:7", "host": "g", "cwd": self.repo, "name": "proj-lead", "current_task": "转了一句"}
        self.board.windows = [side, boss, lead]
        with mock.patch.dict(scan.dispatch.FLEET, {"dispatch": {"repos": [self.repo]}}):
            self.scan()
            self.lead()
            said = "Your account is on hold and can't use Claude Code. View details or appeal: https://claude.ai/restricted"
            for w in (side, boss, lead):
                w["current_task"] = said
                self.board.events[w["key"]] = [at(time.time() + 5, "assistant_text", said)]
            out = self.scan()
            for name in ("proj-w01（h）", "proj-lead（g）"):
                self.assertIn(f"账号被停用：{name}「Your account is on hold", out)
            self.assertIn("答复前不重开", out)
            self.assertNotRegex(out, "撞限|停了|dispatch.py auto")
            self.assertQuiet(self.scan())  # once, though each wake makes the card write it again
            out = self.lead()
            self.assertIn("账号被停用：proj-dispatcher（h）", out)
            self.assertNotRegex(out, "派单员停了|proj-w01")
            self.assertQuiet(self.lead())
            self.edit_state(date="2000-01-01")
            self.assertIn("账号被停用：proj-w01", self.scan())  # unanswered: again on the day's first round

    def test_a_dispatcher_lists_a_lead_that_is_gone_or_stopped(self):
        lead = {"key": "g:7", "host": "g", "cwd": self.repo, "name": "proj-lead", "current_task": "转了一句"}
        self.board.windows = [lead]
        with mock.patch.dict(scan.dispatch.FLEET, {"dispatch": {"repos": [self.repo, "/elsewhere/side"]}}):
            self.scan()
            self.assertQuiet(self.scan())
            lead["current_task"] = "Not logged in · Please run /login"
            for _ in range(2):  # every round until it is reopened
                out = self.scan()
                self.assertIn("主派单员停了：proj-lead（g:7）「Not logged in · Please run /login」", out)
            self.assertIn("dispatch.py tl g:7 60 1500`", out)
            self.assertIn(f"dispatch.py auto {self.repo} <派单文件> --name proj-lead --autocompact 180000`", out)
            self.board.windows = [lead, {**lead, "key": "g:8", "name": "proj-lead-2", "current_task": "接手了"}]
            self.assertQuiet(self.scan())  # reopened under a longer name while the old card still had this one
            self.board.windows = []
            self.assertIn("主派单员停了：proj-lead 不在 board 上", self.scan())
            with mock.patch.object(scan, "scan_hosts", lambda *a: {"g"}):
                self.assertQuiet(self.scan())  # its host stopped answering: no telling
        self.assertQuiet(self.scan())  # a fleet that lists no repos has no lead

    def test_a_newly_failed_ci_run_is_reported_once(self):
        runs = [{"databaseId": 2, "name": "ci", "status": "completed", "conclusion": "failure",
                 "headSha": "abcdef1", "createdAt": "2026-11-25T10:00:00Z"},
                {"databaseId": 1, "name": "ci", "status": "completed", "conclusion": "success",
                 "headSha": "1234567", "createdAt": "2026-11-25T09:00:00Z"}]
        git_, run_ = scan.git, scan.run

        def fake_git(*args, **kw):
            return "https://github.com/o/r.git\n" if args[:2] == ("remote", "get-url") else git_(*args, **kw)

        def fake_run(*cmd):
            return subprocess.CompletedProcess(cmd, 0, json.dumps(runs), "") if cmd[0] == "gh" else run_(*cmd)

        with mock.patch.object(scan, "git", fake_git), mock.patch.object(scan, "run", fake_run):
            self.assertIn("CI 红：ci", self.scan())
            self.assertQuiet(self.scan())
            runs.insert(0, dict(runs[0], databaseId=3, conclusion="success"))
            self.assertQuiet(self.scan())
        with mock.patch.object(scan, "git", fake_git), \
                mock.patch.object(scan, "run", lambda *c: subprocess.CompletedProcess(c, 1, "", "gh: not found")):
            out = self.scan()
        self.assertQuiet(out)
        self.assertIn("CI 没读到", out)

    def test_an_edited_skill_is_reread(self):
        self.scan()
        path, kept = os.path.realpath(self.skill), "照旧的一行，足够长。" * 9 + "\n"

        def write(line: str):
            with open(self.skill, "w") as f:
                f.write(kept * 9 + line + "\n")

        def later():
            with open(self.state) as f:
                due = json.load(f)["reload"]
            due["todo-dispatch"]["at"] -= scan.RELOAD_AFTER
            self.edit_state(reload=due)
        write("做完的卡当轮关。")
        self.assertIn(f"SKILL.md 改过，用 Read 整篇读 {path}，这一轮照它做", self.scan())  # all of it is new
        write("做完的卡下一轮再关。")
        out = self.scan()
        self.assertIn("这一轮照它做，不用重调（满 1 小时后扫描再列一次，那时重调）：\n  -做完的卡当轮关。\n  +做完的卡下一轮再关。\n", out)
        self.assertNotIn("照旧的一行", out)
        self.assertQuiet(self.scan())
        later()
        out = self.scan()
        self.assertIn("改过满 1 小时，用 Skill 工具重调一次、带一个参数（例如「循环里重读正文」）", out)
        self.assertIn(f"回来的正文里没有「做完的卡下一轮再关。」、只回一句「已加载」、或没有 Skill 工具，就用 Read 整篇读 {path}", out)
        self.assertQuiet(self.scan())
        with open(self.skill, "w") as f:
            f.write(kept * 9)
        self.assertIn("  -做完的卡下一轮再关。\n", self.scan())
        later()
        self.assertIn("回来的正文里还有「做完的卡下一轮再关。」", self.scan())
        self.edit_state(skills={"todo-dispatch": 1.5})  # the mtime an older scan kept
        self.assertIn(f"用 Read 整篇读 {path}", self.scan())
        later()
        self.assertIn("回来的不是现在这一版", self.scan())

    def test_the_card_table_prints_each_hosts_memory(self):
        log = os.path.join(self.root, "7", time.strftime(scan.board_gpus.gpu_queue.MEMORY_LOG, time.gmtime()))
        os.makedirs(os.path.dirname(log))
        row = {"t": time.time(), "mem": {"MemFree": 40 * 2**20, "MemAvailable": 300 * 2**20}, "psi": {"full_avg10": 0.5},
               "nodes": {"0": {"free_kB": 30 * 2**20}, "1": {"free_kB": 10 * 2**20}}}
        with mock.patch.dict(scan.dispatch.FLEET, {"dispatch": {"homes": os.path.join(self.root, "<NN>")}}):
            self.assertEqual(scan.board_gpus.memory("7"), "not read")  # a host without the log
            for age, want in ((0, "free 40, available 300, PSI full 0.5, free by node 0:30 1:10"), (300, "not read")):
                with open(log, "w") as f:
                    f.write(json.dumps(row | {"t": row["t"] - age}) + "\n")
                self.assertEqual(scan.board_gpus.memory("7"), want)

    def test_the_default_state_file_leaves_the_tree_clean(self):
        self.scan("--todo", "docs/todo.md")
        self.assertQuiet(self.scan("--todo", "docs/todo.md"))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=2).result
    failed = len(result.failures) + len(result.errors)
    print(f"\nPassed: {result.testsRun - failed}, Failed: {failed}")
    sys.exit(0 if result.wasSuccessful() else 1)
