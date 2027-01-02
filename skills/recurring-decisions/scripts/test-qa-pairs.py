#!/usr/bin/env python3
"""Offline tests for qa_pairs.py, on homes and sessions written here.

Run:  python3 skills/recurring-decisions/scripts/test-qa-pairs.py   (exit 0 = all pass)
"""
import atexit
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    import yaml  # noqa: F401  (extract.py needs it only to read a fleet config)
except ImportError:
    sys.modules["yaml"] = types.ModuleType("yaml")
spec = importlib.util.spec_from_file_location("qa_pairs", os.path.join(HERE, "qa_pairs.py"))
qa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qa)
TMP = tempfile.mkdtemp()
atexit.register(shutil.rmtree, TMP, True)
ASK = "1. Which arm?\na (recommended) the first; b the second.\n\n【等 user 定】"
DONE = "交接已写完，可以关卡"


def write(path: str, rows: list[dict]) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    return path


def rollout(home: str, uid: str, said: list[tuple[str, str]], **meta) -> str:
    rows = [{"type": "session_meta", "timestamp": "2026-12-20T10:00:00.000Z",
             "payload": {"id": uid, "cwd": "/work/my.repo", "source": "cli"} | meta}]
    for i, (role, text) in enumerate(said):
        rows.append({"type": "response_item", "timestamp": f"2026-12-20T10:{i + 1:02d}:00.000Z",
                     "payload": {"type": "message", "role": role, "content": [{"type": "text", "text": text}]}})
    return write(f"{home}/.codex/sessions/2026/12/20/rollout-2026-12-20T10-00-00-{uid}.jsonl", rows)


def claude(home: str, sid: str, said: list[tuple[str, str]], name: str = "") -> str:
    return write(f"{home}/.claude/projects/-work-my-repo/{sid}.jsonl", [{"type": "agent-name", "agentName": name}] + [
        {"type": role, "timestamp": f"2026-12-20T11:{i:02d}:00.000Z", "cwd": "/work/my.repo",
         "message": {"content": [{"type": "text", "text": text}]}} for i, (role, text) in enumerate(said)])


