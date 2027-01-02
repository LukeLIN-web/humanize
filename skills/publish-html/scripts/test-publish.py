#!/usr/bin/env python3
"""Offline tests for publish.py, reply.py and publish.sh, on a repo, homes and a stand-in claude written here.
Nothing is published. publish.sh runs in its own tmux server (TMUX_TMPDIR points into the temp directory).

Run:  python3 skills/publish-html/scripts/test-publish.py   (exit 0 = all pass)
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.environ.get("PUBLISH_HTML_SCRIPTS") or os.path.dirname(os.path.realpath(__file__))
TMP = os.path.realpath(tempfile.mkdtemp())
atexit.register(shutil.rmtree, TMP, True)
REPO = os.path.join(TMP, "repo")
PAGE = '<!DOCTYPE html>\n<meta charset="utf-8"><title>T_page</title>\n'
LIMIT = "You've hit your 5-hour limit · resets 9pm (UTC)"

# what claude writes for one turn, by MODE; it stays open afterwards, as the real one does
CLAUDE = '''#!%s
import json, os, sys, time
args = sys.argv[1:]
path = os.path.join(os.environ["HOME"], ".claude", "projects", "".join(c if c.isalnum() else "-" for c in os.getcwd()))
os.makedirs(path, exist_ok=True)
name = args[args.index("--session-id") + 1] if "--session-id" in args else "x"
said = lambda text, model="m": {"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": text}]}}
rows = [{"type": "user", "message": {"content": args[-1]}}]
if os.environ["MODE"] == "limit":
    print(%r)
    rows += [said(%r, "<synthetic>")]
else:
    rows += [said("working"), said("prompt was: " + args[-1]), {"type": "system", "subtype": "turn_duration"}]
with open(os.path.join(path, name + ".jsonl"), "w") as f:
    f.writelines(json.dumps(r, separators=(",", ":")) + "\\n" for r in rows)
sys.stdout.flush()
time.sleep(60)
''' % (sys.executable, LIMIT, LIMIT)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def login(home, account, trusts=()):
    write(os.path.join(home, ".claude.json"), json.dumps(
        {**({"oauthAccount": {"emailAddress": account + "@example.com"}} if account else {}),
         "projects": {p: {"hasTrustDialogAccepted": True} for p in trusts}}))


class Case(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(REPO, True)
        self.home = os.path.join(TMP, "h1")  # this host is "1"; its ~ is also homes with <NN> = 1
        for n in "1234":
            shutil.rmtree(os.path.join(TMP, "h" + n), True)
        login(self.home, "me")
        os.chmod(write(os.path.join(TMP, "bin/hostname"), '#!/bin/sh\necho "${BOX:-box1}"\n'), 0o755)
        self.env = {**os.environ, "HOME": self.home, "HUMANIZE_FLEET_CONFIG": os.path.join(TMP, "fleet.yaml"),
                    "TMUX_TMPDIR": TMP, "PATH": os.path.join(TMP, "bin") + ":" + os.environ["PATH"]}
        self.env.pop("CLAUDE_CONFIG_DIR", None)
        self.fleet(["1", "2", "3"])
        self.manifest(pages={"docs/html/a.html": {"url": "U"}})
        write(os.path.join(REPO, "docs/html/a.html"), PAGE)
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=REPO, check=True,
                       capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")

    def fleet(self, cards, no_cards=()):
        write(os.path.join(TMP, "fleet.yaml"), json.dumps({"dispatch": {
            "homes": os.path.join(TMP, "h<NN>"), "card_hosts": cards, "no_card_hosts": {h: "why" for h in no_cards}}}))

    def manifest(self, **cfg):
        write(os.path.join(REPO, "docs/html/publish.json"), json.dumps({"title_prefix": "T_", "leak": "zzz", **cfg}))

    def run_script(self, name, *args, commit=True, **env):
        if commit:
            self.commit()
        cmd = [sys.executable] if name.endswith(".py") else ["bash"]
        return subprocess.run([*cmd, os.path.join(HERE, name), *args], cwd=REPO, env={**self.env, **env}, text=True,
                              capture_output=True, timeout=90)

    def items(self, *args, **kw):
        p = self.run_script("publish.py", *args, **kw)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)


class Plan(Case):
    def test_a_batch_is_a_publish_files_call(self):
        self.manifest(pages={"docs/html/a.html": {"url": "U", "files": ["m/*.txt"]}})
        for name in ("keep", "old"):
            write(os.path.join(REPO, "docs/html/m", name + ".txt"), name)
        def files(batch):
            for f in batch["files"]:
                with open(f["path"], encoding="utf-8") as g:
                    yield f["as"], g.read()
        page = ("index.html", PAGE)
        item, = self.items()
        self.assertEqual([(list(files(b)), b["remove"]) for b in item["batches"]],
                         [([page, ("m/keep.txt", "keep"), ("m/old.txt", "old")], [])])
        self.assertRegex(self.run_script("publish.py", "--mark", "docs/html/a.html").stdout, "^还没发的页：无")
        self.assertEqual(self.items(), [])
        os.remove(os.path.join(REPO, "docs/html/m/old.txt"))
        write(os.path.join(REPO, "docs/html/m/new.txt"), "new")
        item, = self.items()
        self.assertEqual([(list(files(b)), b["remove"]) for b in item["batches"]],
                         [([page, ("m/new.txt", "new")], ["m/old.txt"])])

    def test_publishes_head_not_the_working_tree(self):
        path = os.path.join(REPO, "docs/html/a.html")
        item, = self.items()
        self.assertEqual((item["uncommitted"], item["last_version"]), (False, None))
        write(path, PAGE + "half-done")
        item, = self.items(commit=False)
        self.assertTrue(item["uncommitted"])
        with open(item["batches"][0]["files"][0]["path"], encoding="utf-8") as f:
            self.assertEqual(f.read(), PAGE)
        # another session commits its edit between the publish and the mark: that edit is still to be published
        self.commit()
        p = self.run_script("publish.py", *item["mark"].split(), "v1", commit=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        item, = self.items()
        self.assertEqual((item["last_version"], item["uncommitted"]), ("v1", False))
        with open(item["batches"][0]["files"][0]["path"], encoding="utf-8") as f:
            self.assertEqual(f.read(), PAGE + "half-done")

    def test_an_uncommitted_page_is_a_problem(self):
        os.remove(os.path.join(REPO, "docs/html/a.html"))
        self.commit()
        write(os.path.join(REPO, "docs/html/a.html"), PAGE)
        item, = self.items(commit=False)
        self.assertEqual(item["batches"], [])
        self.assertIn("还没提交", item["problems"][0])

    def test_many_files_are_split(self):
        self.manifest(pages={"docs/html/a.html": {"url": "U", "files": ["m/*"]}})
        for i in range(300):
            write(os.path.join(REPO, "docs/html/m", str(i)), "x")
        batches = self.items()[0]["batches"]
        self.assertEqual([len(b["files"]) for b in batches], [250, 51])
        self.assertEqual(batches[0]["files"][0]["as"], "index.html")

    def test_a_page_without_url_needs_new(self):
        self.manifest(pages={"docs/html/a.html": {"url": None}})
        self.assertEqual(self.items(), [])
        self.assertIsNone(self.items("--new", "docs/html/a.html")[0]["url"])
        self.assertIn("先登记再 --new", self.run_script("publish.py", "--new", "docs/html/b.html").stderr)


class Elsewhere(Case):
    """this host is logged in to an account that may not publish"""

    def setUp(self):
        super().setUp()
        self.manifest(allow_accounts=["them"], pages={"docs/html/a.html": {"url": "U"}, "docs/html/n.html": {"url": None}})
        write(os.path.join(REPO, "docs/html/n.html"), PAGE)

    def refused(self, *args):
        p = self.run_script("publish.py", *args)
        self.assertEqual(p.returncode, 1, p.stdout)
        return p.stderr

    def test_command_for_the_host_that_has_the_account_and_trusts_the_repo(self):
        os.symlink(REPO, os.path.join(TMP, "h2link")) if not os.path.islink(os.path.join(TMP, "h2link")) else None
        login(os.path.join(TMP, "h2"), "them", ["/elsewhere", os.path.join(TMP, "h2link")])
        login(os.path.join(TMP, "h3"), "other", [REPO])
        err = self.refused()
        self.assertIn("docs/html/a.html（them）", err)
        self.assertIn("主机 2（账号 them）：\n", err)
        self.assertIn(f"\"$K\" \"$S\" box2 1900 'cd {TMP}/h2link && git log -1 --format=%h && "
                      f"PUBLISH_HTML_MODEL=haiku bash {HERE}/publish.sh';", err)
        self.assertNotIn("主机 3", err)
        self.assertNotIn("n.html", err)
        err = self.refused("--new", "docs/html/n.html")
        self.assertIn("docs/html/n.html（them）", err)
        self.assertIn("publish.sh --new docs/html/n.html';", err)
        self.assertIn("先登记再 --new", self.refused("--new", "docs/html/b.html"))

    def test_no_host_has_the_account(self):
        login(os.path.join(TMP, "h2"), "other", [REPO])
        login(os.path.join(TMP, "h3"), None)
        login(os.path.join(TMP, "h4"), "them", [REPO])
        self.fleet(["1", "2", "3"], no_cards=["4"])
        err = self.refused()
        self.assertIn("没有机器登着名单里的账号", err)
        for said in ("1 me", "2 other", "3 没登录", "4 them（集群配置写了不在这台起 claude）"):
            self.assertIn(said, err)

    def test_the_host_has_not_trusted_the_repo(self):
        login(os.path.join(TMP, "h2"), "them", ["/elsewhere"])
        self.assertIn("2 them（没信任过本仓库", self.refused())

    def test_no_fleet_config(self):
        os.remove(os.path.join(TMP, "fleet.yaml"))
        self.assertIn("换台登录这些账号的机器发", self.refused())

    def test_nothing_waits(self):
        login(self.home, "them")
        self.assertEqual(self.run_script("publish.py", "--mark", "docs/html/a.html").returncode, 0)
        login(self.home, "me")
        self.assertEqual(self.items(), [])
        self.assertIn("不发", self.refused("--mark", "docs/html/a.html"))


class Reply(Case):
    def verdict(self, *rows, tail=""):
        said = {"text": lambda t: {"type": "assistant", "message": {"model": "m", "content": [{"type": "text", "text": t}]}},
                "tool": lambda t: {"type": "assistant", "message": {"model": "m", "content": [{"type": "tool_use"}]}},
                "dead": lambda t: {"type": "assistant",
                                   "message": {"model": "<synthetic>", "content": [{"type": "text", "text": t}]}},
                "user": lambda t: {"type": "user", "message": {"content": t}},
                "bg": lambda t: {"type": "user", "message": {"content": []}, "toolUseResult": {"backgroundTaskId": t}},
                "end": lambda t: {"type": "system", "subtype": "turn_duration"}}
        path = write(os.path.join(TMP, "t.jsonl"), "".join(
            json.dumps(said[k](v)) + "\n" for k, v in rows) + tail)
        p = self.run_script("reply.py", path)
        return p.returncode, (p.stdout or p.stderr).strip()

    def test_turn(self):
        turn = [("user", "go"), ("text", "on it"), ("tool", ""), ("user", "result"), ("text", "done")]
        self.assertEqual(self.verdict(*turn)[0], 3)
        self.assertEqual(self.verdict(*turn, ("end", "")), (0, "done"))
        self.assertEqual(self.verdict(*turn, ("end", ""), tail='{"type": "last-pro'), (0, "done"))
        self.assertEqual(self.verdict(*turn, ("end", ""), ("user", "more"))[0], 3)

    def test_background_command(self):
        note = ("user", "<task-notification>\n<task-id>b1</task-id>")
        rows = [("user", "go"), ("bg", "b1"), ("text", "waiting"), ("end", "")]
        self.assertEqual(self.verdict(*rows)[0], 3)
        self.assertEqual(self.verdict(*rows, note)[0], 3)
        self.assertEqual(self.verdict(*rows, note, ("text", "published"), ("end", "")), (0, "published"))

    def test_out_of_quota(self):
        rc, said = self.verdict(("user", "go"), ("dead", LIMIT))
        self.assertEqual(rc, 1)
        self.assertIn(LIMIT, said)


class Shell(Case):
    def setUp(self):
        super().setUp()
        os.chmod(write(os.path.join(TMP, "bin/claude"), CLAUDE), 0o755)

    def tearDown(self):
        subprocess.run(["tmux", "-L", "publish-html", "kill-server"], env=self.env, capture_output=True)

    def sessions(self):
        return subprocess.run(["tmux", "-L", "publish-html", "ls"], env=self.env, capture_output=True, text=True).stdout

    def test_prints_the_reply_when_the_turn_ends(self):
        p = self.run_script("publish.sh", MODE="ok", PUBLISH_HTML_TIMEOUT="10")
        self.assertEqual(p.returncode, 0, p.stderr)
        reply, live = p.stdout.split("----\n")
        self.assertEqual(reply, "prompt was: /publish-html\n")
        self.assertIn("docs/html/a.html U 版本 没记，HEAD", live)  # the stand-in claude publishes nothing
        self.assertIn("还没发的页：docs/html/a.html\n", live)
        self.assertEqual(self.sessions(), "")

    def test_the_command_for_another_host_publishes_there(self):
        self.manifest(allow_accounts=["them"], pages={"docs/html/a.html": {"url": "U"}})
        login(os.path.join(TMP, "h2"), "them", [REPO])
        os.chmod(write(os.path.join(TMP, "bin/ssh"), f'#!/bin/sh\nHOME={TMP}/h2 BOX=$1 exec bash --norc --noprofile\n'), 0o755)
        line, = [x for x in self.run_script("publish.py").stderr.splitlines() if x.startswith("K=")]
        env = {**self.env, "MODE": "ok", "PUBLISH_HTML_TIMEOUT": "10"}
        self.assertNotEqual(subprocess.run(["bash", "-c", line], env=env, capture_output=True).returncode, 0)
        self.addCleanup(subprocess.run, ["tmux", "-L", "k", "kill-server"], env=self.env, capture_output=True)
        p = subprocess.run(["bash", "-c", line.replace("<私有 socket>", "k")], env=env, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=90)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout, r"^\w+\nprompt was: /publish-html\n----\ndocs/html/a.html U 版本 没记")
        self.assertEqual(subprocess.run(["tmux", "-L", "k", "ls"], env=env, capture_output=True).stdout, b"")

    def test_says_what_is_live(self):
        self.run_script("publish.py", "--mark", "docs/html/a.html", "--version", "V7")
        out = self.run_script("publish.py", "--live", "docs/html/a.html").stdout
        self.assertRegex(out, r"^docs/html/a.html U 版本 V7，和 HEAD（\w+）一致\n还没发的页：无")
        self.assertRegex(self.run_script("publish.sh", MODE="ok").stdout, "^没有要发的页.*\n还没发的页：无")

    def test_arguments_reach_the_plan_and_the_prompt(self):
        self.manifest(pages={"docs/html/a.html": {"url": None}})
        self.assertIn("没有要发的页", self.run_script("publish.sh", MODE="ok").stdout)
        p = self.run_script("publish.sh", "--new", "docs/html/a.html", MODE="ok", PUBLISH_HTML_TIMEOUT="10")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("prompt was: /publish-html --new docs/html/a.html\n", p.stdout)

    def test_out_of_quota_stops_at_once(self):
        p = self.run_script("publish.sh", MODE="limit", PUBLISH_HTML_TIMEOUT="10")
        self.assertEqual(p.returncode, 1)
        self.assertIn(LIMIT, p.stderr)
        self.assertIn("等它重置再跑", p.stderr)
        self.assertEqual(self.sessions(), "")


if __name__ == "__main__":
    unittest.main()
