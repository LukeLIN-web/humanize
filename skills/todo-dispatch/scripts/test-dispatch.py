#!/usr/bin/env python3
"""Offline tests for dispatch.py against a fake claude-board served over HTTP, and for which
board URL board_config() picks from a board checkout with or without peers (the fake board
stands in for the tunnel).

The fake board answers GET /api/windows, GET /api/windows/<key>/timeline (the events the test
sets, a list of reads in turn; one with no timeline set reads as empty), POST /api/windows/create (a new card appears at once, under the
name the test picks), POST /api/windows/<key>/prompt (recorded; `/rename <name>` renames the card
unless the test turns that off), POST /api/usage (Fable weekly use as the test sets it, or a
host's whole reading), POST /api/windows/<key>/model and POST /api/windows/<key>/close (both
recorded; a closed card leaves the board when the test asks for it). Waits are patched out. Nothing here reaches a real board.

Run:  python3 skills/todo-dispatch/scripts/test-dispatch.py   (exit 0 = all pass)
"""
import atexit
import contextlib
import datetime
import importlib.util
import io
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))


class FakeBoard:
    def __init__(self):
        self.windows: dict[str, dict] = {}
        self.prompts: list[tuple[str, str]] = []
        self.senders: list[str] = []  # each prompt's `by`
        self.new_name: str | None = None
        self.honor_rename = True
        self.refuse_rename = False
        self.get_fails_after_rename = False
        self.fable_used = 0
        self.models: list[tuple[str, str]] = []
        self.refuse_model: set[str] = set()  # models whose switch the board refuses
        self.keys: list[tuple[str, list[str]]] = []
        self.session: dict = {}  # what the board knows of a new card's session
        self.platforms: list[str] = []
        self.create_args: list = []
        self.peers = [{"host": "h2", "online": True}]
        self.usage: dict[str, dict] = {}  # a host's whole /api/usage reading, when the test sets one
        self.codex_usage: dict[str, dict] = {}  # the same, of the host's Codex account
        self.timelines: dict[str, list[list[dict]]] = {}  # per card, what each read returns; the last one stays
        self.closed: list[str] = []
        self.close_removes = False  # a closed card leaves the board
        board = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if board.get_fails_after_rename and any(t.startswith("/rename ") for _, t in board.prompts):
                    self.send_response(503)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path.endswith("/timeline"):
                    reads = board.timelines.get(self.path.split("/")[3]) or [[]]
                    return self._reply({"events": reads.pop(0) if len(reads) > 1 else reads[0]})
                self._reply({"host": "h1", "peers": board.peers, "windows": list(board.windows.values())})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/windows/create":
                    board.platforms.append(body["platform"])
                    board.create_args.append(body.get("args"))
                    key = f"{body['host']}:999"
                    board.windows[key] = {"key": key, "host": body["host"], "cwd": body["cwd"],
                                          "started_at": time.time() * 1000, "name": board.new_name,
                                          "platform": body["platform"],
                                          **board.session}
                    return self._reply({"ok": True, "pane_id": "%9"})
                read = board.codex_usage if body.get("cli") == "codex" else board.usage
                if self.path == "/api/usage" and body["host"] in read:
                    return self._reply({"ok": True, **read[body["host"]]})
                if self.path == "/api/usage":
                    return self._reply({"ok": True, "limits": [
                        {"label": "Current week (all models)", "used": 40, "resets": "Nov 14"},
                        {"label": "Current week (Fable)", "used": board.fable_used, "resets": "Nov 14"}]})
                if self.path.endswith("/model"):
                    board.models.append((self.path.split("/")[3], body["model"]))
                    return self._reply({"ok": False, "error": "the /model dialog never opened"}
                                       if body["model"] in board.refuse_model else {"ok": True})
                key = self.path.split("/")[3]
                if self.path.endswith("/keys"):
                    board.keys.append((key, body["keys"]))
                    return self._reply({"ok": True})
                if self.path.endswith("/close"):
                    board.closed.append(key)
                    if board.close_removes:
                        board.windows.pop(key, None)
                    return self._reply({"ok": True})
                board.prompts.append((key, body["text"]))
                board.senders.append(body.get("by"))
                if body["text"].startswith("/rename ") and board.refuse_rename:
                    return self._reply({"ok": False, "error": "send blocked: a picker is open"})
                if body["text"].startswith("/rename ") and board.honor_rename:
                    board.windows[key]["name"] = body["text"].split(" ", 1)[1]
                self._reply({"ok": True})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def add(self, key: str, name: str):
        self.windows[key] = {"key": key, "host": key.split(":")[0], "cwd": "/elsewhere", "started_at": 0, "name": name}


TMP = tempfile.mkdtemp()
atexit.register(shutil.rmtree, TMP, True)
BOARD = FakeBoard()
HELD = ("Your account is on hold and can't use Claude Code. View details or appeal: https://claude.ai/restricted",  # as written 2027-01-01
        "Claude Code can't use your Claude subscription, usually because your plan has ended or a payment is past due · "
        "Pay or renew at https://claude.ai/settings/billing (if you just paid, try again shortly)")
for name, extra in (("board", ""), ("aggregating-board", "FLEET_PEERS=b=http://127.0.0.1:7880\n")):
    os.makedirs(os.path.join(TMP, name, "scripts"))
    with open(os.path.join(TMP, name, "scripts", "env.sh"), "w") as f:
        f.write("PORT=1\nFLEET_API_TOKEN=t\n" + extra)
os.environ.update(HUMANIZE_FLEET_CONFIG=os.path.join(TMP, "no-fleet.yaml"),
                  CLAUDE_BOARD_DIR=os.path.join(TMP, "board"), CLAUDE_BOARD_URL=BOARD.url)
os.environ.pop("CLAUDE_BOARD_TOKEN", None)
try:
    import yaml  # noqa: F401  (dispatch.py needs it only to read a fleet config, absent here)
except ImportError:
    sys.modules["yaml"] = types.ModuleType("yaml")
spec = importlib.util.spec_from_file_location("dispatch", os.path.join(HERE, "dispatch.py"))
dispatch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dispatch)

PROJ = os.path.realpath(os.path.join(TMP, "proj"))
os.makedirs(PROJ)
RUNS = os.path.join(TMP, "runs")
PROMPT = os.path.join(TMP, "prompt.txt")
with open(PROMPT, "w") as f:
    f.write("do the item\n")


def run(*more: str) -> tuple[int, dict]:
    out = io.StringIO()
    with mock.patch.object(sys, "argv", ["dispatch.py", "h2", PROJ, PROMPT, *more]), \
            mock.patch.object(dispatch.time, "sleep"), contextlib.redirect_stdout(out), \
            mock.patch.object(dispatch.runs, "runs_dir", lambda *a: RUNS):
        rc = dispatch.main()
    return rc, json.loads(out.getvalue())


