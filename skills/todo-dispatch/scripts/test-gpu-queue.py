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

    def request(self, now, job="task", **changes):
        args = argparse.Namespace(**{**vars(self.args), "job": job, **changes})
        with patch.object(q.time, "time", return_value=now):
            return q.update(self.path, job, args)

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
        args = argparse.Namespace(count=1, action="launch", need_gb=10, hold=False, timeout_min=1, avoid=[])
        with patch.object(q.socket, "gethostname", return_value="a"), \
                patch.dict(q.os.environ, CLAUDE_BOARD_DIR=str(self.path.parent)), \
                patch.object(q.subprocess, "check_output", return_value=b"0 1 2 3"), \
                patch.object(q.os, "execv") as start, patch.object(q.os, "execvp") as work:
            q.launch(row, args, ["work"])
            cmd = start.call_args.args[1]
            self.assertEqual(cmd.count("--exclude"), 1)
            self.assertEqual(cmd[cmd.index("--exclude") + 1], "2,3")
            args.avoid = [0]
            q.launch(row, args, ["work"])
            cmd = start.call_args.args[1]
            self.assertEqual(cmd[cmd.index("--exclude") + 1], "0,2,3")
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

    LANES = "## \u73b0\u5728\n- GPU-LANE a 0,1,2\n- GPU-LANE b 0\n"

    def claim(self, now, job="task", **changes):
        with patch.dict(q.os.environ, GPU_REQUEST_ID=job):
            return self.request(now, job, action="execute", **changes)

    def test_lane_grants_small_requests_one_per_repo(self):
        self.args.missing = ""
        self.path.write_text(self.LANES)
        first = self.request(100)
        self.assertEqual((first["state"], first["reason"], first["granted"]), ("granted", "lane", 100))
        self.assertEqual(self.request(101, "second")["reason"], "lane taken by task")
        self.assertEqual(self.request(102, "third", repo="elsewhere")["state"], "granted")
        self.request(103, "third", action="finish", repo="elsewhere")
        self.assertEqual(self.request(104, "fourth", repo="elsewhere")["state"], "granted")
        end = 100 + 60 * self.args.minutes + q.LANE_KILL_S
        self.assertEqual(self.request(end - 1, "second")["state"], "pending")
        self.assertEqual(self.request(end, "second")["state"], "granted")
        self.assertEqual(self.request(end + 1)["reason"], "lane taken by second")
        self.assertEqual(self.claim(end + 2)["state"], "pending")

    def test_a_claim_keeps_its_lane_until_its_time_runs_out(self):
        self.args.missing = ""
        self.path.write_text(self.LANES)
        self.request(0)
        self.assertEqual(self.claim(100)["claimed"], 100)
        end = 100 + 60 * self.args.minutes + q.LANE_KILL_S
        self.assertEqual(self.request(end - 1, "second")["reason"], "lane taken by task")
        self.path.write_text("")
        self.assertEqual(self.claim(end - q.LANE_KILL_S - 2)["state"], "granted")
        self.path.write_text(self.LANES)
        self.assertEqual(self.request(end - q.LANE_KILL_S - 1, missing="next phase")["state"], "preparing")
        self.assertEqual(self.request(end - q.LANE_KILL_S)["reason"], "lane time used")
        self.assertEqual(self.request(end, "second")["state"], "granted")

    def test_closing_the_lane_drops_unclaimed_grants(self):
        self.args.missing = ""
        self.path.write_text(self.LANES)
        self.request(0)
        self.path.write_text("")
        self.assertEqual(self.request(1)["state"], "pending")
        self.path.write_text(self.LANES)
        self.assertEqual(self.request(2, "second")["state"], "granted")
        self.assertEqual(self.request(3)["reason"], "lane taken by second")

    def test_decision_lines_override_the_lane(self):
        self.args.missing = ""
        self.path.write_text(self.LANES)
        row = self.request(0)
        block = row["grant"].replace("GRANT", "BLOCK") + " 99 busy"
        for line, state in ((row["grant"], "granted"), (block, "blocked")):
            self.path.write_text(self.LANES + line + "\n")
            self.assertEqual(self.request(1)["state"], state)
            self.assertNotEqual(self.request(1)["reason"], "lane")

    def test_a_request_that_ran_on_a_decision_line_does_not_get_the_lane(self):
        self.args.missing = ""
        row = self.request(0)
        self.path.write_text(self.LANES + row["grant"] + "\n")
        self.claim(1)
        self.path.write_text(self.LANES)
        self.assertEqual(self.request(2)["state"], "pending")
        self.assertNotIn("lane", self.request(3))

    def test_lane_refuses_big_or_outside_requests(self):
        lanes = "## \u73b0\u5728\n- GPU-LANE a 0,1,2\n"
        cases = (dict(minutes=q.LANE_MINUTES + 1), dict(missing="build"), dict(need=[q.scope("a:3:0,1,2")]),
                 dict(need=[q.scope("a:1:2,3")]), dict(need=[q.scope("a:1:0"), q.scope("b:1:0")]))
        for i, case in enumerate(cases):
            for plan in (lanes, lanes.replace("\u73b0\u5728", "other")):
                self.path.write_text(plan)
                self.assertEqual(self.request(1, f"job{i}", **{"missing": "", **case})["state"], "pending", case)
        bad = ("- GPU-LANE a 0,1 opened for smoke tests", "- GPU-LANE a 0,\uff0c1")
        self.path.write_text(lanes.replace("- GPU-LANE a 0,1,2", "\n".join(bad)))
        self.assertEqual(self.request(1, missing="")["state"], "pending")
        out, keep = [], {}
        q.scan(str(self.path), None, {}, keep, out, 2)
        q.scan(str(self.path), None, keep, {}, out, 3)
        self.assertEqual([x for x in out if "lane lines" in x], ["GPU lane lines ignored, use - GPU-LANE HOST CUDA,CUDA: "
                                                             + " | ".join(bad)])

    def test_a_lane_job_is_stopped_when_its_time_runs_out(self):
        self.args.missing = ""
        self.path.write_text(self.LANES)
        self.request(1)
        self.claim(1)
        self.path.write_text(self.LANES + "- GPU-GRANT other 12345678 a:1:0,1 5m\n")
        self.request(2, "other")
        args = argparse.Namespace(count=1, action="execute")
        with patch.object(q.socket, "gethostname", return_value="a"), patch.object(q.time, "time", return_value=61), \
                patch.dict(q.os.environ, CUDA_VISIBLE_DEVICES="1"), \
                patch.object(q.os, "execvp", side_effect=SystemExit) as work:
            for job, command in (("task", ["timeout", "--kill-after=60", "240s", "work"]), ("other", ["work"])):
                with self.assertRaises(SystemExit):
                    q.launch(self.claim(61, job), args, ["work"])
                work.assert_called_with(command[0], command)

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
