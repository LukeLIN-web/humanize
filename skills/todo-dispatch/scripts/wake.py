"""Wake the dispatcher when something it waits on is done, instead of at the next /loop tick; with
--round, also be the /loop of a card whose CLI has none (Codex).

    python3 wake.py [<repo> ...] [--card <name or key>] [--todo docs/todo.md] [--every 120] [--round <s>] [--once]
    python3 wake.py --lead --round <s> [--card <name or key>]

The /loop stays; this only adds a round between its ticks. Every --every seconds, with no model
call, it checks each repo for
- an item of the work-tree ledger that became done since the last check (read with scan.ledger),
  while the ledger still has an open, unclaimed item (one that may have waited on it);
- a GitHub issue that closed since the last check and blocks an issue that is still open;
- a relay log (orchestrate's relay-watch.sh) that an open item names and that logged SEND_FAILED or
  RELAY_END, or went quiet, since the last check (scan.scan_relays): a relay started on another host
  cannot reach the dispatcher's card when that host's board does not see it, and its job waits.
On either it types `todo dispatch（…）` into the dispatcher's card, the line the /loop sends, with
what was done. Only into an idle card: a busy one is mid-round, so the events wait for the next
check (the state is not advanced until the line went in). With --round, the card also gets
the line its /loop would send, `todo dispatch` (`todo lead` with --lead), once no line went in from
here for that many seconds: Codex has no /loop or CronCreate, so this is its timer. Any line it types
restarts the count, and a busy card gets the line once idle, as a /loop does; each line tells the board
the count (`every`), which shows the timer on the card as it shows a /loop. --lead wakes the lead's
card: no repo checks, only the round line, with its own wake-lead.json / wake-lead.pid, so it runs
beside the dispatcher's copy in the same checkout. The card is --card (a key or a name), else the one holding this session (dispatch.session_id: Claude Code's
session id, a Codex card's thread id), i.e. the session that started it, so a rename does not lose it. Its
own state is <first repo>/.humanize/dispatch-scan/wake.json, apart from scan.py's, so a wake never
takes a change away from the round it starts. One copy runs per first repo, and one --lead (wake.pid there, as
host:pid), whichever host it starts on: a start replaces the copy already running, and a copy on another
host, which it cannot kill, exits by itself at its next check. It also exits once the card has been off
the board an hour.
"""
import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time

import dispatch
import scan

GONE = 3600  # the dispatcher's card off the board this long: it was closed, stop waking it
HOST = socket.gethostname()


