#!/usr/bin/env python3
"""Offline tests for wake.py: a throwaway git repo with a ledger, a fake board (dispatch.call
patched) holding the dispatcher's card, and gh patched to a fixed list of closed issues and
blocking edges. Each test checks one thing: what makes it type into the card, and what does not.

Run:  python3 skills/todo-dispatch/scripts/test-wake.py   (exit 0 = all pass)
"""
import atexit
import io
import os
import shutil
import subprocess
import sys
import tempfile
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
                  CLAUDE_BOARD_URL="http://127.0.0.1:1")
try:
    import yaml  # noqa: F401
except ImportError:
    sys.modules["yaml"] = types.ModuleType("yaml")
sys.path.insert(0, HERE)
import wake  # noqa: E402

LEDGER = "# todo\n\n- [ ] **first**：do it\n- [ ] **second**：after first\n"


class Board:
    def __init__(self):
        self.status = "idle"
        self.present = True
        self.name = "proj-dispatcher"  # None: a Codex card, which the board shows nameless
        self.sent: list[str] = []

    def call(self, method, path, body=None):
        if path == "/api/windows":
            return {"windows": [{"key": "k1", "name": self.name, "session_id": "s1", "status": self.status}] if self.present else []}
        if path == "/api/windows/k1/prompt":
            self.sent.append(body["text"])
            return {"ok": True}
        raise AssertionError(path)


