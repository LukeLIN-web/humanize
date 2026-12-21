#!/usr/bin/env python3
"""Offline tests for failure-signatures.py, on transcripts written here.

Run:  python3 skills/toolchain-trace-audit/scripts/test-failure-signatures.py   (exit 0 = all pass)
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "failure-signatures.py")


def claude(sid, *ran):
    for n, (cmd, out) in enumerate(ran):
        yield {"type": "assistant", "sessionId": sid, "cwd": "/w", "message": {"content": [
            {"type": "tool_use", "id": f"t{n}", "name": "Bash", "input": {"command": cmd}}]}}
        yield {"type": "user", "sessionId": sid, "cwd": "/w", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{n}", "content": out}]}}


def codex(sid, *ran):
    yield {"type": "session_meta", "payload": {"id": sid, "cwd": "/w"}}
    for n, (cmd, out) in enumerate(ran):
        yield {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": f"c{n}", "input": cmd}}
        yield {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": f"c{n}",
                                                    "output": json.dumps([{"type": "text", "text": out}])}}


class Signatures(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.dir = held.name

    def write(self, host, name, rows):
        os.makedirs(f"{self.dir}/{host}", exist_ok=True)
        with open(f"{self.dir}/{host}/{name}.jsonl", "w") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)

    def test_split_by_what_is_missing_and_by_host(self):
        lost = "Traceback\nModuleNotFoundError: No module named 'numpy.core'"
        self.write("a", "s1", claude("s1", ("jq . x", "bash: line 1: jq: command not found"), ("ls", "fine")))
        self.write("b", "s2", claude("s2", ("cat f | jq", "zsh: command not found: jq"), ("python3 x.py", lost)))
        self.write("b", "s3", codex("s3", ("python3 y.py", lost), ("cat note", "it said jq: command not found here")))
        out = subprocess.run([sys.executable, SCRIPT, f"{self.dir}/a", f"{self.dir}/b"],
                             capture_output=True, text=True, check=True).stdout
        self.assertIn(f"[2] {self.dir}/b", out)
        self.assertIn("3 transcripts, 3 sessions", out)
        self.assertRegex(out, r"\n +2  jq  \[1\]1 \[2\]1\n")
        self.assertRegex(out, r"\n +2  numpy  \[2\]2\n")
        self.assertRegex(out, r"ran: (python3 x\.py|python3 y\.py)")
        self.assertNotIn("cat note", out)


if __name__ == "__main__":
    unittest.main()