class DispatchNames(unittest.TestCase):
    def setUp(self):
        BOARD.windows.clear()
        BOARD.prompts.clear()
        BOARD.honor_rename = True
        BOARD.refuse_rename = False
        BOARD.get_fails_after_rename = False
        BOARD.fable_used = 0
        BOARD.models.clear()
        BOARD.refuse_model = set()
        BOARD.add("h1:1", "proj-cc")          # the dispatcher's own card, on another host
        BOARD.add("h2:2", "other-cc")

    def test_lines_are_typed_as_the_dispatchers_own_card(self):
        BOARD.windows["h1:1"]["session_id"] = "s-me"
        BOARD.senders.clear()
        dispatch.me.cache_clear()
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s-me"}):
            run()
        self.assertEqual(BOARD.senders, ["proj-cc", "proj-cc"])

    def test_free_derived_name_is_still_renamed_out_of_the_derived_shape(self):
        BOARD.new_name = "proj-3b"
        rc, out = run()
        self.assertEqual(rc, 0)
        self.assertNotIn("warning", out)
        (k1, rename), (k2, prompt) = BOARD.prompts
        self.assertEqual((k1, k2, prompt), ("h2:999", "h2:999", "do the item"))
        new = rename.removeprefix("/rename ")
        self.assertRegex(new, r"^proj-w[0-9a-f]{3}$")
        self.assertEqual(out["name"], new)

    def test_missing_name_is_given_one(self):
        BOARD.new_name = None
        rc, out = run()
        self.assertEqual(rc, 0)
        self.assertRegex(out["name"], r"^proj-w[0-9a-f]{3}$")
        self.assertEqual(len(BOARD.prompts), 2)

    def test_a_nameless_card_on_the_board_does_not_stop_the_rename(self):
        BOARD.add("h1:3", None)               # e.g. a card of another CLI, which has no session name
        BOARD.new_name = "proj-3b"
        rc, out = run()
        self.assertEqual(rc, 0)
        self.assertNotIn("warning", out)
        self.assertRegex(out["name"], r"^proj-w[0-9a-f]{3}$")

    def test_rename_picks_the_one_name_no_card_has_or_had(self):
        os.makedirs(RUNS, exist_ok=True)
        for i in range(4096):
            if i == 0x5e:
                continue
            if i % 2:
                BOARD.add(f"h1:{1000 + i}", f"proj-w{i:03x}")
            else:                             # an earlier card of the checkout: its run record keeps the name
                os.makedirs(os.path.join(RUNS, f"20261201T000000.{i:03d}Z-proj-w{i:03x}"), exist_ok=True)
        BOARD.new_name = "proj-00"
        try:
            rc, out = run()
        finally:
            shutil.rmtree(RUNS, True)
        self.assertEqual(rc, 0)
        self.assertEqual(BOARD.prompts[0], ("h2:999", "/rename proj-w05e"))
        self.assertEqual(out["name"], "proj-w05e")

    def test_the_prompt_goes_in_as_one_paragraph_and_a_goal_says_its_length(self):
        with open(PROMPT, "w") as f:
            f.write("/goal do the item\n  then stop\n")
        BOARD.new_name = "proj-3b"
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                rc, _ = run()
        finally:
            with open(PROMPT, "w") as f:
                f.write("do the item\n")
        self.assertEqual((rc, BOARD.prompts[-1][1]), (0, "/goal do the item then stop"))
        self.assertTrue(err.getvalue().startswith("/goal 27 字，限 800\n"), err.getvalue())

    def test_a_given_name_is_taken(self):
        BOARD.new_name = "proj-3b"
        rc, out = run("--name", "proj-dispatcher")
        self.assertEqual((rc, out["name"], BOARD.prompts[0][1]), (0, "proj-dispatcher", "/rename proj-dispatcher"))

    def test_autocompact_goes_on_the_new_cards_command_line(self):
        BOARD.new_name = "proj-3b"
        rc, out = run("--autocompact", "180000", "--name", "proj-dispatcher")
        self.assertEqual((rc, out["name"], BOARD.create_args[-1]), (0, "proj-dispatcher", ["--autocompact", "180000"]))

    def test_a_given_name_a_working_card_has_opens_nothing(self):
        self.addCleanup(BOARD.timelines.clear)
        for events in ([], [event("assistant_text", "派了两张卡")],
                       [event("assistant_text", "Not logged in · Please run /login"), event("tool_use", tool="Bash", minute=1)]):
            BOARD.timelines["h2:2"] = [events]
            BOARD.closed.clear()
            err = io.StringIO()
            with contextlib.redirect_stderr(err), mock.patch.object(sys, "argv", ["dispatch.py", "h2", PROJ, PROMPT, "--name", "other-cc"]):
                self.assertEqual(dispatch.main(), 1)
            self.assertIn("'other-cc' is the name of card h2:2 on h2, which has neither stopped nor handed over", err.getvalue())
            self.assertEqual((BOARD.prompts, BOARD.closed, "h2:999" in BOARD.windows), ([], [], False))

    def test_a_given_name_a_stopped_card_has_is_freed_first(self):
        self.addCleanup(BOARD.timelines.clear)
        self.addCleanup(setattr, BOARD, "close_removes", False)
        BOARD.timelines["h2:2"] = [[event("assistant_text", "Not logged in · Please run /login")]]
        BOARD.closed.clear()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(dispatch.time, "sleep"), \
                mock.patch.object(sys, "argv", ["dispatch.py", "h2", PROJ, PROMPT, "--name", "other-cc"]):
            self.assertEqual(dispatch.main(), 1)  # closed, but it stays on the board
        self.assertIn("still on the board", err.getvalue())
        self.assertNotIn("h2:999", BOARD.windows)
        BOARD.close_removes = True
        rc, out = run("--name", "other-cc")
        self.assertEqual((rc, out["name"], BOARD.closed), (0, "other-cc", ["h2:2", "h2:2"]))
        self.assertNotIn("warning", out)

    def test_a_name_another_session_is_opening_waits_then_opens_nothing(self):
        code = ("import importlib.util, sys; s = importlib.util.spec_from_file_location('dispatch', sys.argv[1]); "
                "d = importlib.util.module_from_spec(s); s.loader.exec_module(d); f = d.lock_name('proj-lead'); "
                "print('held', flush=True); sys.stdin.read()")
        other = subprocess.Popen([sys.executable, "-c", code, os.path.join(HERE, "dispatch.py")], cwd=HERE, text=True,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 env={**os.environ, "PYTHONPATH": HERE})
        try:
            self.assertEqual(other.stdout.readline(), "held\n")
            with self.assertRaises(SystemExit) as e:
                run("--name", "proj-lead")
            self.assertIn("another session has been opening a card as 'proj-lead'", str(e.exception.code))
            self.assertEqual(run("--name", "proj-x")[0], 0)  # another name is free
        finally:
            other.communicate("")
        BOARD.windows.pop("h2:999")
        self.assertEqual(run("--name", "proj-lead")[0], 0)  # let go with the process that held it

    def test_two_openings_in_one_place_take_turns(self):
        code = ("import importlib.util, sys; s = importlib.util.spec_from_file_location('dispatch', sys.argv[1]); "
                "d = importlib.util.module_from_spec(s); s.loader.exec_module(d); f = d.lock_name(sys.argv[2]); "
                "print('held', flush=True); sys.stdin.read()")
        other = subprocess.Popen([sys.executable, "-c", code, os.path.join(HERE, "dispatch.py"), f"h2:{PROJ}"], cwd=HERE,
                                 text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 env={**os.environ, "PYTHONPATH": HERE})
        try:
            self.assertEqual(other.stdout.readline(), "held\n")
            with self.assertRaises(SystemExit):
                run()
            self.assertNotIn("h2:999", BOARD.windows)  # nothing opened while the other one is
        finally:
            BOARD.windows["h2:7"] = {"key": "h2:7", "host": "h2", "cwd": PROJ, "started_at": time.time() * 1000 + 60000,
                                     "name": "proj-aa"}  # the card the other one opened
            other.communicate("")
        rc, out = run()
        self.assertEqual((rc, out["key"]), (0, "h2:999"))

    def test_rename_that_never_shows_warns_and_still_sends_the_prompt(self):
        BOARD.new_name = "proj-cc"
        BOARD.honor_rename = False
        rc, out = run()
        self.assertEqual(rc, 0)
        self.assertEqual(out["name"], "proj-cc")
        self.assertIn("proj-cc", out["warning"])
        self.assertRegex(out["warning"], r"/rename proj-w[0-9a-f]{3}")
        self.assertEqual(BOARD.prompts[-1], ("h2:999", "do the item"))

    def test_rename_refused_warns_and_still_sends_the_prompt(self):
        BOARD.new_name = "proj-cc"
        BOARD.refuse_rename = True
        rc, out = run()
        self.assertEqual(rc, 0)
        self.assertIn("was not typed", out["warning"])
        self.assertEqual(BOARD.prompts[-1], ("h2:999", "do the item"))

    def test_board_unreachable_during_rename_warns_and_still_sends_the_prompt(self):
        BOARD.new_name = "proj-cc"
        BOARD.get_fails_after_rename = True
        rc, out = run()
        self.assertEqual(rc, 0)
        self.assertIn("not checked", out["warning"])
        self.assertEqual(BOARD.prompts[-1], ("h2:999", "do the item"))


class DispatchModel(unittest.TestCase):
    def setUp(self):
        BOARD.windows.clear()
        BOARD.prompts.clear()
        BOARD.models.clear()
        BOARD.honor_rename = True
        BOARD.refuse_rename = False
        BOARD.get_fails_after_rename = False
        BOARD.refuse_model = set()
        BOARD.new_name = "proj-3b"

    def test_a_new_card_opens_on_opus_even_with_fable_left(self):
        BOARD.fable_used = 0
        rc, out = run()
        self.assertEqual((rc, out["model"], BOARD.models), (0, "opus", [("h2:999", "opus")]))
        self.assertNotIn("warning", out)

    def test_failed_switch_warns_and_still_sends_the_prompt(self):
        BOARD.refuse_model = {"opus"}
        rc, out = run()
        self.assertEqual(rc, 0)
        self.assertIsNone(out["model"])
        self.assertIn("switch to opus failed", out["warning"])
        self.assertEqual(BOARD.prompts[-1], ("h2:999", "do the item"))
        self.assertEqual(BOARD.keys[-1:], [("h2:999", ["Escape"])])  # the failed switch closes the menu