def gh(top: str, *args: str) -> list | None:
    """A gh read in repo `top`, as JSON; None when gh could not answer (no GitHub remote, offline)."""
    try:
        r = subprocess.run(["gh", *args], cwd=top, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return json.loads(r.stdout or "[]") if r.returncode == 0 else None


def closed_issues(top: str) -> set[int] | None:
    """The numbers of the repo's most recently closed issues."""
    got = gh(top, "issue", "list", "--state", "closed", "--limit", "50", "--json", "number")
    return None if got is None else {i["number"] for i in got}


def blocks_open(top: str, n: int) -> list[int]:
    """The open issues issue `n` blocks."""
    got = gh(top, "api", f"repos/{{owner}}/{{repo}}/issues/{n}/dependencies/blocking") or []
    return [i["number"] for i in got if i.get("state") == "open"]


def check(top: str, todo: str, last: dict, keep: dict, now: float) -> list[str]:
    """What became done in `top` since `last`, as lines for the wake message; fills `keep`."""
    path = os.path.join(top, todo)
    try:
        with open(path, encoding="utf-8") as f:
            items = scan.ledger(f.read())
    except OSError:
        items = {}
    keep["done"] = sorted(t for t, it in items.items() if it["state"] == "x")
    waiting = any(it["state"] == " " and not it["parent"] for it in items.values())
    said = []
    if "done" in last and waiting:
        said += [f"做完「{scan.short(t, 40)}」" for t in keep["done"] if t not in set(last["done"])]
    closed = closed_issues(top)
    keep["closed"] = sorted(closed) if closed is not None else last.get("closed", [])
    if closed is not None and "closed" in last:
        for n in sorted(closed - set(last["closed"])):
            if blocked := blocks_open(top, n):
                said.append(f"#{n} 关了，解锁 " + "、".join(f"#{b}" for b in blocked))
    relays: list[str] = []
    if items:
        scan.scan_relays(path, last, relays, keep, now)
    if relays and "relays" in last:
        kinds = [x.split("（", 1)[0] for x in relays]
        said.append("接力：" + "、".join(f"{k} {kinds.count(k)} 件" for k in dict.fromkeys(kinds)))
    return said


def card(said: str) -> dict | None:
    """The card named by key or name; with `said` empty, the one holding this session."""
    sid = dispatch.session_id()
    return next((w for w in dispatch.cards().values()
                 if ((w.get("name") == said or w["key"] == said) if said else sid and w.get("session_id") == sid)), None)


def tick(name: str, tops: list[str], todo: str, state: str, now: float, every: float = 0, lead: bool = False) -> str:
    """One check; returns what it did, for the log. `every`: --round; `lead`: --lead."""
    last = scan.state_of(state)
    keep: dict = {"seen": last.get("seen", now), "repos": {}, "sent": last.get("sent", now)}
    said = []
    for top in [] if lead else tops:
        keep["repos"][top] = {}
        said += [f"[{os.path.basename(top)}] {x}" if len(tops) > 1 else x
                 for x in check(top, todo, last.get("repos", {}).get(top, {}), keep["repos"][top], now)]
    w = card(name)
    if w:
        keep["seen"] = now
    elif now - keep["seen"] > GONE:
        return "gone"
    did = "quiet"
    line = "todo lead" if lead else "todo dispatch"
    if said or every and now - keep["sent"] >= every:
        why = "；".join(said) or "定时"
        if not w or w.get("status") != "idle":
            return f"held（{'卡不在' if not w else w.get('status')}）：{why}"
        r = dispatch.call("POST", f"/api/windows/{w['key']}/prompt",
                          {"text": scan.short(f"{line}（{why}）" if said else line, 600), "by": "todo-wake",
                           "every": every})
        if not r.get("ok"):
            return f"NOT sent: {r.get('error')}"
        keep["sent"] = now
        did = "sent: " + why
    with open(state + ".new", "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False, indent=1)
    os.replace(state + ".new", state)
    return did


def owner(pidfile: str) -> str:
    """The copy wake.pid names, as host:pid; "" with no wake.pid."""
    try:
        with open(pidfile) as f:
            got = f.read().strip()
    except OSError:
        return ""
    return got if ":" in got else f"{HOST}:{got}"  # a bare pid, written before host:pid, is this host's


def running(pidfile: str) -> int:
    """The pid of the wake.py that wake.pid names, if it runs on this host; else 0."""
    host, _, pid = owner(pidfile).rpartition(":")
    if host != HOST:
        return 0
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return int(pid) if b"wake.py" in f.read() else 0
    except (OSError, ValueError):
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("repos", nargs="*", help="the repos the dispatcher scans (default: the current checkout)")
    ap.add_argument("--card", default="", help="the dispatcher's card, by name or key "
                                                "(default: the card holding this session)")
    ap.add_argument("--todo", default="docs/todo.md", help="the ledger, relative to each repo's top")
    ap.add_argument("--every", type=float, default=120, help="seconds between checks")
    ap.add_argument("--round", type=float, default=0, help="also send the round line when none went in for this "
                                                          "many seconds: the timer of a card with no /loop (Codex)")
    ap.add_argument("--lead", action="store_true", help="the lead's card: only the round line `todo lead`, no "
                                                        "repo checks, its own wake-lead.json / wake-lead.pid")
    ap.add_argument("--once", action="store_true", help="one check, then exit")
    a = ap.parse_args()
    tops = list(dict.fromkeys(scan.git("-C", r, "rev-parse", "--show-toplevel").strip() for r in a.repos or ["."]))
    home = os.path.join(tops[0], ".humanize", "dispatch-scan")
    os.makedirs(home, exist_ok=True)
    if not os.path.exists(os.path.join(home, ".gitignore")):
        with open(os.path.join(home, ".gitignore"), "w") as f:
            f.write("*\n")
    role = "wake-lead" if a.lead else "wake"
    state, pidfile = os.path.join(home, f"{role}.json"), os.path.join(home, f"{role}.pid")
    me = f"{HOST}:{os.getpid()}"
    if not a.once:
        if pid := running(pidfile):
            os.kill(pid, signal.SIGTERM)
            print(f"replaced pid {pid}", flush=True)
        with open(pidfile, "w") as f:
            f.write(me)
    while True:
        if not a.once and (who := owner(pidfile)) != me:  # a copy started since, maybe on another host
            print(time.strftime("%m-%d %H:%M:%S"), f"replaced by {who or 'nobody (no wake.pid)'}", flush=True)
            return 0
        try:
            did = tick(a.card, tops, a.todo, state, time.time(), a.round, a.lead)
        except Exception as e:  # the board not answering, or answering garbage: try again next check
            did = f"skipped: {e!r}"
        print(time.strftime("%m-%d %H:%M:%S"), did, flush=True)
        if a.once or did == "gone":
            return 0
        time.sleep(a.every)


if __name__ == "__main__":
    sys.exit(main())
