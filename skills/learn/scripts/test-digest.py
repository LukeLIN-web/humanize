#!/usr/bin/env python3
"""Offline tests for digest.py on a Claude transcript and a Codex rollout written here.

Run:  python3 skills/learn/scripts/test-digest.py   (exit 0 = all pass)
"""
import difflib
import importlib.util
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

DIGEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "digest.py")
_spec = importlib.util.spec_from_file_location("digest", DIGEST)
digest = importlib.util.module_from_spec(_spec)
sys.modules["digest"] = digest
_spec.loader.exec_module(digest)
NEEDS_NO_HMZ = unittest.skipIf(importlib.util.find_spec("hmz"), "this Python has hmz")
CLAUDE = "11111111-2222-4333-8444-555555555555"
CODEX = "01a20000-0000-7000-8000-000000000001"


def at(minute: int) -> str:
    return f"2026-12-14T10:{minute:02d}:00.000Z"


def write(path: Path, records: list) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def row(ordinal: int, minute: int, kind: str, **payload) -> dict:
    return {"timestamp": at(minute), "ordinal": ordinal, "type": kind, "payload": payload}


def message(role: str, text: str) -> dict:
    return {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}


def tokens(total: int, cached: int, output: int) -> dict:
    return {"type": "token_count", "info": {"total_token_usage": {
        "input_tokens": total, "cached_input_tokens": cached, "cache_write_input_tokens": 0, "output_tokens": output}}}