class DispatchRun(unittest.TestCase):
    """The run record: the card's task bound to its session, in the shape of an hmz epic."""

    def setUp(self):
        BOARD.windows.clear()
        BOARD.prompts.clear()
        BOARD.new_name = "proj-3b"
        BOARD.honor_rename = True
        BOARD.refuse_rename = False
        BOARD.fable_used = 0
        BOARD.refuse_model = set()
        BOARD.models.clear()
        BOARD.platforms.clear()
        BOARD.session = {}
        self.addCleanup(setattr, BOARD, "session", {})
        shutil.rmtree(RUNS, ignore_errors=True)

    def events(self, run):
        with open(os.path.join(run, "epic.jsonl")) as f:
            return [json.loads(line) for line in f]

    def test_record_binds_the_task_to_the_session_and_links_its_log(self):
        # The card's host keeps its home elsewhere; here it is reached under TMP/homes/<host>.
        log = os.path.join(TMP, "homes", "h2", ".claude", "projects", "-proj", "sid-1.jsonl")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        open(log, "w").close()
        BOARD.session = {"session_id": "sid-1", "transcript_path": "/home/u/.claude/projects/-proj/sid-1.jsonl"}
        with mock.patch.object(dispatch, "FLEET", {"dispatch": {"homes": os.path.join(TMP, "homes", "<NN>")}}):
            rc, out = run()
        began, opened = self.events(out["run"])
        self.assertEqual((rc, began["event"], began["task"], began["host"], began["card"]),
                         (0, "began", "do the item", "h2", "h2:999"))
        self.assertEqual((opened["event"], opened["session"], opened["agent"], began["agents"][0]["name"]),
                         ("opened", "sid-1", out["name"], out["name"]))
        linked = os.path.join(out["run"], opened["where"], "projects", "-proj", "sid-1.jsonl")
        self.assertEqual(os.path.realpath(linked), os.path.realpath(log))

    def test_card_with_no_session_yet_still_gets_a_record(self):
        rc, out = run()
        self.assertEqual([e["event"] for e in self.events(out["run"])], ["began"])

    def test_record_keeps_the_commits_of_the_checkout_and_of_the_repos_its_skills_link_into(self):
        def repo(path):
            os.makedirs(path)
            for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                                          "--allow-empty", "-m", "x"]):
                subprocess.run(["git", "-C", path, *args], check=True)
            return dispatch.runs.git(path, "rev-parse", "HEAD").stdout.strip()

        base = os.path.realpath(tempfile.mkdtemp(dir=TMP))
        proj, tools = os.path.join(base, "proj"), os.path.join(base, "tools")
        at_proj, at_tools = repo(proj), repo(tools)
        os.makedirs(os.path.join(tools, "skills", "a"))
        with open(os.path.join(tools, "f"), "w") as f:
            f.write("1")
        subprocess.run(["git", "-C", tools, "add", "f"], check=True)  # staged, not committed: dirty
        os.makedirs(os.path.join(proj, ".claude", "skills"))
        for name in ("a", "b"):  # two skills from one repository count it once
            os.symlink(os.path.join(tools, "skills", "a"), os.path.join(proj, ".claude", "skills", name))
        self.assertEqual(dispatch.runs.code(proj), [
            {"repo": proj, "commit": at_proj, "dirty": False},
            {"repo": tools, "commit": at_tools, "dirty": True}])
        self.assertEqual(dispatch.runs.code(os.path.join(base, "nowhere")), [])

    def test_session_added_and_run_closed_by_name(self):
        rc, out = run()
        self.runs("session", out["name"], "reviewer", "codex", "sid-2")
        self.runs("close", out["name"], "done", "--pr", "7")
        _, opened, ended = self.events(out["run"])
        self.assertEqual((opened["agent"], opened["backend"], opened["session"], ended["how"], ended["pr"]),
                         ("reviewer", "codex", "sid-2", "done", "7"))

    def runs(self, *argv, stdin=""):
        with mock.patch.object(sys, "argv", ["runs.py", *argv]), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin)), \
                mock.patch.object(dispatch.runs, "runs_dir", lambda *a: RUNS):
            self.assertEqual(dispatch.runs.main(), 0)

    def card_with_logs(self):
        """A card whose log holds two API requests, one written twice, and whose host has an overseer's log."""
        home = os.path.join(TMP, "homes", "h2")
        shutil.rmtree(home, ignore_errors=True)
        log = os.path.join(home, ".claude", "projects", "-proj", "sid-1.jsonl")
        watch = os.path.join(home, ".codex", "sessions", time.strftime("%Y/%m/%d"), "rollout-w.jsonl")
        os.makedirs(os.path.dirname(log)), os.makedirs(os.path.dirname(watch))
        said = lambda request, out: json.dumps({"type": "assistant", "requestId": request, "message": {
            "model": "m", "usage": {"input_tokens": 10, "output_tokens": out, "cache_read_input_tokens": 100}}})
        with open(log, "w") as f:
            f.write("\n".join([said("r1", 1), said("r1", 5), said("r2", 7)]) + "\n")
        BOARD.session = {"session_id": "sid-1", "transcript_path": "/home/u/.claude/projects/-proj/sid-1.jsonl"}
        with mock.patch.object(dispatch, "FLEET", {"dispatch": {"homes": os.path.join(TMP, "homes", "<NN>")}}):
            out = run()[1]
        with open(watch, "w") as f:  # the overseer starts once the card has its goal
            f.write(json.dumps({"type": "session_meta", "payload": {"id": "watch-1"}}) + "\n"
                    + json.dumps({"text": "Target session id: sid-1. Target cwd: /proj"}) + "\n")
        return out, log

    def test_session_end_closes_the_record_with_its_overseer_and_its_usage(self):
        out, _ = self.card_with_logs()
        listed = {"m": {"per_million": {"input": 1e6, "output": 2e6, "cache_read": 1e4, "cache_write": 0}}}
        with mock.patch.object(dispatch.runs, "price_list", lambda refresh=False: listed):
            self.runs("hook", stdin=json.dumps({"hook_event_name": "SessionEnd", "session_id": "sid-1", "cwd": PROJ, "reason": "other"}))
        _, _, watcher, used, ended = self.events(out["run"])
        self.assertEqual((watcher["agent"], watcher["backend"], watcher["session"]), ("overseer", "codex", "watch-1"))
        self.assertEqual((used["input_tokens"], used["output_tokens"], used["cache_read_tokens"], used["cost"]),
                         (20, 12, 200, 20 + 24 + 2))
        self.assertEqual((ended["how"], ended["note"]), ("closed", "other"))

    def test_cost_is_left_out_while_a_model_has_no_price_and_the_list_is_fetched_anew_once(self):
        out, _ = self.card_with_logs()
        asked = []
        with mock.patch.object(dispatch.runs, "price_list", lambda refresh=False: asked.append(refresh) or {}):
            self.runs("hook", stdin=json.dumps({"hook_event_name": "SessionEnd", "session_id": "sid-1", "cwd": PROJ}))
        used = next(e for e in self.events(out["run"]) if e["event"] == "usage")
        self.assertEqual((asked, "cost" in used, used["output_tokens"]), ([False, True], False, 12))

    def test_other_sessions_and_a_broken_hook_leave_the_record_as_it_was(self):
        out, _ = self.card_with_logs()
        self.runs("hook", stdin=json.dumps({"hook_event_name": "SessionEnd", "session_id": "watch-1", "cwd": PROJ}))
        self.runs("hook", stdin=json.dumps({"hook_event_name": "SessionStart", "source": "clear",
                                            "session_id": "sid-9", "cwd": PROJ}))
        self.runs("hook", stdin="not json")
        self.assertEqual([e["event"] for e in self.events(out["run"])], ["began", "opened"])

    def test_the_session_a_clear_opens_in_the_cards_pane_joins_the_record(self):
        out, _ = self.card_with_logs()
        end = {"hook_event_name": "SessionEnd", "session_id": "sid-1", "cwd": PROJ, "reason": "clear"}
        start = {"hook_event_name": "SessionStart", "source": "clear", "cwd": PROJ}
        with mock.patch.dict(os.environ, TMUX_PANE="%5"):
            self.runs("hook", stdin=json.dumps(end))
        with mock.patch.dict(os.environ, TMUX_PANE="%6"):  # another card of this checkout, cleared too
            self.runs("hook", stdin=json.dumps({**start, "session_id": "sid-other"}))
        with mock.patch.dict(os.environ, TMUX_PANE="%5"), \
                mock.patch.object(dispatch, "FLEET", {}):
            self.runs("hook", stdin=json.dumps({**start, "session_id": "sid-2",
                                                "transcript_path": "/home/u/.claude/projects/-proj/sid-2.jsonl"}))
            self.runs("hook", stdin=json.dumps({**end, "session_id": "sid-2", "reason": "other"}))
        held = self.events(out["run"])
        self.assertEqual([e["event"] for e in held], ["began", "opened", "cleared", "opened", "opened", "usage", "ended"])
        self.assertEqual((held[3]["session"], held[3]["agent"], held[3]["where"]), ("sid-2", out["name"], "sessions/claude"))
        self.assertTrue(os.path.islink(os.path.join(out["run"], "sessions", "claude", "projects", "-proj", "sid-2.jsonl")))

    def test_usage_after_the_first_count_is_only_what_was_added(self):
        out, log = self.card_with_logs()
        self.runs("hook", stdin=json.dumps({"hook_event_name": "SessionEnd", "session_id": "sid-1", "cwd": PROJ}))
        with open(log, "a") as f:
            f.write(json.dumps({"type": "assistant", "requestId": "r3", "message": {
                "model": "m", "usage": {"input_tokens": 1, "output_tokens": 30}}}) + "\n")
        self.runs("close", out["name"], "done")
        used = [e for e in self.events(out["run"]) if e["event"] == "usage"]
        self.assertEqual([(e["input_tokens"], e["output_tokens"]) for e in used], [(20, 12), (1, 30)])
        self.assertEqual(sum(e["event"] == "opened" for e in self.events(out["run"])), 2)

    def test_hmz_card_gets_the_flow_and_the_task_and_keeps_its_own_record(self):
        BOARD.session = {"transcript_path": "/h/.hmz/epics/-proj/2026/epic.jsonl"}
        rc, out = run("--hmz", "goal_reviewed")
        self.assertEqual((rc, out["flow"], out["run"]), (0, "goal_reviewed", "/h/.hmz/epics/-proj/2026"))
        self.assertEqual(BOARD.prompts, [("h2:999", "$goal_reviewed do the item")])
        self.assertEqual((BOARD.models, BOARD.platforms[-1], os.path.isdir(RUNS)), ([], "hmz", False))
        BOARD.windows.clear()
        with mock.patch.object(dispatch, "FLEET", {"dispatch": {"homes": "/mnt/<NN>"}}):
            self.assertEqual(run("--hmz", "goal_reviewed")[1]["run"], "/mnt/h2/.hmz/epics/-proj/2026")

    def test_hmz_card_leaves_hmz_no_reason_to_rename_the_projects_humanize_folder(self):
        ours, theirs = os.path.join(PROJ, ".humanize"), os.path.join(PROJ, ".hmz")
        self.addCleanup(shutil.rmtree, theirs, ignore_errors=True)
        had = os.path.isdir(ours)
        os.makedirs(ours, exist_ok=True)
        if not had:
            self.addCleanup(shutil.rmtree, ours, ignore_errors=True)
        run()
        self.assertFalse(os.path.exists(theirs))
        BOARD.windows.clear()
        run("--hmz", "goal_reviewed")
        self.assertTrue(os.path.isdir(theirs))

    def test_hmz_roles_and_budget_go_into_the_hosts_settings_and_keep_the_rest(self):
        settings = os.path.join(TMP, "homes", "h2", ".hmz", "settings.yaml")
        os.makedirs(os.path.dirname(settings), exist_ok=True)
        with open(settings, "w") as f:
            yaml.safe_dump({"enable_sentry": False, "workspaces": {PROJ: {"flows": {"aot": {"agents": {"w": "x"}}}}}}, f)
        with mock.patch.object(dispatch, "FLEET", {"dispatch": {"homes": os.path.join(TMP, "homes", "<NN>")}}):
            rc, _ = run("--hmz", "@user/f", "actor=claude/m:high", "budget.duration=PT12H", "budget.cost=40")
        with open(settings) as f:
            held = yaml.safe_load(f)
        self.assertEqual((rc, held["enable_sentry"], held["workspaces"][PROJ]["flows"]), (0, False, {
            "aot": {"agents": {"w": "x"}},
            "@user/f": {"agents": {"actor": "claude/m:high"}, "budget": {"duration": "PT12H", "cost": 40.0}}}))

    def test_hmz_setup_for_a_host_whose_home_is_out_of_reach_opens_no_card(self):
        with mock.patch.object(dispatch, "FLEET", {"dispatch": {"homes": os.path.join(TMP, "nowhere", "<NN>")}}), \
                mock.patch.object(sys, "argv", ["dispatch.py", "h2", PROJ, PROMPT, "--hmz", "f", "actor=claude/m:high"]), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(dispatch.main(), 1)
        self.assertEqual(BOARD.platforms, [])

    def test_a_codex_card_is_renamed_to_the_name_it_was_opened_with(self):
        BOARD.new_name = None  # Codex titles the thread itself only after its first turn
        BOARD.session = {"session_id": "t-1", "transcript_path": "/h/.codex/sessions/rollout-t-1.jsonl"}
        rc, out = run("--codex", "--name", "proj-idea2todo-1215-0410")
        self.assertEqual((rc, out["name"], BOARD.platforms[-1], BOARD.prompts), (0, "codex:t-1", "codex", [
            ("h2:999", "/rename proj-idea2todo-1215-0410"), ("h2:999", "do the item")]))
        self.assertEqual(dispatch.find_card("proj-idea2todo-1215-0410")["key"], "h2:999")

    def test_a_codex_card_with_no_name_asked_for_is_not_renamed(self):
        BOARD.new_name = None
        BOARD.session = {"session_id": "t-3", "transcript_path": "/h/.codex/sessions/rollout-t-3.jsonl"}
        rc, out = run("--codex")
        self.assertEqual((rc, out["name"], BOARD.prompts), (0, "codex:t-3", [("h2:999", "do the item")]))

    def test_autocompact_is_left_off_a_codex_cards_command_line(self):
        BOARD.new_name = None
        BOARD.session = {"session_id": "t-2", "transcript_path": "/h/.codex/sessions/rollout-t-2.jsonl"}
        rc, out = run("--codex", "--autocompact", "180000", "--name", "proj-dispatcher")
        self.assertEqual((rc, out["name"], BOARD.create_args[-1]), (0, "codex:t-2", None))

    def test_a_codex_dispatcher_finds_itself_by_its_thread_id(self):
        BOARD.windows["h2:7"] = {"key": "h2:7", "host": "h2", "cwd": PROJ, "started_at": 0, "name": "proj-dispatcher",
                                 "session_id": "t-7"}
        dispatch.me.cache_clear()
        self.addCleanup(dispatch.me.cache_clear)
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
        with mock.patch.dict(os.environ, {**env, "CODEX_THREAD_ID": "t-7"}, clear=True):
            self.assertEqual(dispatch.me(), "proj-dispatcher")

    def test_record_that_cannot_be_written_warns_and_still_sends_the_prompt(self):
        with mock.patch.object(dispatch.runs, "open_run", side_effect=OSError("disk full")):
            rc, out = run()
        self.assertEqual(rc, 0)
        self.assertIn("run record not written", out["warning"])
        self.assertEqual(BOARD.prompts[-1], ("h2:999", "do the item"))