class Case(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(dir=TMP)
        self.other = tempfile.mkdtemp(dir=TMP)
        patch = mock.patch.object(qa.extract, "homes", lambda: [self.home, self.other])
        patch.start()
        self.addCleanup(patch.stop)
        qa.codex_meta.cache_clear()

    def run_main(self, *argv: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            qa.main(list(argv))
        return out.getvalue()


class Codex(Case):
    def test_an_interactive_session_gives_its_pairs(self):
        rollout(self.home, "01a28707-7823-7aaa", [("user", "# AGENTS.md instructions for /work"), ("user", "go"),
                                                  ("assistant", ASK), ("user", "a")])
        run = os.path.join(TMP, "one", "2026-12-21T000000")
        self.run_main(run, "--since", "2026-12-20T00:00:00Z")
        with open(os.path.join(run, "pairs.jsonl"), encoding="utf-8") as f:
            rows = [json.loads(line) for line in f]
        self.assertEqual([(r["u"], r["sid"], r["proj"]) for r in rows], [("a", "01a28707-7823", "-work-my-repo")])
        self.assertIn("Which arm?", rows[0]["q"])
        self.assertEqual(rows[0]["wait_min"], 1)

    def test_a_correction_sent_before_the_model_speaks_stays_in_the_answer(self):
        path = claude(self.home, "s1", [("assistant", ASK), ("user", "b"), ("user", "a"), ("assistant", "a it is."),
                                        ("user", "thanks")])
        self.assertEqual([p["u"] for p in qa.pairs(path, 0)], ["b\na"])

    def test_headless_runs_and_subagents_are_skipped(self):
        for uid, source in (("01a-exec", "exec"), ("01a-sub", {"subagent": {"thread_spawn": {}}})):
            rollout(self.home, uid, [("assistant", ASK), ("user", "a")], source=source)
        self.assertEqual(qa.transcripts(0, ""), [])

    def test_project_matches_the_cwd(self):
        path = rollout(self.home, "01a-proj", [("assistant", ASK)])
        self.assertEqual(qa.transcripts(0, "", "my-repo$"), [path])
        self.assertEqual(qa.transcripts(0, "", "another"), [])


class Asked(unittest.TestCase):
    def test_a_question_above_a_bare_mark_is_found(self):
        for end in ("", f"\n\n{DONE}", f"\n\n{DONE}。"):
            self.assertIn("Which arm?", qa.asked(ASK + end)[0])
            self.assertIn("Which arm?", qa.excerpt("x" * 50 + ASK + end))

    def test_a_question_after_the_mark_starts_at_the_mark(self):
        text = f"Report.\n\n【等 user 定】Which arm?\n\n{DONE}"
        self.assertTrue(qa.asked(text)[0].startswith("【等 user 定】Which arm?"))

    def test_a_question_starts_at_its_heading(self):
        for head in ("## 7. 等你定的", "**7. 等 user 的事**"):
            text = f"# Report\n| a | b |\n{head}\n**1. Which arm?**\nLong story.\n**2. Which seed?**\na or b\n【等 user 定】1 and 2"
            self.assertTrue(qa.asked(text)[0].startswith(head), head)
        self.assertTrue(qa.asked(f"# Report\n## Results\n{ASK}")[0].startswith("## Results"))

    def test_no_mark_no_question(self):
        self.assertEqual(qa.asked(f"All done.\n{DONE}"), ("", ""))


class Pending(Case):
    def test_only_the_newest_round_and_those_the_user_talked_in(self):
        claude(self.home, "old", [("user", "go"), ("assistant", ASK)], "my-repo-idea2todo-1220-0100")
        claude(self.home, "talked", [("user", "go"), ("assistant", "x"), ("user", "why?"), ("assistant", ASK)],
               "my-repo-idea2todo-1220-0200")
        claude(self.home, "new", [("user", "go")] * 5 + [("assistant", ASK)], "my-repo-idea2todo-1220-0300")
        claude(self.home, "card", [("user", "go"), ("assistant", ASK)], "my-repo-w12")
        out = self.run_main("--pending", "--hours", "1")
        self.assertEqual([sid in out for sid in ("  old", "  talked", "  new", "  card")], [False, True, True, True])
        self.assertIn("3 sessions waiting; 1 older idea2todo rounds not listed", out)

    def test_a_session_with_no_new_question_gets_one_line(self):
        claude(self.home, "s1", [("assistant", "## Old ones\nlong story\n【等 user 定】没有新问题，旧的只剩账号")])
        out = self.run_main("--pending", "--hours", "1")
        self.assertIn("旧的只剩账号", out)
        self.assertNotIn("long story", out)


class Relayed(unittest.TestCase):
    def test_other_sessions_and_loops_are_not_the_user(self):
        def typed(text):
            return qa.typed_text({"type": "user", "message": {"content": text}})
        for text in ("我是 my-repo-dispatcher（host）。接着派给你", "my-repo-w12（#7）交接后关卡", "todo dispatch（每 30 分钟）",
                     "派单员补一句：不用卡", "my-repo-lead：放行", "我是 sweep 的会话，两件都做完了",
                     "已由 codex:01a2b3c4-d5e6-7f01 认领", "请改签 my-repo-sweep", "card 7 MemFree 210 GB",
                     "sweep 有事或跑完 DONE: bash check.sh", "my2repo-sweep-host-0c1d2e3f4a 已登"):
            self.assertIsNone(typed(text), text)
        for text in ("a", "todo 里加一条", "my-repo 这个仓库怎么还没好", "b, 不要问我",
                     "发, 你看 https://example.com/issues/3#issuecomment-7690000044",
                     "看 https://example.com/artifact/0c1d2e3f-4a5b-6c7d-8e9f-0a1b2c3d4e5f", "session-0c1d2e3f-4a5b-6c7d-8e9f-0a1b2c3d4e5f"):
            self.assertEqual(typed(text), text)


class Rounds(Case):
    def test_what_the_user_typed_while_the_model_worked_counts(self):
        def queued(kind):
            return qa.typed_text({"type": "attachment", "attachment": {
                "type": "queued_command", "prompt": "take b", "origin": {"kind": kind}}})
        self.assertEqual(queued("human"), "take b")
        self.assertIsNone(queued("peer"))
        self.assertIsNone(queued("task-notification"))

    def test_the_last_round_of_any_host_sets_the_cutoff(self):
        write(f"{self.other}/tmp/recurring-decisions/2026-12-12/pairs.jsonl", [{"ts": "2026-12-12T15:45"}])
        open(f"{self.other}/tmp/recurring-decisions/2026-12-12/report.md", "w").close()
        claude(self.home, "s1", [("assistant", ASK), ("user", "b")])
        out = self.run_main(f"{self.home}/tmp/recurring-decisions/2026-12-21T000000")
        self.assertRegex(out, r"pairs after 2026-12-12T15:45 \(.*/2026-12-12/pairs.jsonl\)")

    def test_too_few_chunks_leave_nothing_behind(self):
        claude(self.home, "s1", [("assistant", ASK), ("user", "b")])
        run = f"{self.home}/tmp/recurring-decisions/2026-12-21T000000"
        self.assertIn("nothing written", self.run_main(run, "--min-chunks", "2"))
        self.assertFalse(os.path.exists(run))
        self.assertIn("1 chunks in", self.run_main(run, "--min-chunks", "1"))
        self.assertEqual(sorted(os.listdir(run)), ["chunk-0.jsonl", "pairs.jsonl"])

    def test_a_round_running_on_another_host_is_refused(self):
        write(f"{self.other}/tmp/recurring-decisions/2026-12-21T000000/pairs.jsonl", [{"ts": "2026-12-21T00:00"}])
        with self.assertRaises(SystemExit) as stop:
            self.run_main(f"{self.home}/tmp/recurring-decisions/2026-12-21T003000")
        self.assertEqual(stop.exception.code, 3)


if __name__ == "__main__":
    unittest.main()
