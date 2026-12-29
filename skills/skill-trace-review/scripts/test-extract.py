#!/usr/bin/env python3
"""Offline tests for what extract.py --cost counts per invocation, on transcripts written here.

Run:  python3 skills/skill-trace-review/scripts/test-extract.py   (exit 0 = all pass)
"""
import atexit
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
spec = importlib.util.spec_from_file_location("extract", os.path.join(HERE, "extract.py"))
extract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(extract)
TMP = tempfile.mkdtemp()
atexit.register(shutil.rmtree, TMP, True)


def at(minute: int) -> str:
    return f"2026-12-14T10:{minute:02d}:00.000Z"


def slash(minute: int, skill: str, **row) -> dict:
    return {"type": "user", "timestamp": at(minute), **row,
            "message": {"content": f"<command-message>{skill}</command-message>\n<command-name>/{skill}</command-name>"}}


def said(minute: int, text: str, **row) -> dict:
    return {"type": "user", "timestamp": at(minute), "message": {"content": text}, **row}


def call(minute: int, mid: str, blocks: list | None = None, **usage) -> dict:
    return {"type": "assistant", "timestamp": at(minute),
            "message": {"id": mid, "content": blocks or [{"type": "text", "text": "."}], "usage": usage}}


def session(name: str, rows: list[dict], subagent: list[dict] | None = None) -> list:
    path = os.path.join(TMP, name + ".jsonl")
    for p, rs in ((path, rows), (os.path.join(TMP, name, "subagents", "agent-a.jsonl"), subagent)):
        if rs is not None:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write("\n".join(json.dumps(r) for r in rs) + "\n")
    return [(s, n) for _, s, n in extract.costs(path, rows)]


class Cost(unittest.TestCase):
    def test_an_invocation_spends_its_turn_and_its_subagents_in_that_time(self):
        skill_y = {"type": "tool_use", "name": "Skill", "input": {"skill": "plugin:y"}}
        got = session("s1", [
            slash(1, "x"),
            call(2, "m1", input_tokens=100, output_tokens=10),  # one call, two rows: counted once
            call(3, "m1", input_tokens=100, output_tokens=10),
            said(4, "<task-notification>\n<status>completed</status>", turnOrigin="task_notification"),  # not the user
            call(5, "m2", cache_read_input_tokens=1000),
            call(6, "m3", [skill_y], input_tokens=7),  # x's, not y's: y starts after it
            call(7, "m4", cache_creation_input_tokens=8),
            said(9, "next"),  # the user: both turns end
            call(10, "m5", input_tokens=1000),
        ], subagent=[call(8, "a1", output_tokens=2), call(11, "a2", output_tokens=100)])
        self.assertEqual(got, [("x", 100 + 50 + 100 + 7 + 10 + 10), ("y", 10 + 10)])

    def test_a_scheduled_reinvocation_ends_the_last_one_and_starts_its_own(self):
        got = session("s2", [slash(1, "x"), call(2, "m1", input_tokens=1),
                             slash(3, "x", turnOrigin="scheduled"), call(4, "m2", input_tokens=2)])
        self.assertEqual(got, [("x", 1), ("x", 2)])

    def test_what_is_not_a_user_message(self):
        self.assertTrue(extract.is_human(said(1, "do it")))
        for row in (said(1, "<task-notification>\n<summary>done</summary>"), said(1, "go", isMeta=True),
                    said(1, "This session is being continued", isCompactSummary=True),
                    slash(1, "x", turnOrigin="scheduled")):
            self.assertFalse(extract.is_human(row), row)


class Homes(unittest.TestCase):
    def test_a_host_closed_to_cards_is_still_read(self):
        with tempfile.TemporaryDirectory() as d:
            for h in ("a", "b"):
                os.makedirs(f"{d}/user{h}")
            fleet = {"dispatch": {"homes": f"{d}/user<NN>", "card_hosts": ["a", "c"], "no_card_hosts": {"b": "login expired", "a": ""}}}
            with mock.patch.object(extract, "fleet", lambda: fleet), mock.patch.object(extract, "UNREAD", []):
                self.assertEqual(extract._homes()[:-1], [f"{d}/usera", f"{d}/userb"])
                self.assertEqual(extract.UNREAD, [f"{d}/userc (no such directory here)"])


class ReadByPath(unittest.TestCase):
    def test_a_read_after_cd_into_the_skill_directory_counts(self):
        def reads(command):
            return [skill for skill, _ in extract.invocations(call(1, "m", [{"type": "tool_use", "name": "Bash", "input": {"command": command}}]))]
        self.assertEqual(reads("cd /repo/skills/alpha && cat SKILL.md"), ["alpha"])
        self.assertEqual(reads("cd /repo/skills/alpha/ && ls\ncat SKILL.md; cat ../beta/SKILL.md"), ["alpha", "beta"])
        self.assertEqual(reads("cat SKILL.md"), [])


