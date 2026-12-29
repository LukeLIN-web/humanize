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


def claude(home: str, sid: str, said: list[tuple[str, str]]) -> str:
    return write(f"{home}/.claude/projects/-work-my-repo/{sid}.jsonl", [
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
            self.assertIn("Which arm?", qa.asked(ASK + end))
            self.assertIn("Which arm?", qa.excerpt("x" * 50 + ASK + end))

    def test_a_question_after_the_mark_starts_at_the_mark(self):
        text = f"Report.\n\n【等 user 定】Which arm?\n\n{DONE}"
        self.assertTrue(qa.asked(text).startswith("【等 user 定】Which arm?"))

    def test_no_mark_no_question(self):
        self.assertEqual(qa.asked(f"All done.\n{DONE}"), "")


class Relayed(unittest.TestCase):
    def test_other_sessions_and_loops_are_not_the_user(self):
        def typed(text):
            return qa.typed_text({"type": "user", "message": {"content": text}})
        for text in ("我是 my-repo-dispatcher（host）。接着派给你", "my-repo-w12（#7）交接后关卡", "todo dispatch（每 30 分钟）",
                     "派单员补一句：不用卡", "my-repo-lead：放行"):
            self.assertIsNone(typed(text), text)
        for text in ("a", "todo 里加一条", "my-repo 这个仓库怎么还没好", "b, 不要问我"):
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

    def test_a_round_running_on_another_host_is_refused(self):
        write(f"{self.other}/tmp/recurring-decisions/2026-12-21T000000/pairs.jsonl", [{"ts": "2026-12-21T00:00"}])
        with self.assertRaises(SystemExit) as stop:
            self.run_main(f"{self.home}/tmp/recurring-decisions/2026-12-21T003000")
        self.assertEqual(stop.exception.code, 3)


if __name__ == "__main__":
    unittest.main()