def resets_in(hours: float) -> str:
    """A `resets` as /api/usage writes it, `hours` from now (to the hour)."""
    t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=hours)
    return f"{t:%b} {t.day}, {t.hour % 12 or 12}{'am' if t.hour < 12 else 'pm'} (UTC)"


def reading(week: int | None, fable: int = 0, session: int | None = None, resets: str | None = None,
            account: str = "") -> dict:
    """One host's /api/usage: weekly use (None: no weekly row), Fable weekly use, the 5-hour window."""
    resets = resets or resets_in(48)
    limits =([] if session is None else [{"label": "Current session", "used": session, "resets": "6pm (UTC)"}]) + \
        ([] if week is None else [{"label": "Current week (all models)", "used": week, "resets": resets}]) + \
        [{"label": "Current week (Fable)", "used": fable, "resets": resets}]
    return {"limits": limits, "account": {"email": account}} if account else {"limits": limits}


class DispatchAuto(unittest.TestCase):
    """`auto`: the host is picked by the account's usage; the readings go to stderr."""

    def setUp(self):
        BOARD.windows.clear()
        BOARD.prompts.clear()
        BOARD.models.clear()
        BOARD.new_name = "proj-3b"
        BOARD.honor_rename = True
        BOARD.refuse_model = set()
        BOARD.peers = [{"host": h, "online": True} for h in ("a", "b", "c")]
        self.addCleanup(setattr, BOARD, "peers", [{"host": "h2", "online": True}])
        self.addCleanup(BOARD.usage.clear)
        self.addCleanup(BOARD.codex_usage.clear)

    def auto(self, fleet: dict | None = None, prompt: str = PROMPT, *more: str) -> tuple[int, dict, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["dispatch.py", "auto", PROJ, prompt, *more]), \
                mock.patch.object(dispatch.time, "sleep"), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err), \
                mock.patch.object(dispatch, "FLEET", {"dispatch": {"card_hosts": ["a", "b", "c"], **(fleet or {})}}), \
                mock.patch.object(dispatch.runs, "runs_dir", lambda *a: RUNS):
            rc = dispatch.main()
        return rc, json.loads(out.getvalue()) if out.getvalue() else {}, err.getvalue()

    def test_the_account_with_most_weekly_quota_left_per_hour_gets_the_card(self):
        BOARD.usage.update(a=reading(10, fable=90), b=reading(40, fable=40), c=reading(30, fable=70))
        rc, out, err = self.auto()
        self.assertEqual((rc, out["host"], BOARD.windows["a:999"]["host"], out["model"]), (0, "a", "a", "opus"))
        self.assertIn("账号 b：周 40%", err)
        self.assertRegex(err, r"账号 a：.*每小时可用 1\.(8[7-9]|9[01])%.*；选中")  # 90% over 47–48 h: the reset is to the hour

    def test_a_reading_still_refreshing_is_not_read(self):
        # the cached paint lacked a's Fable row: read as Fable 0%, a would get the card on Fable
        cached = {"limits": [{"label": "Current week (all models)", "used": 10, "resets": "Dec 9"}], "refreshing": True}
        BOARD.usage.update(a=cached, b=reading(60, fable=60), c=reading(70, fable=70))
        rc, out, err = self.auto()
        self.assertEqual(out["host"], "b")
        self.assertIn("a：用量没读到（the /usage panel was still refreshing", err)

    def test_a_full_week_or_a_nearly_full_five_hour_window_is_skipped(self):
        BOARD.usage.update(a=reading(100), b=reading(5, session=85), c=reading(60, fable=60))
        rc, out, err = self.auto()
        self.assertEqual(out["host"], "c")
        self.assertIn("跳过：周额度到 95%", err)
        self.assertIn("跳过：5 小时窗 85%", err)

    def test_a_half_used_five_hour_window_goes_after_the_emptier_ones(self):
        BOARD.usage.update(a=reading(20, session=62), b=reading(70, fable=70, session=10), c=reading(100))
        self.assertEqual(self.auto()[1]["host"], "b")
        BOARD.usage.update(b=reading(70, fable=70, session=55))
        self.assertEqual(self.auto()[1]["host"], "a")

    def test_the_five_hour_window_of_a_smaller_plan_counts_as_what_is_left_of_it(self):
        homes = os.path.join(TMP, "tier-homes")
        for h, tier in (("a", "default_claude_max_5x"), ("b", "default_claude_max_20x"), ("c", None)):
            os.makedirs(os.path.join(homes, h, ".claude"), exist_ok=True)
            if tier:
                with open(os.path.join(homes, h, ".claude", ".credentials.json"), "w") as f:
                    json.dump({"claudeAiOauth": {"accessToken": "x", "rateLimitTier": tier}}, f)
        fleet = {"homes": os.path.join(homes, "<NN>")}
        BOARD.usage.update(a=reading(5, session=62), b=reading(60, fable=60, session=30), c=reading(100))
        rc, out, err = self.auto(fleet)
        self.assertEqual(out["host"], "b")
        self.assertIn("跳过：5 小时窗 62%（Max 5x，按 20x 算 90%）", err)
        BOARD.windows.clear()
        BOARD.usage.update(a=reading(5, session=0), b=reading(60, fable=60, session=10))
        self.assertEqual(self.auto(fleet)[1]["host"], "b")  # an empty 5x window is a 75% full 20x one
        BOARD.windows.clear()
        BOARD.usage.update(b=reading(60, fable=60, session=55), c=reading(70, fable=70, session=0))
        rc, out, err = self.auto(fleet)
        self.assertEqual(out["host"], "c")  # no plan read: its window is taken as read
        self.assertRegex(err, r"账号 c：[^\n]*5 小时窗 0%；")

    def test_the_five_hour_window_of_a_chatgpt_plus_account_is_never_picked_by_auto(self):
        def codex(login, week, *session):
            return {"account": {"login": f"ChatGPT {login}", "email": login}, "limits": [
                {"label": "Weekly limit", "used": week, "resets": resets_in(48)},
                *({"label": "5h limit", "used": s, "resets": resets_in(4)} for s in session)]}
        BOARD.codex_usage.update(a=codex("plus", 0, 0), b=codex("prolite", 60), c=codex("pro", 70))
        rc, out, err = self.auto(None, PROMPT, "--codex")
        self.assertEqual(out["host"], "b")  # an empty Plus window is a 97% full Max 20x one
        self.assertIn("跳过：5 小时窗 0%（ChatGPT Plus，约 1/32 个 Max 20x，按 20x 算 97%）", err)
        self.assertRegex(err, r"账号 c：[^\n]*5 小时窗 0%；")  # no 5-hour row: taken as read

    def test_quota_lost_at_a_near_reset_goes_first_fable_or_not(self):
        BOARD.usage.update(a=reading(65, fable=99, resets=resets_in(20)), b=reading(6, fable=6, resets=resets_in(160)),
                           c=reading(46, fable=76, resets=resets_in(124)))
        self.assertEqual(self.auto()[1]["host"], "a")  # 35% gone in 20 hours outweighs 94% over 160
        BOARD.windows.clear()
        BOARD.usage.update(a=reading(97, resets=resets_in(10)))
        self.assertEqual(self.auto()[1]["host"], "b")  # the earliest reset, but nearly used up

    def test_equal_pace_goes_to_the_account_with_fewer_cards(self):
        BOARD.usage.update(a=reading(30), b=reading(30), c=reading(80))
        BOARD.add("a:1", "x")
        self.assertEqual(self.auto()[1]["host"], "b")

    def test_a_rounds_cards_spread_over_accounts(self):
        BOARD.usage.update(a=reading(10), b=reading(50), c=reading(60))
        self.assertEqual(self.auto()[1]["host"], "a")
        self.assertEqual(self.auto()[1]["host"], "b")  # a got a card a moment ago

    def test_hosts_of_one_account_count_together(self):
        BOARD.usage.update(a=reading(10, account="x"), b=reading(10, account="x"), c=reading(15))
        BOARD.windows["a:1"] = {"key": "a:1", "host": "a", "cwd": "/w", "started_at": time.time() * 1000, "name": "n"}
        rc, out, err = self.auto()
        self.assertEqual(out["host"], "c")  # the account of a and b got a card a moment ago
        self.assertIn("账号 a+b：", err)

    def test_no_weekly_cap_comes_after_capped_accounts_and_full_fable_switches_to_opus(self):
        BOARD.usage.update(a=reading(None), b=reading(70, fable=100), c=reading(100))
        rc, out, err = self.auto()
        self.assertEqual((out["host"], out["model"]), ("b", "opus"))
        self.assertIn("无周上限", err)
        BOARD.windows.clear()
        BOARD.usage.update(b=reading(100))
        self.assertEqual(self.auto()[1]["host"], "a")  # the only account left

    def test_a_reading_whose_headings_did_not_read_is_not_taken_for_no_cap(self):
        full = {"limits": [{"label": "┃", "used": 100, "resets": resets_in(48)},
                           {"label": "┃", "used": 97, "resets": resets_in(48)}]}
        BOARD.usage.update(a=full, b=reading(90), c=reading(100))
        rc, out, err = self.auto()
        self.assertEqual(out["host"], "b")
        self.assertIn("a：用量没读到（一行的行名读成 '┃'", err)

    def test_a_host_off_the_shared_disk_is_not_picked_and_no_account_left_opens_nothing(self):
        homes = os.path.join(TMP, "auto-homes")
        os.makedirs(os.path.join(homes, "a"), exist_ok=True)
        BOARD.usage.update(a=reading(100), b=reading(1), c=reading(1))
        rc, out, err = self.auto({"homes": os.path.join(homes, "<NN>")})
        self.assertEqual((rc, out), (1, {}))
        self.assertIn("b、c：home 不在共享盘上", err)
        self.assertIn("no account", err)
        self.assertNotIn("b:999", BOARD.windows)

    def test_a_skills_p90_skips_the_accounts_whose_window_cannot_hold_it(self):
        table = os.path.join(TMP, "skill-cost.tsv")
        with open(table, "w") as f:
            f.write(f"# a comment\nskill\tn\tmedian\tp90\tmax\nheavy\t5\t1\t{0.6 * dispatch.WINDOW_TOKENS:.0f}\t9\n")
        slash = os.path.join(TMP, "slash.txt")
        with open(slash, "w") as f:
            f.write("/humanize:heavy\n")
        self.addCleanup(setattr, dispatch, "SKILL_COST", dispatch.SKILL_COST)
        dispatch.SKILL_COST = table
        BOARD.usage.update(a=reading(10, session=45), b=reading(40, fable=40, session=10), c=reading(100))
        self.assertEqual(self.auto()[1]["host"], "a")  # no skill: as before
        for prompt, more in ((slash, ()), (PROMPT, ("--skill", "humanize:heavy"))):
            BOARD.windows.clear()
            rc, out, err = self.auto(None, prompt, *more)
            self.assertEqual(out["host"], "b")
            self.assertIn("heavy 一次的 p90", err)
            self.assertIn("跳过：5 小时窗 45%，剩 55% 装不下 heavy 一次的 p90（60%）", err)
        BOARD.windows.clear()
        self.assertEqual(self.auto(None, PROMPT, "--skill", "light")[1]["host"], "a")  # no row for it: as before
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["dispatch.py", "usage", "--skill", "heavy"]), contextlib.redirect_stdout(out), \
                mock.patch.object(dispatch, "FLEET", {"dispatch": {"card_hosts": ["a", "b", "c"]}}):
            dispatch.main()
        self.assertRegex(out.getvalue(), r"账号 a：[^\n]*跳过：5 小时窗 45%，剩 55% 装不下 heavy")
        with open(table, "w") as f:  # more than a whole window: only an empty window takes it
            f.write(f"skill\tn\tmedian\tp90\tmax\nheavy\t5\t1\t{1.2 * dispatch.WINDOW_TOKENS:.0f}\t9\n")
        BOARD.usage.update(a=reading(10, session=1), b=reading(40, fable=40, session=0), c=reading(100))
        BOARD.windows.clear()
        rc, out, err = self.auto(None, slash)
        self.assertEqual(out["host"], "b")
        self.assertIn("一整窗装不下，只开在 5 小时窗还空着的账号", err)
        self.assertIn("跳过：5 小时窗 1%，剩 99% 装不下 heavy 一次的 p90（120%）", err)
        with open(table, "w") as f:  # a seat goes first, but its window, a sixth of Max 20x, cannot hold 60%
            f.write(f"skill\tn\tmedian\tp90\tmax\nheavy\t5\t1\t{0.6 * dispatch.WINDOW_TOKENS:.0f}\t9\n")
        BOARD.usage.update(a=reading(0, session=0, account="s"))
        BOARD.usage["a"]["account"]["login"] = "Claude Enterprise account"
        BOARD.windows.clear()
        rc, out, err = self.auto(None, slash)
        self.assertEqual(out["host"], "b")
        self.assertIn("跳过：5 小时窗 0%（Enterprise，约 1/6 个 Max 20x，按 20x 算 83%），剩 17% 装不下 heavy", err)

    def test_either_cli_opens_on_the_side_with_more_quota_left(self):
        def codex(week: int) -> dict:
            return {"limits": [{"label": "5h limit", "used": 0, "resets": "6pm (UTC)"},
                               {"label": "Weekly limit", "used": week, "resets": resets_in(48)}]}
        BOARD.new_name = None
        BOARD.session = {"session_id": "t-2", "transcript_path": "/h/.codex/sessions/rollout-t-2.jsonl"}
        self.addCleanup(setattr, BOARD, "session", {})
        BOARD.usage.update(a=reading(90), b=reading(100), c=reading(100))
        BOARD.codex_usage.update(a=codex(20), b=codex(30), c=codex(100))
        rc, out, err = self.auto(None, PROMPT, "--claude-or-codex")
        self.assertEqual((rc, out["host"], out["name"], BOARD.platforms[-1]), (0, "a", "codex:t-2", "codex"))
        self.assertRegex(err, r"Codex 账号 a：周 20%[^\n]*；选中")
        self.assertRegex(err, r"Claude 账号 a：周 90%[^\n]*卡 0 张")
        BOARD.windows.clear()
        BOARD.usage.update(a=reading(10))
        rc, out, err = self.auto(None, PROMPT, "--claude-or-codex")
        self.assertEqual((rc, out["host"], out["model"], BOARD.platforms[-1]), (0, "a", "opus", "claude"))
        self.assertRegex(err, r"Claude 账号 a：周 10%[^\n]*；选中")
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["dispatch.py", "usage", "--claude-or-codex"]), contextlib.redirect_stdout(out), \
                mock.patch.object(dispatch, "FLEET", {"dispatch": {"card_hosts": ["a", "b", "c"]}}):
            dispatch.main()
        self.assertIn("Codex 账号 b：周 30%", out.getvalue())
        err = io.StringIO()
        with mock.patch.object(sys, "argv", ["dispatch.py", "a", PROJ, PROMPT, "--claude-or-codex"]), \
                contextlib.redirect_stderr(err), \
                mock.patch.object(dispatch, "FLEET", {"dispatch": {"card_hosts": ["a", "b", "c"]}}):
            self.assertEqual(dispatch.main(), 1)
        self.assertIn("give `auto`", err.getvalue())

    def test_a_host_the_fleet_config_closes_to_claude_opens_codex_cards_only(self):
        shut = {"no_card_hosts": {"a": "登录没了"}}
        BOARD.usage.update(a=reading(10), b=reading(60), c=reading(100))
        BOARD.codex_usage.update(a={"limits": [{"label": "Weekly limit", "used": 5, "resets": resets_in(48)}]},
                                 b={"error": "no codex"}, c={"error": "no codex"})
        rc, out, err = self.auto(shut)
        self.assertEqual((rc, out["host"]), (0, "b"))
        self.assertIn("a：跳过：fleet 配置 no_card_hosts：登录没了", err)
        self.assertNotIn("账号 a：", err)
        BOARD.windows.clear()
        rc, out, err = self.auto(shut, PROMPT, "--claude-or-codex")
        self.assertEqual((rc, out["host"], BOARD.platforms[-1]), (0, "a", "codex"))
        BOARD.windows.clear()
        for more, rc in (((), 1), (("--codex",), 0)):
            err = io.StringIO()
            with mock.patch.object(sys, "argv", ["dispatch.py", "a", PROJ, PROMPT, *more]), mock.patch.object(dispatch.time, "sleep"), \
                    contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.object(dispatch, "FLEET", {"dispatch": shut}):
                self.assertEqual(dispatch.main(), rc, more)
            self.assertEqual("no Claude card on host 'a'" in err.getvalue(), rc == 1)

    def test_auto_opens_an_hmz_card_where_every_role_has_quota_and_no_run_is_going(self):
        week = {"limits": [{"label": "Weekly limit", "used": 5, "resets": resets_in(48)}]}
        BOARD.usage.update(a=reading(10), b=reading(60), c=reading(20))
        BOARD.codex_usage.update(a={"error": "no codex"}, b=week, c=week)
        homes = os.path.join(TMP, "hmz-auto-homes")
        for h in "abc":
            os.makedirs(os.path.join(homes, h), exist_ok=True)
        fleet = {"homes": os.path.join(homes, "<NN>")}
        roles = ("--hmz", "@user/f", "actor=claude/m:high", "reviewer=codex/n:high")
        rc, out, err = self.auto(fleet, PROMPT, *roles)
        self.assertEqual((rc, out["host"], BOARD.platforms[-1]), (0, "c", "hmz"))  # a has the most Claude quota, no Codex
        self.assertIn("它的主机上 Codex 用不了", err)
        BOARD.windows.clear()
        BOARD.windows["c:1"] = {"key": "c:1", "host": "c", "cwd": PROJ, "platform": "hmz", "status": "busy", "started_at": 0}
        self.assertEqual(self.auto(fleet, PROMPT, *roles)[1]["host"], "b")
        BOARD.windows["b:1"] = {"key": "b:1", "host": "b", "cwd": PROJ, "platform": "hmz", "status": "busy", "started_at": 0}
        BOARD.windows.pop("b:999")
        self.assertEqual(self.auto(fleet, PROMPT, *roles)[:2], (1, {}))
        BOARD.windows["c:1"]["status"] = "idle"  # its run ended: the directory is free again
        self.assertEqual(self.auto(fleet, PROMPT, *roles)[1]["host"], "c")
        rc, out, err = self.auto(fleet, PROMPT, "--hmz", "@user/f")
        self.assertEqual((rc, out), (1, {}))
        self.assertIn("name the flow's roles", err)

    def test_an_hmz_card_on_a_host_with_a_run_going_there_is_refused(self):
        BOARD.windows["a:1"] = {"key": "a:1", "host": "a", "cwd": PROJ, "platform": "hmz", "status": "busy", "started_at": 0}
        err, opened = io.StringIO(), len(BOARD.platforms)
        with mock.patch.object(sys, "argv", ["dispatch.py", "a", PROJ, PROMPT, "--hmz", "f"]), contextlib.redirect_stderr(err):
            self.assertEqual(dispatch.main(), 1)
        self.assertIn("one per directory", err.getvalue())
        self.assertEqual(len(BOARD.platforms), opened)

    def test_an_account_whose_newest_card_lost_its_login_is_skipped(self):
        BOARD.usage.update(a=reading(10), b=reading(60), c=reading(100))
        stopped = {"key": "a:1", "host": "a", "cwd": "/w", "started_at": 0, "name": "w1", "idle_seconds": 60,
                   "current_task": "Not logged in · Please run /login"}
        BOARD.windows["a:1"] = stopped
        rc, out, err = self.auto()
        self.assertEqual(out["host"], "b")
        self.assertIn("a：跳过：最近的卡 w1 停在「Not logged in · Please run /login」", err)
        BOARD.windows.pop("b:999")
        BOARD.windows["a:2"] = {**stopped, "key": "a:2", "name": "w2", "idle_seconds": 5, "current_task": "读完了"}
        self.assertEqual(self.auto()[1]["host"], "a")  # a card there wrote since: the login is back

    def test_an_account_on_hold_is_skipped(self):
        BOARD.usage.update(a=reading(10), b=reading(60), c=reading(100))
        for said in HELD:
            BOARD.windows["a:1"] = {"key": "a:1", "host": "a", "cwd": "/w", "started_at": 0, "name": "w1", "idle_seconds": 60,
                                    "current_task": said[:120]}  # the board cuts it there
            rc, out, err = self.auto()
            self.assertEqual(out["host"], "b", said)
            self.assertIn("a：跳过：最近的卡 w1 停在「" + said[:30], err)
            BOARD.windows.pop("b:999")

    def test_a_hostname_is_taken_as_the_label_it_ends_in(self):
        for host, hosts, want in (("node07", {"7", "17"}, "7"), ("node17", {"7", "17"}, "17"), ("box7", {"7", "box"}, "7"),
                                  ("7", {"7"}, "7"), ("node8", {"7"}, "node8"), ("box1", {"box1", "1"}, "box1"), ("107", {"7"}, "107")):
            self.assertEqual(dispatch.board_label(host, hosts), want, host)

    def test_a_stopped_dispatcher_is_reopened_under_its_name_on_another_account(self):
        self.addCleanup(setattr, BOARD, "close_removes", False)
        self.addCleanup(BOARD.timelines.clear)
        BOARD.close_removes = True
        BOARD.closed.clear()
        BOARD.usage.update(a=reading(10), b=reading(60), c=reading(100))
        role = "API Error: 403 Your role does not include access to this feature. Contact your organization's administrator."
        BOARD.windows["a:1"] = {"key": "a:1", "host": "a", "cwd": PROJ, "started_at": 0, "name": "proj-dispatcher",
                                "idle_seconds": 60, "current_task": role}
        BOARD.timelines["a:1"] = [[event("assistant_text", role)]]
        rc, out, err = self.auto(None, PROMPT, "--name", "proj-dispatcher")
        self.assertEqual((rc, out["host"], out["name"], BOARD.closed), (0, "b", "proj-dispatcher", ["a:1"]))

    def test_idea2todo_fills_its_prompt_and_name(self):
        BOARD.usage.update(a=reading(10), b=reading(60), c=reading(100))
        for note, says in (([], "写台账、提交。有新的要 user 定的，"), (["--note", "user 12-21 答了「1 a」。\n别再问"], "提交。user 12-21 答了「1 a」。 别再问。有新的要 user 定的，")):
            BOARD.windows.clear()
            BOARD.prompts.clear()
            out = io.StringIO()
            with mock.patch.object(sys, "argv", ["dispatch.py", "idea2todo", PROJ, *note]), mock.patch.object(dispatch.time, "sleep"), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), \
                    mock.patch.object(dispatch, "FLEET", {"dispatch": {"card_hosts": ["a", "b", "c"]}}), \
                    mock.patch.object(dispatch.runs, "runs_dir", lambda *a: RUNS):
                self.assertEqual(dispatch.main(), 0)
            said = json.loads(out.getvalue())
            self.assertRegex(said["name"], r"^proj-idea2todo-\d{4}-\d{4}$")
            text = BOARD.prompts[-1][1]
            self.assertIn(says, text)
            self.assertIn("Codex 用 $aris:idea2todo", text)
            self.assertIn("末行写【等 user 定】；没有就不写这一行；", text)
            self.assertNotIn("\n", text)

    def test_an_enterprise_seat_goes_first(self):
        seat = reading(0, session=35, resets=resets_in(10))
        seat["account"] = {"login": "Claude Enterprise account", "email": "s"}
        BOARD.usage.update(a=seat, b=reading(60, fable=60, resets=resets_in(10)), c=reading(100))
        rc, out, err = self.auto()
        self.assertEqual(out["host"], "a")  # b's week waits; what is left of a seat's window is lost every 5 h
        self.assertRegex(err, r"账号 a：无周上限（Enterprise 席位，周那行不计）[^\n]*；选中")
        BOARD.windows.clear()
        seat["limits"][0]["used"] = 80
        self.assertEqual(self.auto()[1]["host"], "b")  # a seat is skipped on its own window reaching 80%

    def test_an_enterprise_seat_window_counts_as_a_sixth_of_max_20x(self):
        def seat(session):
            r = reading(0, session=session)
            r["account"] = {"login": "Claude Enterprise account", "email": f"s{session}"}
            return r
        BOARD.usage.update(a=seat(0), b=reading(60, fable=60, session=0), c=seat(40))
        rc, out, err = self.auto()
        self.assertEqual(out["host"], "a")  # seats first, the emptier one
        self.assertIn("5 小时窗 0%（Enterprise，约 1/6 个 Max 20x，按 20x 算 83%）", err)
        self.assertEqual(self.auto()[1]["host"], "c")  # a got a card a moment ago: the other seat
        BOARD.windows["a:1"] = {**BOARD.windows.pop("a:999"), "key": "a:1"}  # the fake board's next card is a:999 again
        self.assertEqual(self.auto()[1]["host"], "a")  # both did: still a seat, the emptier
        BOARD.windows.clear()
        BOARD.usage.update(a=seat(80), c=seat(85))
        rc, out, err = self.auto()
        self.assertEqual(out["host"], "b")
        self.assertRegex(err, r"账号 a：[^\n]*跳过：5 小时窗 80%")

    def test_reset_times_read(self):
        now = datetime.datetime(2026, 11, 27, 15, 0, tzinfo=datetime.timezone.utc).timestamp()
        self.assertEqual(dispatch.reset_at("Dec 2, 9pm (UTC)", now),
                         datetime.datetime(2026, 12, 2, 21, 0, tzinfo=datetime.timezone.utc).timestamp())
        self.assertEqual(dispatch.reset_at("Jan 1, 12am (UTC)", now),
                         datetime.datetime(2027, 1, 1, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        self.assertEqual(dispatch.reset_at("6:20pm (UTC)", now),
                         datetime.datetime(2026, 11, 27, 18, 20, tzinfo=datetime.timezone.utc).timestamp())
        self.assertEqual(dispatch.reset_at("2pm (UTC)", now),
                         datetime.datetime(2026, 11, 28, 14, 0, tzinfo=datetime.timezone.utc).timestamp())
        self.assertEqual(dispatch.reset_at("Dec 2, 9pm (UTC) · day 2 of 7", now),
                         datetime.datetime(2026, 12, 2, 21, 0, tzinfo=datetime.timezone.utc).timestamp())
        self.assertEqual(dispatch.reset_at("6:20pm (UTC) · 23m of 5h", now),
                         datetime.datetime(2026, 11, 27, 18, 20, tzinfo=datetime.timezone.utc).timestamp())
        self.assertEqual(dispatch.reset_at("", now), math.inf)
        self.assertEqual(dispatch.reset_at("Dec 2, 9pm (Nowhere/Zone)", now), math.inf)


def event(kind: str, text: str = "", tool: str | None = None, by: str | None = None, minute: int = 0) -> dict:
    return {"ts": f"2026-11-27T10:{minute:02d}:00.000Z", "kind": kind, "text": text, "tool": tool,
            "extra": {"by": by} if by else {}}


class Cards(unittest.TestCase):
    """cards, tl and close: what the dispatcher reads and does to cards already on the board."""

    def setUp(self):
        BOARD.windows.clear()
        BOARD.closed.clear()
        BOARD.timelines.clear()
        BOARD.add("h2:5", "proj-w05")
        BOARD.windows["h2:5"].update(cwd=PROJ, triage="completed", model_label="Fable 5.2")
        BOARD.add("h1:6", "other-w06")

    def cli(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["dispatch.py", *argv]), mock.patch.object(dispatch.time, "sleep"), \
                contextlib.redirect_stdout(out):
            rc = dispatch.main()
        return rc, out.getvalue()

    def test_say_types_into_the_named_card_as_this_session(self):
        BOARD.prompts.clear()
        BOARD.senders.clear()
        BOARD.windows["h1:6"]["session_id"] = "s-me"
        dispatch.me.cache_clear()
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s-me"}):
            rc, out = self.cli("say", "proj-w05", "收尾吧", "然后写交接")
        self.assertEqual((rc, BOARD.prompts, BOARD.senders), (0, [("h2:5", "收尾吧 然后写交接")], ["other-w06"]))
        self.assertIn("sent to h2:5", out)
        BOARD.prompts.clear()
        BOARD.windows["h2:5"].update(status="waiting", waiting_for="AskUserQuestion")
        rc, out = self.cli("say", "proj-w05", "/goal clear")
        BOARD.windows["h2:5"].update(status="idle", waiting_for=None)
        self.assertEqual((rc, BOARD.prompts), (3, []))
        self.assertIn("sits on a dialog (AskUserQuestion)", out)

    def test_say_refuses_a_goal_too_long_to_register(self):
        BOARD.prompts.clear()
        rc, out = self.cli("say", "proj-w05", "/goal " + "字" * dispatch.GOAL_MAX_CHARS)
        self.assertEqual((rc, BOARD.prompts), (4, []))

    def test_cards_one_line_each_and_a_filter(self):
        rc, out = self.cli("cards")
        self.assertEqual((rc, len(out.splitlines())), (0, 2))
        self.assertIn(f"h2:5\tproj-w05\th2\tcompleted\tFable 5.2\t{PROJ}", out)
        self.assertEqual(self.cli("cards", "proj-")[1].count("\n"), 1)

    def test_tl_prints_the_last_events_in_time_order(self):
        BOARD.timelines["h2:5"] = [[event("assistant_text", "second", minute=2), event("user_text", "first", by="web"),
                                    event("tool_use", tool="Bash", minute=3) | {"extra": {"command": "ls"}}]]
        rc, out = self.cli("tl", "proj-w05", "2", "40")
        self.assertEqual(out.splitlines(), ['11-27T10:02:00 assistant_text: second',
                                            '11-27T10:03:00 tool_use Bash: {"command": "ls"}'])

    def test_last_prints_what_the_card_wrote_with_its_line_breaks(self):
        BOARD.timelines["h2:5"] = [[event("assistant_text", "old"), event("assistant_text", "【等 user 定】\nA 还是 B", minute=1),
                                    event("tool_use", tool="Bash", minute=2), event("user_text", "hi", by="web", minute=3),
                                    event("assistant_text", "x" * 50, minute=4)]]
        rc, out = self.cli("last", "proj-w05", "2", "20")
        self.assertEqual(out.splitlines(), ["--- 11-27T10:01:00", "【等 user 定】", "A 还是 B", "--- 11-27T10:04:00", "x" * 19 + "…"])

    def test_model_switches_the_card_and_says_why_it_could_not(self):
        BOARD.models.clear()
        BOARD.refuse_model = set()
        self.assertEqual((self.cli("model", "proj-w05", "opus")[0], BOARD.models), (0, [("h2:5", "opus")]))
        BOARD.refuse_model = {"fable", "opus"}
        BOARD.windows["h2:5"].update(status="waiting", waiting_for="AskUserQuestion")
        rc, out = self.cli("model", "proj-w05", "opus")
        BOARD.refuse_model = set()
        self.assertEqual(rc, 3)
        self.assertIn("the card sits on a dialog (AskUserQuestion)", out)

    def test_rename_gives_a_card_the_name_no_other_card_has(self):
        self.addCleanup(BOARD.windows["h2:5"].update, name="proj-w05", status="idle", waiting_for=None)
        BOARD.prompts.clear()
        rc, out = self.cli("rename", "h2:5", "other-w06")
        self.assertEqual((rc, BOARD.prompts), (1, []))
        self.assertIn("is the name of card h1:6", out)
        BOARD.windows["h2:5"].update(status="waiting", waiting_for="AskUserQuestion")
        self.assertEqual((self.cli("rename", "h2:5", "proj-dispatcher")[0], BOARD.prompts), (3, []))
        BOARD.windows["h2:5"].update(status="working", waiting_for=None)
        self.assertEqual(self.cli("rename", "h2:5", "proj-dispatcher"), (0, "h2:5 (proj-w05) → proj-dispatcher\n"))
        self.assertEqual(BOARD.prompts, [("h2:5", "/rename proj-dispatcher")])
        BOARD.honor_rename = False
        self.addCleanup(setattr, BOARD, "honor_rename", True)
        rc, out = self.cli("rename", "h2:5", "proj-lead")
        self.assertEqual(rc, 3)
        self.assertIn("did not show on the board within 30 s", out)

    def test_usage_prints_one_line_per_account(self):
        rc, out = self.cli("usage")
        self.assertEqual(rc, 0)
        self.assertRegex(out, r"账号 [^\n]*5 小时窗")

    def test_close_once_the_handoff_is_the_last_thing_it_did(self):
        BOARD.timelines["h2:5"] = [[event("user_text", "收尾吧", by="dispatcher"),
                                    event("assistant_text", "交接已写完，可以关卡", minute=1),
                                    event("user_text", "Stop hook feedback: goal not met", minute=2),
                                    event("assistant_text", "还在等 user", minute=3),
                                    event("user_text", "我是派单员：照常", by="dispatcher", minute=4)]]
        rc, out = self.cli("close", "proj-w05")
        self.assertEqual((rc, json.loads(out)["closed"], BOARD.closed), (0, True, ["h2:5"]))

    def test_close_an_hmz_card_once_its_run_ended_and_its_claim_is_gone(self):
        ledger = os.path.join(PROJ, dispatch.LEDGER)
        os.makedirs(os.path.dirname(ledger), exist_ok=True)
        self.addCleanup(lambda: os.path.exists(ledger) and os.remove(ledger))
        BOARD.timelines["h2:5"] = [[event("assistant_text", "ok")]]
        BOARD.windows["h2:5"].update(platform="hmz", name=None, cwd=PROJ, status="busy", transcript_path="/h/epic.jsonl")
        with open(ledger, "w") as f:
            f.write("- [ ] [认领 hmz@h2 12-27 20:00] item\n- [ ] [认领 hmz@h3 12-27 20:00] another host's\n")
        self.assertEqual((self.cli("close", "h2:5")[0], BOARD.closed), (5, []))  # still running
        BOARD.windows["h2:5"]["status"] = "idle"
        rc, out = self.cli("close", "h2:5")
        self.assertEqual((rc, len(json.loads(out)["claims"]), BOARD.closed), (5, 1, []))
        with open(ledger, "w") as f:
            f.write("- [ ] [认领 hmz@h3 12-27 20:00] another host's\n")
        self.assertEqual((self.cli("close", "h2:5")[0], BOARD.closed), (0, ["h2:5"]))

    def test_close_refuses_a_codex_card_whose_session_still_claims_an_item(self):
        ledger = os.path.join(PROJ, dispatch.LEDGER)
        os.makedirs(os.path.dirname(ledger), exist_ok=True)
        self.addCleanup(lambda: os.path.exists(ledger) and os.remove(ledger))
        BOARD.timelines["h2:5"] = [[event("assistant_text", "交接已写完，可以关卡")]]
        for name in ("检查一条评测的首败步骤", None, "proj-w05"):  # a title Codex gave it, none yet, the --name it was opened with
            BOARD.windows["h2:5"].update(platform="codex", name=name, cwd=PROJ, session_id="t-1")
            with open(ledger, "w") as f:
                f.write("- [ ] [认领 codex:t-1@h2 12-29 05:59] item\n  - [ ] [认领 codex:t-1] sub-item\n"
                        "- [ ] [认领 codex:t-10@h2 12-29 05:59] another's\n- [x] done\n")
            rc, out = self.cli("close", "h2:5")
            self.assertEqual((rc, len(json.loads(out)["claims"]), BOARD.closed), (5, 2, []))
        with open(ledger, "w") as f:
            f.write("- [ ] [认领 codex:t-10@h2 12-29 05:59] another's\n")
        self.assertEqual((self.cli("close", "h2:5")[0], BOARD.closed), (0, ["h2:5"]))

    def test_close_refuses_without_a_handoff_or_after_input_or_tool_calls(self):
        BOARD.timelines["h2:5"] = [[event("assistant_text", "做完了")]]
        rc, out = self.cli("close", "h2:5")
        self.assertEqual((rc, BOARD.closed), (5, []))
        self.assertIn("no 「交接已写完，可以关卡」 and no notice of a usage limit, a lost login or an account on hold", out)
        BOARD.timelines["h2:5"] = [[event("assistant_text", "交接已写完，可以关卡"),
                                    event("user_text", "先别关", by="web", minute=1),
                                    event("tool_use", tool="Bash", minute=2)]]
        rc, out = self.cli("close", "proj-w05")
        self.assertEqual((rc, BOARD.closed), (5, []))
        said = json.loads(out)
        self.assertEqual((said["typed"], said["acted"]), (["先别关"], ["Bash"]))

    def test_close_a_card_stopped_on_a_usage_limit(self):
        BOARD.timelines["h2:5"] = [[event("user_text", "做 2 和3", by="web"),
                                    event("assistant_text", "You've hit your weekly limit · resets Dec 12", minute=1),
                                    event("user_text", "Stop hook feedback: goal not met", minute=2)]]
        rc, out = self.cli("close", "proj-w05")
        self.assertEqual((rc, json.loads(out)["closed"], BOARD.closed), (0, True, ["h2:5"]))
        BOARD.closed.clear()
        BOARD.timelines["h2:5"] = [[event("assistant_text", "You've hit your session limit · resets 3pm"),
                                    event("user_text", "接着做", by="web", minute=1),
                                    event("tool_use", tool="Bash", minute=2)]]
        rc, out = self.cli("close", "proj-w05")
        self.assertEqual((rc, BOARD.closed), (5, []))  # it came back from the limit: not stopped any more

    def test_close_a_card_that_lost_its_login(self):
        role = ("API Error: 403 Your role does not include access to this feature. Contact your organization's "
                "administrator to request access.")
        for said in ("Not logged in · Please run /login", "Login reached its time limit · Please run /login", role, *HELD):
            BOARD.closed.clear()
            BOARD.timelines["h2:5"] = [[event("user_text", "todo lead"), event("assistant_text", said + "\n", minute=1)]]
            rc, out = self.cli("close", "proj-w05")
            self.assertEqual((rc, BOARD.closed), (0, ["h2:5"]), said)

    def test_a_text_that_quotes_a_notice_is_no_notice(self):
        for said in ("lead 和 w93 都停在「Not logged in · Please run /login」，所以我换账号重开了它",
                     "Not logged in · Please run /login\n\n两张卡都是这句，等你登录。",
                     "w12 撞限：You've hit your 5-hour limit · resets 3pm",
                     "If you've hit your limit, wait for the reset.",
                     "The API Error: 403 Your role does not include access to this feature came back on every call.",
                     f"lead 停在「{HELD[0]}」", f"{HELD[1]}\n\n这是另一张卡写的。"):
            self.assertIsNone(dispatch.notice(said), said)
            BOARD.timelines["h2:5"] = [[event("assistant_text", said)]]
            rc, out = self.cli("close", "proj-w05")
            self.assertEqual((rc, BOARD.closed), (5, []), said)
        for said in ("You've hit your 5-hour limit · resets 3pm (America/Los_Angeles)", "You've hit your weekly limit",
                     "You’ve reached your Fable limit. Run /usage-credits to continue or switch models with /model.",
                     "Failed to authenticate: this login reached its time limit and cannot be renewed.",
                     "Your access token could not be refreshed because your refresh token was revoked. Please log out and sign in again.",
                     *HELD):
            self.assertEqual(dispatch.notice(said + "\n"), said)

    def test_force_closes_a_card_that_can_write_no_handover_and_ends_its_record(self):
        run_dir = os.path.join(RUNS, "20261221T000000.000Z-proj-w05")
        os.makedirs(run_dir)
        self.addCleanup(shutil.rmtree, RUNS, True)
        with open(os.path.join(run_dir, "epic.jsonl"), "w") as f:
            f.write(json.dumps({"event": "began", "at": "2026-12-21T00:00:00.000Z", "host": "h2", "task": "x"}) + "\n")
        ledger = os.path.join(PROJ, "docs", "todo.md")
        os.makedirs(os.path.dirname(ledger), exist_ok=True)
        self.addCleanup(shutil.rmtree, os.path.dirname(ledger), True)
        with open(ledger, "w") as f:
            f.write("- [ ] [认领 proj-w05@h2 12-21 00:00] **item A**\n")
        BOARD.timelines["h2:5"] = [[event("user_text", "/clear", by="web")]]
        with mock.patch.object(dispatch.runs, "runs_dir", lambda *a: RUNS):
            self.assertEqual(self.cli("close", "proj-w05")[0], 5)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.cli("close", "proj-w05", "--force", " ")[0], 1)
            self.assertEqual(BOARD.closed, [])
            rc, out = self.cli("close", "proj-w05", "--force", "没装插件，起不来")
            said = json.loads(out)
            self.assertEqual((rc, BOARD.closed, said["closed"], said["run"]), (0, ["h2:5"], True, run_dir))
            self.assertIn("item A", said["claims"][0])
            with open(os.path.join(run_dir, "epic.jsonl")) as f:
                ended = json.loads(f.read().splitlines()[-1])
            self.assertEqual((ended["event"], ended["how"], ended["note"]), ("ended", "failed", "没装插件，起不来"))
            rc, out = self.cli("close", "other-w06", "--force", "x")  # no record of it, e.g. a Codex card
            self.assertEqual((rc, "run" in json.loads(out)), (0, False))

    def test_a_card_is_found_by_its_session_id_too(self):
        BOARD.windows["h2:5"]["session_id"] = "01a298e2-44f6-7652-9b9e-92cffb10afe3"
        BOARD.timelines["h2:5"] = [[event("assistant_text", "做完了")]]
        for said in ("01a298e2-44f6-7652-9b9e-92cffb10afe3", "codex:01a298e2-44f6-7652-9b9e-92cffb10afe3", "01a298e2"):
            self.assertIn("做完了", self.cli("last", said)[1])
        with self.assertRaises(SystemExit):
            self.cli("last", "01a2")

    def test_close_waits_for_the_handoff(self):
        BOARD.timelines["h2:5"] = [[event("assistant_text", "在写交接")], [event("assistant_text", "在写交接")],
                                   [event("assistant_text", "交接已写完，可以关卡")]]
        rc, out = self.cli("close", "proj-w05", "--wait", "600")
        self.assertEqual((rc, BOARD.closed), (0, ["h2:5"]))

    def test_close_waits_past_a_limit_the_card_came_back_from(self):
        back = [event("assistant_text", "You've hit your Fable limit"), event("tool_use", tool="Bash", minute=1)]
        BOARD.timelines["h2:5"] = [back, back, back + [event("assistant_text", "交接已写完，可以关卡", minute=2)]]
        rc, out = self.cli("close", "proj-w05", "--wait", "600")
        self.assertEqual((rc, BOARD.closed), (0, ["h2:5"]))

    def test_an_unknown_card_exits(self):
        with self.assertRaises(SystemExit):
            self.cli("close", "nobody")


class Usage(unittest.TestCase):
    def test_help_or_too_few_arguments_print_one_line_per_form(self):
        for argv, rc in ((["--help"], 0), (["-h"], 0), ([], 1), (["h2", PROJ], 1)):
            out = io.StringIO()
            with mock.patch.object(sys, "argv", ["dispatch.py", *argv]), contextlib.redirect_stdout(out):
                self.assertEqual(dispatch.main(), rc, argv)
            lines = out.getvalue().splitlines()
            self.assertTrue(lines and all(x.startswith("python3 dispatch.py ") for x in lines), lines)
            for form in ("--name", "--skill", "--hmz", "cards", "tl", "last", "close", "say", "model", "usage", "idea2todo"):
                self.assertTrue(any(form in x.replace("[", " ").split() for x in lines), form)

    def test_a_subcommand_prints_its_own_lines(self):
        BOARD.closed.clear()
        for argv, rc in ((["last", "--help"], 0), (["tl", "w1", "--help"], 0), (["close", "w1", "--force", "x", "-h"], 0),
                         (["say", "w1", "--help"], 0), (["cards", "-h"], 0), (["usage", "--help"], 0), (["model", "-h"], 0),
                         (["idea2todo", "--help"], 0), (["tl"], 1), (["say", "w1"], 1), (["model", "w1"], 1), (["close"], 1)):
            out = io.StringIO()
            with mock.patch.object(sys, "argv", ["dispatch.py", *argv]), contextlib.redirect_stdout(out):
                self.assertEqual(dispatch.main(), rc, argv)
            lines = out.getvalue().splitlines()
            self.assertTrue(lines and all(x.startswith(f"python3 dispatch.py {argv[0]}") for x in lines), (argv, lines))
        self.assertEqual(BOARD.closed, [])


TUNNEL ={"board": {"aggregator": "agg-host", "tunnel_port": BOARD.server.server_address[1]}}


def board_url(fleet: dict, board_dir: str = "board", **env: str) -> str:
    """board_config()'s URL for the fake checkout `board_dir`, with CLAUDE_BOARD_URL unset unless in `env`."""
    with mock.patch.dict(os.environ, CLAUDE_BOARD_DIR=os.path.join(TMP, board_dir), **env), \
            mock.patch.object(dispatch, "FLEET", fleet):
        if "CLAUDE_BOARD_URL" not in env:
            del os.environ["CLAUDE_BOARD_URL"]
        return dispatch.board_config()[0]


class BoardUrl(unittest.TestCase):
    def test_env_url_wins(self):
        self.assertEqual(board_url(TUNNEL, CLAUDE_BOARD_URL="http://board.example:9"), "http://board.example:9")

    def test_board_without_peers_uses_the_tunnel_port(self):
        self.assertEqual(board_url(TUNNEL), BOARD.url)

    def test_board_with_peers_uses_the_local_port(self):
        self.assertEqual(board_url(TUNNEL, "aggregating-board"), "http://127.0.0.1:1")

    def test_no_tunnel_port_uses_the_local_port(self):
        self.assertEqual(board_url({"board": {"aggregator": "agg-host"}}), "http://127.0.0.1:1")

    def test_closed_tunnel_exits_with_the_ssh_command(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
        with self.assertRaises(SystemExit) as e:
            board_url({"board": {"aggregator": "agg-host", "tunnel_port": closed}})
        self.assertIn(f"ssh -N -L {closed}:127.0.0.1:1 agg-host", str(e.exception.code))

    def test_peers_in_the_callers_environment_do_not_count(self):
        self.assertEqual(board_url(TUNNEL, FLEET_PEERS="b=http://127.0.0.1:7880"), BOARD.url)


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=2).result
    failed = len(result.failures) + len(result.errors)
    print(f"\nPassed: {result.testsRun - failed}, Failed: {failed}")
    sys.exit(0 if result.wasSuccessful() else 1)