class Rollout(unittest.TestCase):
    def test_a_fork_does_not_count_its_parents_reads(self):
        def cat(n):
            return {"type": "response_item", "ordinal": n, "timestamp": at(n),
                    "payload": {"type": "custom_tool_call", "input": "cat skills/x/SKILL.md"}}
        turn = {"type": "event_msg", "payload": {"type": "task_started"}}
        rows = [{"type": "session_meta", "payload": {"timestamp": at(5), "cwd": "/fork", "subagent_history_start_ordinal": 4}},
                {"type": "session_meta", "ordinal": 0, "payload": {"timestamp": at(0), "cwd": "/parent"}},
                {**turn, "ordinal": 1}, cat(2), {**turn, "ordinal": 4}, cat(6)]
        start, cwd, turns, reads = extract.rollout("\n".join(json.dumps(r) for r in rows))
        self.assertEqual((start, cwd, turns), (at(5), "/fork", 1))
        self.assertEqual([(t, s, k) for t, s, k, _, _ in reads], [(1, "x", "full")])
        whole = extract.rollout("\n".join(json.dumps(r) for r in rows[1:]))  # a rollout that forked nothing counts all
        self.assertEqual([r[0] for r in whole[3]], [1, 2])


class Calls(unittest.TestCase):
    def setUp(self):
        def ran(n, cmd, out):
            return [{"type": "response_item", "timestamp": at(n), "payload": {"type": "custom_tool_call", "name": "exec", "call_id": str(n), "input": cmd}},
                    {"type": "response_item", "timestamp": at(n), "payload": {"type": "custom_tool_call_output", "call_id": str(n), "output": out}}]
        self.codex = self.write("rollout-1.jsonl", [
            *ran(1, "make", "error: old"), *ran(2, "cat /p/skills/x/SKILL.md", "text"), *ran(3, "digest", "error: refused"), *ran(4, "ls", "a")])
        self.claude = self.write("c.jsonl", [
            call(1, "m1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "make"}}]),
            {"type": "user", "timestamp": at(1), "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "error: old"}]}},
            slash(2, "x"),
            call(3, "m2", [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "ls"}}])])

    def write(self, name, rows):
        path = os.path.join(TMP, name)
        with open(path, "w") as f:
            f.write("\n".join(json.dumps(r) for r in rows))
        return path

    def printed(self, *args):
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            extract.show_calls(list(args))
        return out.getvalue()

    def test_a_call_is_found_by_its_result(self):
        got = self.printed(self.codex, "--grep-result", "refused")
        self.assertIn("digest", got)
        self.assertIn("calls matched: 1 of 4", got)

    def test_counting_after_the_skill_was_read(self):
        got = self.printed(self.codex, self.claude, "--grep-result", "error", "--after", "x", "--count")
        self.assertEqual(got.splitlines(), [f"1 of 3  {self.codex}", f"0 of 1  {self.claude}",
                                            "files with a match: 1 of 2; calls matched: 1"])

    def test_only_what_the_user_typed(self):
        path = self.write("u.jsonl", [
            call(1, "m1", [{"type": "text", "text": "x" * 500 + " a or b?"}]),
            call(2, "m2", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]),
            {"type": "user", "timestamp": at(3), "message": {"content": "<task-notification><status>completed</status></task-notification>"}},
            {"type": "user", "timestamp": at(4), "origin": {"kind": "human"}, "message": {"content": "a"}}])
        self.assertEqual(self.printed(path, "--user").splitlines(),
                         [f"## {path}", "[model] …" + "x" * 392 + " a or b?", f"[user] {at(4)}", "a", ""])

    def test_what_the_user_typed_while_the_model_worked_counts(self):
        def queued(text, **more):
            return {"type": "attachment", "timestamp": at(2), "attachment": {
                "type": "queued_command", "commandMode": "prompt", "prompt": text, "origin": {"kind": "human"}, **more}}
        path = self.write("q.jsonl", [
            queued("stop there"), queued("from a peer", origin={"kind": "peer"}),
            queued("<task-notification>", commandMode="task-notification", origin={"kind": "task-notification"})])
        self.assertEqual(self.printed(path, "--user").splitlines(), [f"## {path}", f"[user] {at(2)}", "stop there", ""])

    def test_a_session_that_never_had_the_skill_is_left_out(self):
        self.assertEqual(self.printed(self.codex, "--after", "y", "--count"), "files with a match: 0 of 0; calls matched: 0\n")


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=2).result
    failed = len(result.failures) + len(result.errors)
    print(f"\nPassed: {result.testsRun - failed}, Failed: {failed}")
    sys.exit(0 if result.wasSuccessful() else 1)