class Wake(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(dir=TMP)
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        os.makedirs(os.path.join(self.repo, "docs"))
        self.write(LEDGER)
        self.state = os.path.join(self.repo, "wake.json")
        self.board = Board()
        self.closed: set[int] = {1}
        self.blocking: dict[int, list[dict]] = {}

    def write(self, text):
        with open(os.path.join(self.repo, "docs", "todo.md"), "w") as f:
            f.write(text)

    def gh(self, top, *args):
        if args[:2] == ("issue", "list"):
            return [{"number": n} for n in self.closed]
        return self.blocking.get(int(args[1].split("/")[-3]), [])

    def tick(self, now=1000.0, every=0, lead=False):
        with mock.patch.object(wake.dispatch, "call", self.board.call), mock.patch.object(wake, "gh", self.gh):
            return wake.tick("proj-dispatcher", [self.repo], "docs/todo.md", self.state, now, every, lead)

    def test_first_check_only_records(self):
        self.write(LEDGER.replace("[ ] **first", "[x] **first"))
        self.assertEqual(self.tick(), "quiet")
        self.assertEqual(self.board.sent, [])

    def test_item_done_wakes_the_idle_dispatcher_once(self):
        self.tick()
        self.write(LEDGER.replace("[ ] **first", "[x] **first"))
        self.assertIn("sent", self.tick())
        self.assertEqual(len(self.board.sent), 1)
        self.assertTrue(self.board.sent[0].startswith("todo dispatch（做完「first」"), self.board.sent[0])
        self.assertEqual(self.tick(), "quiet")
        self.assertEqual(len(self.board.sent), 1)

    def test_busy_dispatcher_holds_the_wake_for_the_next_check(self):
        self.tick()
        self.write(LEDGER.replace("[ ] **first", "[x] **first"))
        self.board.status = "busy"
        self.assertTrue(self.tick().startswith("held"))
        self.assertEqual(self.board.sent, [])
        self.board.status = "idle"
        self.assertIn("sent", self.tick())
        self.assertEqual(len(self.board.sent), 1)

    def test_nothing_left_open_means_no_wake(self):
        self.tick()
        self.write(LEDGER.replace("[ ]", "[x]"))
        self.assertEqual(self.tick(), "quiet")
        self.assertEqual(self.board.sent, [])

    def test_closed_issue_that_blocks_an_open_one_wakes(self):
        self.tick()
        self.closed |= {7, 8}
        self.blocking = {7: [{"number": 9, "state": "open"}], 8: [{"number": 10, "state": "closed"}]}
        self.tick()
        self.assertEqual(len(self.board.sent), 1)
        self.assertIn("#7 关了，解锁 #9", self.board.sent[0])
        self.assertNotIn("#8", self.board.sent[0])

    def test_closed_issue_blocking_nothing_open_is_quiet(self):
        self.tick()
        self.closed |= {8}
        self.blocking = {8: [{"number": 10, "state": "closed"}]}
        self.assertEqual(self.tick(), "quiet")

    def test_a_relay_that_could_not_send_wakes_once(self):
        log = os.path.join(self.repo, "run", "relay.h1.log")
        os.makedirs(os.path.dirname(log))
        with open(log, "w") as f:
            f.write("2026-12-13T18:19:59-08:00 RELAY_START pgid=1 to=proj-dispatcher\n")
        self.write(LEDGER.replace("：do it", f"：do it，接力日志 `{log}`"))
        self.assertEqual(self.tick(), "quiet")
        with open(log, "a") as f:
            f.write("2026-12-13T20:10:08-08:00 watch rc=0, 1 lines to send\nSERVE_READY\n"
                    "board-send: no card matches 'proj-dispatcher'\n2026-12-13T20:10:08-08:00 SEND_FAILED rc=0\n"
                    "2026-12-13T20:11:08-08:00 RELAY_END done\n")
        self.assertIn("sent", self.tick())
        self.assertEqual(len(self.board.sent), 1)
        self.assertIn("接力：接力没发出去 1 件、接力结束 1 件", self.board.sent[0])
        self.assertEqual(self.tick(), "quiet")
        self.assertEqual(len(self.board.sent), 1)

    def test_without_a_name_the_card_is_the_one_holding_this_session(self):
        with mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID="s1"), \
                mock.patch.object(wake.dispatch, "call", self.board.call):
            self.assertEqual(wake.card("", self.repo)["key"], "k1")
        with mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID="other"), \
                mock.patch.object(wake.dispatch, "call", self.board.call):
            self.assertIsNone(wake.card("", self.repo))

    def test_a_codex_card_is_found_by_its_thread_id_and_by_its_kept_name(self):
        self.board.name = None
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
        with mock.patch.dict(os.environ, {**env, "CODEX_THREAD_ID": "s1"}, clear=True), \
                mock.patch.object(wake.dispatch, "call", self.board.call):
            self.assertEqual(wake.card("", self.repo)["key"], "k1")
        with mock.patch.object(wake.dispatch, "call", self.board.call):
            self.assertIsNone(wake.card("proj-dispatcher", self.repo))
            wake.dispatch.keep_name(self.repo, "k1", "proj-dispatcher", {"k1"})
            self.assertEqual(wake.card("proj-dispatcher", self.repo)["key"], "k1")

    def test_round_sends_the_loop_line_once_due_and_restarts_the_count(self):
        self.assertEqual(self.tick(now=1000.0, every=1800), "quiet")
        self.assertEqual(self.tick(now=1000.0 + 1799, every=1800), "quiet")
        self.assertIn("sent", self.tick(now=1000.0 + 1800, every=1800))
        self.assertEqual(self.board.sent, ["todo dispatch"])
        self.assertEqual(self.tick(now=1000.0 + 1800 + 1799, every=1800), "quiet")
        self.assertEqual(len(self.board.sent), 1)

    def test_a_due_round_waits_for_a_busy_card(self):
        self.tick(now=1000.0, every=1800)
        self.board.status = "busy"
        self.assertTrue(self.tick(now=3000.0, every=1800).startswith("held"))
        self.board.status = "idle"
        self.assertIn("sent", self.tick(now=3100.0, every=1800))
        self.assertEqual(self.board.sent, ["todo dispatch"])

    def test_an_event_line_restarts_the_round_count(self):
        self.tick(now=1000.0, every=1800)
        self.write(LEDGER.replace("[ ] **first", "[x] **first"))
        self.tick(now=2000.0, every=1800)
        self.assertTrue(self.board.sent[0].startswith("todo dispatch（做完「first」"), self.board.sent)
        self.assertEqual(self.tick(now=2900.0, every=1800), "quiet")  # past 1000 + 1800, before 2000 + 1800
        self.assertIn("sent", self.tick(now=3800.0, every=1800))
        self.assertEqual(self.board.sent[1], "todo dispatch")

    def test_lead_sends_todo_lead_and_never_checks_the_repo(self):
        self.tick(now=1000.0, every=1800, lead=True)
        self.write(LEDGER.replace("[ ] **first", "[x] **first"))
        self.assertEqual(self.tick(now=1500.0, every=1800, lead=True), "quiet")
        self.assertIn("sent", self.tick(now=2800.0, every=1800, lead=True))
        self.assertEqual(self.board.sent, ["todo lead"])

    def test_stops_once_the_card_is_gone_an_hour(self):
        self.tick(now=1000.0)
        self.board.present = False
        self.assertEqual(self.tick(now=1000.0 + 60), "quiet")
        self.assertEqual(self.tick(now=1000.0 + wake.GONE + 1), "gone")

    def test_a_copy_started_on_another_host_makes_this_one_exit_at_its_next_check(self):
        top = wake.scan.git("-C", self.repo, "rev-parse", "--show-toplevel").strip()
        pidfile = os.path.join(top, ".humanize", "dispatch-scan", "wake.pid")
        sleeps = []

        def sleep(_):  # between two checks: an item gets done, and another host starts its own copy
            sleeps.append(1)
            self.assertEqual(len(sleeps), 1, "kept checking after wake.pid named another copy")
            self.write(LEDGER.replace("[ ] **first", "[x] **first"))
            with open(pidfile, "w") as f:
                f.write("elsewhere:4242")

        argv = ["wake.py", self.repo, "--card", "proj-dispatcher", "--every", "0"]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(wake.time, "sleep", sleep), \
                mock.patch.object(wake.dispatch, "call", self.board.call), mock.patch.object(wake, "gh", self.gh), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(wake.main(), 0)
        self.assertEqual(self.board.sent, [])
        self.assertIn("replaced by elsewhere:4242", out.getvalue())

    def test_only_a_pid_on_this_host_is_running_and_a_bare_pid_is_this_hosts(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "wake.py"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        pidfile = os.path.join(self.repo, "wake.pid")
        for text, want in [(str(child.pid), child.pid), (f"{wake.HOST}:{child.pid}", child.pid),
                           (f"elsewhere:{child.pid}", 0)]:
            with open(pidfile, "w") as f:
                f.write(text)
            self.assertEqual(wake.running(pidfile), want, text)


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=2).result
    failed = len(result.failures) + len(result.errors)
    print(f"\nPassed: {result.testsRun - failed}, Failed: {failed}")
    sys.exit(0 if result.wasSuccessful() else 1)
