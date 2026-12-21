#!/usr/bin/env python3
"""Offline tests for the fleet GPU request protocol and live wait graph."""
import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gpu_queue as q


class Requests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "plan.md"
        self.args = argparse.Namespace(job="task", action="request", repo="project", digest="12345678",
                                       need=[q.scope("a:1:0,1")], minutes=5, missing="build", note="unit")

    def request(self, now):
        with patch.object(q.time, "time", return_value=now):
            return q.update(self.path, "task", self.args)

    def test_retry_handover_and_revocation(self):
        row = self.request(10)
        last = {}
        for repo in (None, None, "project", "elsewhere"):
            keep, out = {}, []
            q.scan(str(self.path), repo, last, keep, out, 400)
            self.assertEqual(len(out), int(repo != "elsewhere"))
            if out:
                self.assertIn("wait exceeds run", out[0])
            last = keep
        self.path.write_text("## \u73b0\u5728\n" + row["grant"])
        self.assertEqual(self.request(500)["state"], "preparing")
        self.args.missing = ""
        ready = self.request(510)
        self.assertEqual((ready["state"], ready["requested"], ready["ready"]), ("granted", 10, 510))
        self.assertEqual(self.request(520)["ready"], 510)
        self.path.write_text("## other\n" + row["grant"])
        self.assertEqual(self.request(530)["state"], "pending")
        self.args.digest = "f" * 12
        with self.assertRaises(ValueError):
            self.request(540)

    def test_decisions_are_scoped_and_unique(self):
        row = self.request(1)
        prefix = "## \u73b0\u5728\n"
        grant = row["grant"]
        block = grant.replace("GRANT", "BLOCK") + " 10 busy"
        for line in (grant + " withdrawn", grant.replace("a:1", "b:1"), grant + "\n" + block):
            self.assertEqual(q.decision(row, prefix + line, 2)[0], "conflict")
        self.assertEqual(q.decision(row, prefix + block, 3)[0], "blocked")
        self.assertEqual(q.decision(row, prefix + block, 10)[0], "due")
        self.args.action = "finish"
        self.args.result = "seven cases"
        self.assertEqual(self.request(10)["state"], "finished")
        self.assertEqual(list(q.requests(self.path)), [])
        keep, out = {}, []
        q.scan(str(self.path), None, {"requests": {"task": []}}, keep, out, 11)
        q.scan(str(self.path), None, keep, {}, out, 12)
        self.assertEqual(out, ["GPU finished task seven cases"])

    def test_launch_derives_scope_and_checks_the_claim_again(self):
        row = self.request(1)
        args = argparse.Namespace(count=1, action="launch", need_gb=10, hold=False, timeout_min=1)
        with patch.object(q.socket, "gethostname", return_value="a"), \
                patch.dict(q.os.environ, CLAUDE_BOARD_DIR=str(self.path.parent)), \
                patch.object(q.subprocess, "check_output", return_value=b"0 1 2 3"), \
                patch.object(q.os, "execv") as start, patch.object(q.os, "execvp") as work:
            q.launch(row, args, ["work"])
            cmd = start.call_args.args[1]
            self.assertEqual(cmd.count("--exclude"), 1)
            self.assertEqual(cmd[cmd.index("--exclude") + 1], "2,3")
            args.action = "execute"
            q.os.environ["CUDA_VISIBLE_DEVICES"] = "3"
            with self.assertRaises(ValueError):
                q.launch(row, args, ["work"])
            work.assert_not_called()
            q.os.environ["CUDA_VISIBLE_DEVICES"] = "1"
            q.launch(row, args, ["work"])
            work.assert_called_once_with("work", ["work"])

    def test_revocation_after_registration_blocks_execution(self):
        self.args.missing = ""
        row = self.request(1)
        self.path.write_text("## \u73b0\u5728\n" + row["grant"])
        self.args.action = "launch"
        self.assertEqual(q.update(self.path, "task", self.args)["state"], "granted")
        self.path.write_text("")
        argv = ["gpu_queue.py", "execute", "task", "--digest", self.args.digest, "--", "work"]
        with patch.dict(q.FLEET, gpu={"plan": str(self.path)}), patch.object(q.sys, "argv", argv), \
                patch.object(q, "launch") as launch:
            self.assertEqual(q.main(), 3)
            launch.assert_not_called()

    def test_head_of_line_needs_only_the_missing_cards(self):
        waiter = {"gpu_request": "first", "registration": "first",
                  "cmd": "gpu_wait.py --ahead --num-gpus 4 -- work"}
        host = {"host": "one", "stale": False, "cards": [{}] * 5,
                "claims": [{"gpu_request": "first", "cuda": [0, 1, 2]}, {"gpu_request": "second", "cuda": [3]}],
                "waiting": [waiter, {"cmd": "gpu_wait.py claim /locks/gpu1.lock 1 -- work"}]}
        other = {"host": "two", "stale": False, "cards": [{}],
                 "claims": [{"gpu_request": "first", "cuda": [0]}],
                 "waiting": [{"gpu_request": "second", "cmd": "gpu_wait.py -- work"}]}
        snap = {"gpus": [host, other]}
        self.assertEqual(list(q.waiters(host)), [waiter])
        alerts = list(q.contention(snap, 10))
        self.assertTrue(any("3/4 claimed, 1 more" in x for x in alerts))
        self.assertFalse(any("cycle" in x for x in alerts))
        waiter["cmd"] = "gpu_wait.py --ahead --num-gpus 4 --exclude 4 -- work"
        self.assertTrue(any("cycle" in x for x in q.contention(snap, 10)))
        waiter["cmd"] = "gpu_wait.py --num-gpus 4 -- work --ahead"
        self.assertEqual(q.claim_progress(host, waiter), (4, 0))

    def test_wait_cycle_and_overbroad_registration(self):
        def host(name, job, waiter):
            return {"host": name, "stale": False, "cards": [{}, {}],
                        "claims": [{"gpu_request": job, "cuda": [0], "started_at": 10}],
                        "waiting": [{"gpu_request": waiter, "started_at": 50, "registration": waiter,
                                      "candidates": None, "cmd": "gpu_wait.py --exclude 1 -- train"}]}
        hosts = [host("h1", "one", "two"), host("h2", "two", "one")]
        alerts = list(q.contention({"gpus": hosts}, 110))
        self.assertTrue(any("cycle" in x for x in alerts))
        self.assertTrue(any("1.0 card-min" in x for x in alerts))
        self.assertTrue(any("scope" in x for x in alerts))
        hosts[0]["waiting"][0]["cmd"] = "gpu_wait.py -- train --exclude 1"
        self.assertFalse(any("cycle" in x for x in q.contention({"gpus": hosts}, 110)))
        hosts[0]["stale"] = True
        self.assertFalse(any("holding" in x for x in q.contention({"gpus": hosts}, 110)))


if __name__ == "__main__":
    unittest.main()