class Digest(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.home = Path(held.name)

    def run_digest(self, *args, **env):
        # No hmz on PATH or in this home: what is tested here is read without it.
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", **env}
        return subprocess.run([sys.executable, "-I", DIGEST, *args], capture_output=True, text=True, env=env)

    def rollout(self, home: Path, first: int = 0) -> Path:
        old = [] if not first else [row(1, 1, "response_item", **message("user", "what the parent was asked")),
                                    row(2, 1, "event_msg", **tokens(900, 0, 90))]
        meta = {"id": CODEX, "timestamp": at(2), "cwd": "/work/here"}
        if first:
            meta["subagent_history_start_ordinal"] = first
        return write(home / f"sessions/2026/12/14/rollout-2026-12-14T02-02-00-{CODEX}.jsonl", [
            row(0, 2, "session_meta", **meta), *old,
            row(10, 2, "response_item", **message("user", "# AGENTS.md instructions\nrules")),
            row(11, 2, "response_item", **message("user", "<environment_context>x</environment_context>")),
            row(12, 3, "turn_context", model="some-model"),
            row(13, 3, "response_item", **message("user", "fix the parser")),
            row(14, 4, "event_msg", **tokens(100, 40, 5)),
            row(15, 5, "event_msg", **tokens(100, 40, 5)),
            row(16, 6, "response_item", **message("assistant", "done")),
            row(17, 6, "event_msg", **tokens(300, 190, 12)),
            row(18, 8, "response_item", **message("user", "no, keep the old flag")),
            row(19, 9, "event_msg", type="turn_aborted", reason="interrupted"),
        ])

    def check_codex(self, done):
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("task (14 chars): fix the parser", done.stdout)
        self.assertIn("workspace: `/work/here`", done.stdout)
        self.assertIn("tokens: input 110, cache read 190, cache write 0, output 12", done.stdout)
        self.assertIn("2m00s after the last reply] no, keep the old flag", done.stdout)
        self.assertIn("interrupted at lines", done.stdout)
        self.assertNotIn("AGENTS.md", done.stdout)

    def test_codex_by_session_id(self):
        self.rollout(self.home / ".codex")
        self.check_codex(self.run_digest(CODEX))

    def test_codex_home_and_path(self):
        log = self.rollout(self.home / "elsewhere")
        self.check_codex(self.run_digest(CODEX, CODEX_HOME=str(self.home / "elsewhere")))
        self.check_codex(self.run_digest(str(log)))

    def test_codex_fork_leaves_out_the_parent(self):
        self.rollout(self.home / ".codex", first=10)
        done = self.run_digest(CODEX)
        self.assertNotIn("what the parent was asked", done.stdout)
        self.assertIn("task (14 chars): fix the parser", done.stdout)

    @NEEDS_NO_HMZ
    def test_a_section_that_was_not_read_says_so(self):
        self.rollout(self.home / ".codex")
        done = self.run_digest(CODEX, "--only", "sent back")
        self.assertIn("Unavailable:", done.stdout)

    def test_only_the_wanted_sections_are_computed(self):
        info = digest.read_source(str(self.rollout(self.home / ".codex")))
        with mock.patch.object(digest, "rollout_prompts", side_effect=AssertionError("computed")):
            text = digest.digest(info, 10, 3, 3, False, ("sent back", "sessions"))
            self.assertEqual([line.split(" (")[0] for line in text.splitlines() if line.startswith("## ")],
                             ["## Sessions", "## Sent back without progress"])
            with self.assertRaises(AssertionError):
                digest.digest(info, 10, 3, 3, False, ("",))

    def test_near_verbatim_groups(self):
        draw = random.Random(0)
        texts = ["".join(draw.choice("ab cd/-") for _ in range(draw.randint(5, 40))) for _ in range(12)]
        commands = [(text[:i] + draw.choice("abx") + text[i + 1:], n)
                    for n in range(200) for text in [draw.choice(texts)] for i in [draw.randrange(len(text))]]
        plain = []  # the definition, each command against every group's first
        for item in commands:
            key = digest.normalized(item[0])
            for group in plain:
                head = digest.normalized(group[0][0])
                if head == key or (abs(len(head) - len(key)) < 0.2 * max(len(head), 1)
                                   and difflib.SequenceMatcher(None, head, key).ratio() >= 0.9):
                    group.append(item)
                    break
            else:
                plain.append([item])
        self.assertTrue(1 < len(plain) < len(commands))
        self.assertEqual(digest.near_verbatim(commands), plain)

    def test_unread_source_fails(self):
        done = self.run_digest("no-such-session")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("no-such-session", done.stderr)
        for name in (f"rollout-x-{CODEX}.jsonl", f"{CLAUDE}.jsonl"):
            self.assertNotEqual(self.run_digest(str(write(self.home / name, []))).returncode, 0, name)

    def test_claude_transcript(self):
        write(self.home / f".claude/projects/-work-here/{CLAUDE}.jsonl", [
            {"type": "user", "timestamp": at(1), "cwd": "/work/here", "origin": {"kind": "human"}, "promptId": "p1",
             "message": {"role": "user", "content": "fix the parser"}},
            {"type": "assistant", "timestamp": at(2), "requestId": "r1", "message": {
                "id": "m1", "model": "some-model", "content": [{"type": "text", "text": "done"}],
                "usage": {"input_tokens": 7, "output_tokens": 3}}},
        ])
        done = self.run_digest(CLAUDE)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("task (14 chars): fix the parser", done.stdout)
        self.assertIn("tokens: input 7, cache read 0, cache write 0, output 3", done.stdout)

    def test_a_failed_codex_call_is_seen(self):
        def ran(output):
            return SimpleNamespace(args={"output": output})
        head = "Script completed\nWall time 0.3 seconds\nOutput:\n\n"
        failed = ran(head + '["a",{"chunk_id":"6","exit_code":1,"output":"one\\nAssertionError: no\\n"}]')
        self.assertTrue(digest.is_failed(failed))
        self.assertEqual(digest.failure(failed), ("exception", "AssertionError: no"))
        self.assertTrue(digest.is_failed(ran("Script failed\nWall time 0.1 seconds\nOutput:\n\nx is not defined")))
        for fine in (head + '{"exit_code":0,"output":"a log says \\"exit_code\\":1"}', 'a file with "exit_code":1', None):
            self.assertFalse(digest.is_failed(ran(fine)), fine)

    @NEEDS_NO_HMZ
    def test_starts_again_with_the_python_hmz_names(self):
        marker = self.home / "ran"
        python = self.home / "python-of-hmz"
        python.write_text(f"#!/bin/sh\necho \"$@\" > {marker}\nexec {sys.executable} \"$@\"\n")
        python.chmod(0o755)
        command = self.home / ".local/bin/hmz"
        command.parent.mkdir(parents=True)
        command.write_text(f"#!{python}\n")
        self.rollout(self.home / ".codex")
        self.check_codex(self.run_digest(CODEX))
        self.assertIn(CODEX, marker.read_text())


if __name__ == "__main__":
    unittest.main()
