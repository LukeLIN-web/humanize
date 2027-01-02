#!/usr/bin/env python3
"""Offline tests for the fleet GPU request protocol and live wait graph."""
import argparse
import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import gpu_decide as d
import gpu_queue as q


class Sealed(unittest.TestCase):
    def test_the_files_sealed_packages_check_have_not_changed(self):
        """A sealed launch package checks these bytes before it launches, and a mismatch stops it. Put a change to the
        lead's side in gpu_decide.py. When one of these must change, first ask the lead which packages still wait to
        launch, then update the digest here."""
        for name, digest in (("gpu_queue.py", "92906d7e653c"), ("fleet.py", "a81ad0a65aeb")):
            self.assertEqual(hashlib.sha256(Path(q.__file__).with_name(name).read_bytes()).hexdigest()[:12], digest, name)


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
        self.assertEqual((out[0], len(out)), ("GPU finished task seven cases", 2))
        self.assertRegex(out[1], r"^GPU prune: `python3 /\S+/gpu_queue.py prune`")  # for the lead, who owns the plan
        q.scan(str(self.path), "project", {"requests": {"task": []}}, {}, out, 12)
        self.assertEqual(out[2:], ["GPU finished task seven cases"])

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


class Signing(unittest.TestCase):
    """grant and prune, on a plan in a git repository of its own."""
    PLAN = "# plan\n\n## 主机约束\n- GPU-MEM-FLOOR box7 200\n\n## 现在\n- GPU-LANE box8 0\n\n## 接下来\n- later\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "plan.md"
        self.path.write_text(self.PLAN)
        (self.home / "other.md").write_text("one\n")
        for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "."],
                     ["commit", "-qm", "start"]):
            self.git(*args)
        (self.home / "other.md").write_text("someone is editing\n")
        self.memory(300)
        host = {"host": "7", "stale": False}
        self.free = [0, 2]
        fakes = {"dispatch": types.SimpleNamespace(call=lambda *a: {"gpus": [host]}),
                 "board_gpus": types.SimpleNamespace(free_ordinals=lambda h: self.free)}
        for p in (patch.dict(q.sys.modules, fakes),
                  patch.dict(q.FLEET, gpu={"plan": str(self.path)}, dispatch={"homes": str(self.home / "<NN>")}, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.home), *args], check=True, capture_output=True, text=True).stdout

    def memory(self, gib, age=0, psi=0):
        log = self.home / "7" / time.strftime(q.MEMORY_LOG, time.gmtime())
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps({"t": time.time() - age, "mem": {"MemAvailable": gib * 2**20}, "psi": {"full_avg10": psi}}) + "\n")

    def run_main(self, *argv):
        """(exit code, stdout, stderr) of one command line."""
        out, err = io.StringIO(), io.StringIO()
        module = d if argv[0] in ("grant", "block") else q
        with patch.object(q.sys, "argv", [module.__name__ + ".py", *argv]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = module.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def request(self, job, *more):
        self.assertEqual(self.run_main("request", job, "--repo", "r", "--digest", "12345678", "--need", "box7:1:0,1",
                                       "--minutes", "50", *more)[0], 0)

    def test_grant_signs_in_place_and_commits_only_the_plan(self):
        self.request("job")
        cwd = os.getcwd()
        os.chdir("/")
        self.addCleanup(os.chdir, cwd)
        code, out, err = self.run_main("grant", "job", "--note", "w1 的整场，20:00 前完。", "--why", "first in line", "--reserve", "90")
        self.assertEqual((code, json.loads(out)["state"]), (0, "granted"), err)
        self.assertIn("free CUDA [0], 210 GiB available after the reserve (floor 200)", err)
        head, tail = self.path.read_text().split("- GPU-LANE box8 0\n")
        self.assertRegex(tail, r"^- GPU-GRANT job 12345678 box7:1:0,1 50m\n- 上一行是 w1 的整场，20:00 前完（\d\d-\d\d \d\d:\d\d 签）。跑完两行都删。\n\n## 接下来\n- later\n$")
        self.assertEqual(self.git("show", "--name-only", "--format=%b", "HEAD").split("\n")[0], "first in line")
        self.assertEqual(self.git("status", "--short").split("\n")[0], " M other.md")
        self.assertIn("job is granted", self.run_main("grant", "job", "--note", "again")[2])

    def test_grant_refuses_what_a_machine_can_see_and_changes_nothing(self):
        self.request("late", "--missing", "the image")
        self.free = [2]
        code, _, err = self.run_main("grant", "late", "--note", "n", "--reserve", "101")
        self.assertEqual(code, 2)
        self.assertIn("not signed: missing the image; box7 has 0 of 1 cards free; box7 keeps 199 GiB, floor 200", err)
        self.memory(900, age=q.MEMORY_LOG_S + 60)
        self.assertIn("box7 memory not read", self.run_main("grant", "late", "--early", "--note", "n")[2])
        self.memory(900)
        self.path.write_text(self.PLAN + "- being edited\n")
        self.assertIn("uncommitted edits", self.run_main("grant", "late", "--early", "--note", "n")[2])
        self.assertEqual(self.path.read_text(), self.PLAN + "- being edited\n")
        self.path.write_text(self.PLAN)
        self.assertEqual(json.loads(self.run_main("grant", "late", "--early", "--note", "n")[1])["state"], "preparing")

    def test_grant_prints_the_plans_rows_on_the_host(self):
        named = ["- 7 上同时只起一份服务", "- 4–9 上外人的进程不停", "- box7（四张卡）：只放能续跑的活", "- 5、7 更严"]
        others = ["- 6 是空的", "- 17 和 box70 不发", "- 8–9 冷启要锁", "- 6 每份留 7 GiB，等 7 分钟，12-7 起，见 #7"]
        self.path.write_text(self.PLAN.replace("- GPU-MEM", "\n".join(named + others) + "\n- GPU-MEM"))
        self.git("commit", "-qam", "rows")
        self.request("job")
        code, _, err = self.run_main("grant", "job", "--note", "n")
        self.assertEqual(code, 0, err)
        self.assertEqual([row for row in err.splitlines() if row.startswith("- ")], named)

    def test_grant_takes_the_place_of_a_deferral_and_prune_drops_finished_ones(self):
        for job in ("one", "two", "three"):
            self.request(job)
        self.assertEqual(self.run_main("block", "two", "--minutes", "30", "--reason", "after one")[0], 0)
        for job in ("one", "two"):
            self.assertEqual(self.run_main("grant", job, "--note", job)[0], 0)
        plan = self.path.read_text()
        self.assertNotIn("GPU-BLOCK", plan)
        self.assertEqual([plan.count(f"上一行是 {j}") for j in ("one", "two")], [1, 1])
        self.assertEqual(self.run_main("prune")[1], "nothing to prune\n")
        self.run_main("finish", "one", "--digest", "12345678")
        self.run_main("finish", "three", "--digest", "12345678")  # it never had a line
        gone = self.run_main("prune")[1].splitlines()
        self.assertEqual([gone[0].split()[1:3], gone[1][:7], len(gone)], [["GPU-GRANT", "one"], "- 上一行是 ", 2])
        self.assertEqual(self.path.read_text(), plan.replace("\n".join(gone) + "\n", ""))
        self.assertEqual(self.git("show", "--name-only", "--format=%b", "HEAD").split(), ["one", "plan.md"])

    def test_block_defers_several_in_one_commit_and_renews_each_with_its_own_reason(self):
        for job in ("one", "two", "three"):
            self.request(job)
        self.assertEqual(self.run_main("block", "one", "--minutes", "1", "--reason", "等 甲 退卡")[0], 0)
        self.assertEqual(self.run_main("block", "two", "--minutes", "1", "--reason", "after one")[0], 0)
        head, plan = self.git("rev-parse", "HEAD"), self.path.read_text()
        self.assertEqual(plan.split("- GPU-LANE box8 0\n")[1].split("\n## ")[0].count("GPU-BLOCK"), 2)  # in the active section
        for more, says in ((("three",), "three has no reason to keep"), (("nosuch",), "unknown request"),
                           (("two", "after two"), "not a job slug: after two")):  # the last: a reason without --reason
            code, _, err = self.run_main("block", "one", *more, "--minutes", "60")
            self.assertEqual((code, says in err), (2, True), err)
        self.assertEqual(self.run_main("block", "one", "--minutes", "60", "a reason")[0], 2)
        self.assertEqual((self.git("rev-parse", "HEAD"), self.path.read_text()), (head, plan))  # none of them, not some
        later = time.time() + 3600
        keep, out = {}, []
        with patch.object(q.time, "time", return_value=later):
            q.scan(str(self.path), None, {}, keep, out, later)
        renew = next(d.renewal(keep["requests"]))
        self.assertEqual(list(d.renewal({"one": ["blocked", "x", "", ""]})), [])
        self.assertRegex(renew, r"`python3 /\S+/gpu_decide\.py block one two --minutes M`")
        code, out, err = self.run_main("block", "one", "two", "--minutes", "600")
        self.assertEqual(code, 0, err)
        self.assertEqual([line.split(None, 7)[2::5] for line in out.splitlines()], [["one", "等 甲 退卡"], ["two", "after one"]])
        self.assertEqual(self.path.read_text().count("GPU-BLOCK"), 2)
        self.assertEqual(self.git("rev-list", "--count", f"{head.strip()}..HEAD").strip(), "1")
        self.assertEqual(self.git("show", "--name-only", "--format=%b", "HEAD").split(), ["one", "two", "理由没变", "plan.md"])
        self.assertEqual(self.git("status", "--short").split("\n")[0], " M other.md")
        self.assertEqual(json.loads(self.run_main("status", "two")[1])["state"], "blocked")

    def test_block_takes_back_a_grant_until_it_is_claimed(self):
        self.request("job")
        self.run_main("grant", "job", "--note", "w1")
        self.assertIn("job has no reason to keep", self.run_main("block", "job", "--minutes", "9")[2])
        self.assertEqual(self.run_main("block", "job", "--minutes", "9", "--reason", "box7 is down")[0], 0)
        self.assertNotRegex(self.path.read_text(), "GPU-GRANT|上一行是")
        self.run_main("grant", "job", "--note", "w1")
        with patch.dict(q.os.environ, GPU_REQUEST_ID="job"):
            q.update(self.path, "job", argparse.Namespace(action="execute", digest="12345678"))
        self.assertIn("job is claimed", self.run_main("block", "job", "--minutes", "9", "--reason", "x")[2])

    def test_grant_prints_the_memory_peaks_still_to_come_and_refuses_under_pressure(self):
        self.request("one", "--note", "mem-gb=90, measured")
        self.request("two")
        self.request("three", "--note", "w3, mem-gb=60")
        for job in ("one", "two"):
            self.assertEqual(self.run_main("grant", job, "--note", job)[0], 0)
        self.memory(300, psi=d.PSI_FULL)
        self.assertEqual(self.run_main("grant", "three", "--early", "--note", "n")[0], 2)  # no option signs under pressure
        code, _, err = self.run_main("grant", "three", "--note", "n")
        self.assertEqual(code, 2)
        self.assertIn("not signed: box7 is short of memory now, PSI full 5", err)
        self.assertIn("box7: host memory peak of this request 60 GiB; signed there and not claimed yet: 90 GiB "
                      "(one 90 GiB, two not given)", err)
        with patch.dict(q.os.environ, GPU_REQUEST_ID="one"):
            q.update(self.path, "one", argparse.Namespace(action="execute", digest="12345678"))
        self.memory(300)
        code, _, err = self.run_main("grant", "three", "--note", "n")
        self.assertEqual(code, 0, err)
        self.assertIn("not claimed yet: 0 GiB (two not given)", err)


if __name__ == "__main__":
    unittest.main()
