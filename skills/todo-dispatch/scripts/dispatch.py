"""Open a new Claude Code card on a claude-board host and type one prompt into it; list cards,
read one's timeline, close one that has handed over or stopped on a usage limit, a lost login or an account on hold.

    python3 dispatch.py <host> <cwd> <prompt-file> [--name <session name>] [--skill <skill>] [--autocompact <tokens>]

<host> is the board's label for the machine (the `host` field of /api/windows, e.g. "box1");
the board's own label spawns locally, a peer label spawns on that peer; a hostname that ends in
one numeric label (`node07` for "7") is taken as that label. Prints the new card's key, session name and host.

<host> `auto` picks the host by the Claude account's usage (pick_host; user 2026-11-15「你排card 要均衡一点,
不能看[一台]早就全开[那台], 忽略了[另一台] claude 没人用.」): an account whose weekly
use (all models) is at WEEK_FULL% or more or whose 5-hour window is at SESSION_FULL% or more is
skipped; then an Enterprise seat (the reading's account login says so) comes before every other
account: it has no weekly cap (its weekly bar stays at 0% however much the seat is used, 2026-12-15:
0% on day 7 of 7 with the 5-hour window at 35%), so what is left of its 5-hour window at each reset
is lost, where a capped account's unused window stays in its week (user 2026-12-17「优先把 enterprise
用完, 因为是 5 小时刷新的不用就浪费了.」). Among the seats, and then among the other accounts:
the accounts whose 5-hour window is under SESSION_BUSY% come first (user 2026-11-30「也要考虑5小时用量」);
then the accounts that got no new card in the last RECENT seconds come first, so a round's cards
spread over accounts; then the account with the most weekly quota (all models) left per hour
until its week resets, as what is left at the reset is lost (user 2026-11-06「你要考虑 reset 时间, 比如[某台]明天
reset, 就应该先用完[那台]」), then the one with fewer cards. Fable use does not rank. An account with no
weekly row (no weekly cap) comes after the capped ones. A reading with a limit whose heading is not
a "Current …" one is taken as not read: a redrawn /usage panel once put a pace mark in each bar,
the board read the mark as every heading, and an account at its weekly cap read as one with none
and got a card that stopped at once. The
5-hour window is compared as a Max PLAN_REF account would read it: what is left of it is scaled by
the account's plan (plan_scale), so 38% left on Max 5x reads as 90% used (user 2026-11-30「改.」);
weekly use stays as read, as each account's own week is what has to be used up before it resets. An Enterprise seat's window
is taken as ENTERPRISE_SCALE (a sixth of Max 20x); as even an empty one so scaled is past SESSION_FULL,
a seat is skipped on its own reading reaching SESSION_FULL instead, and of two seats the emptier goes
first. A Codex account on ChatGPT Plus (its login says so) is scaled the same way by CODEX_PLUS_SCALE, which
leaves even an empty one past SESSION_FULL: `auto` never picks it, name its host to open there (user 2026-12-24
「plus, 5 小时非常少, 感觉一个会话 都不够.」). The other ChatGPT plans show no 5-hour row and are taken as read. A task that runs a
skill (`--skill <name>`, else the `/<plugin>:<skill>` or `/<skill>` its prompt starts with) whose
SKILL_COST row gives a p90 per invocation also skips the accounts whose 5-hour window, so scaled, has
less left than that p90 takes of a WINDOW_TOKENS window, and a p90 of a whole window or more opens
only where the window is empty (user 2026-12-14「以后 humanize:skill-trace-review 这种大任务 不要放到快满的.」
「要对 每个 skill 的 token 有个估计」); with no row it picks as above. A
host whose home is not reachable at `dispatch.homes` (not on the shared disk) is never picked:
name it. A host whose newest Claude card sits on a SIGNED_OUT or ON_HOLD notice is skipped for Claude cards while that
card is on the board: its usage can read as ever (2026-12-19: an account that answered every call with a 403
was picked first, and three cards stopped there). One in `dispatch.no_card_hosts` of the fleet config
(`<host>: <reason>`) gets no Claude card, by `auto` or by name; its Codex cards open as before.
Each account's readings go to stderr. The board is reached at $CLAUDE_BOARD_URL with
$CLAUDE_BOARD_TOKEN; either one unset comes from the board checkout's own loader
($CLAUDE_BOARD_DIR, else `board.dir` of the fleet config, scripts/env.sh), except that on a
host whose own board has no peers, with `board.tunnel_port` set, an unset URL is the ssh
tunnel to the fleet's board (see board_config). A fleet config with `dispatch.card_hosts`
refuses any other host, whichever CLI.

The session name is the card's address (todo claims, issue start comments, SendMessage), and
Claude Code derives it as `<project dir>-<2 hex>`: 256 values, never checked for clashes, so any
session started later in the same dir can come up with the card's name. Every new card is renamed
(`/rename`) before the prompt goes in, to a name no other card on the board has, Claude Code
never derives, and no earlier card of the checkout had (its run record keeps the name; the todo
ledger and handoffs go on naming that card, so a reused name draws messages meant for it):
`<project dir>-w<3 hex>`, or the --name given (a repo's dispatcher is opened as
`<project dir>-dispatcher`). A --name another card has is freed first when `close` would close that card (it
stopped on a notice, or handed over): `auto` has by then read which account it stopped on. Else nothing is
opened (exit 1), and a session opening a card under the same name at the same time waits for this one
(lock_name) and then finds the name taken: of two dispatchers that see one card stopped, one reopens it. If
the board never shows the new name, the prompt still goes in and the printed JSON carries a `warning`.

`--autocompact <tokens>` starts the card's claude with that auto-compact window (at least 100000), for
that card only: a repo's dispatcher card runs /loop for days, and at the window every card shares its
context sits near 270K on every turn (user 2026-12-14). A board older than claude-board dac4469 drops it
without a word.

Each new card then switches, for that session only, to Opus (user 2026-12-10「之后还是优先开 Opus 吧。fable
开销太大了。」), and the JSON prints the `model` it switched to; a failed switch leaves the card on its
default model, `model` null and a `warning`.

The card's run record (runs.py) is opened once the prompt is in, and the JSON prints its
directory as `run`; a record that could not be written is a `warning`, never a failed dispatch.

    python3 dispatch.py <host> <cwd> <prompt-file> --codex [--name <name>] [--skill <skill>]

opens a Codex card instead (the board starts it on its own Codex model and effort). `auto` then
picks by the hosts' Codex accounts, read the same way (their weekly row, and a 5-hour one when the
account shows it), skipping the accounts `dispatch.no_codex_accounts` of the fleet config names. An account
`dispatch.week_caps` of the fleet config gives a cap (`<account>: <%>`, either CLI) is skipped at that
weekly use instead of WEEK_FULL, and its quota left per hour counts only up to the cap. The card is
not switched and gets no run record. With --name it is renamed to it (`/rename`) as a Claude card is;
without, Codex titles the thread itself. Its `name` is printed as `codex:<thread id>`, the id the card
claims todo items and signs handovers with.
--autocompact is a Claude Code flag: a Codex card, which compacts on its own, is opened without it.

    python3 dispatch.py auto <cwd> <prompt-file> --claude-or-codex [--name <name>] [--skill <skill>]

is for a task either CLI can do: the Claude and the Codex accounts are ranked together, by the order
above, and the card opens as a Claude card or a Codex card on the account that wins, so it goes to
the side with more quota left (user 2026-12-15「是比两边余量.」). The prompt must then read right on
both. The readings name each account's CLI.

    python3 dispatch.py <host> <cwd> <prompt-file> --hmz <flow> [<role>=<cli>/<model>:<effort> ...] [budget.<what>=<value> ...]

opens an hmz card instead and gives it the prompt as that flow's task (a flow of your own is
`@user/<name>` there). hmz's own `rlar` and `ralph_loop` do not fit a ledger item: their actor sits in a sandbox
with no ssh and no GPU, and `ralph_loop` has no review and goes on after the work is done until its budget is
spent. hmz names its sessions and keeps the run's record itself, so there is no
rename, no model switch and no run record of ours; `run` is its epic directory, null while hmz
has not started the flow. The roles and budget, when given, are written into the host's hmz
settings first (see hmz_setup); without them the flow runs as it was last set up in <cwd> on that
host, and hmz stops at its menu where it never was. `auto` ranks the accounts of the first role's CLI,
on the hosts where every other role's CLI has quota too. hmz holds one run per directory: a host with
one going in <cwd> is passed over by `auto` and refused by name.

    python3 dispatch.py idea2todo <cwd> [--note <text>]

opens the repo's timed idea2todo card (scan.py says when): the prompt (IDEA2TODO_PROMPT) and the name are
filled in here, <text> goes into the prompt (what the user answered to the last card's questions, and when),
and the card opens on the side with more quota left, as --claude-or-codex does (user 2026-12-14
「为啥你不发codex呢」).

Exit codes: 0 sent; 1 create failed, unknown or barred host, --name taken or no account for `auto`; 2 our card did not
show up, or more than one new card could be ours (nothing typed); 3 the prompt did not land;
4 a `/goal` prompt too long to stay a command (nothing created). With too few arguments it prints the
`python3 dispatch.py …` lines of this docstring (after a subcommand, that one's) and exits 1; 0 for
-h or --help.

    python3 dispatch.py cards [<text>]
    python3 dispatch.py tl <key|name> [<events, 20>] [<chars each, 300>]
    python3 dispatch.py last <key|name> [<messages, 3>] [<chars each, 2000>]
    python3 dispatch.py close <key|name> [--wait <seconds>]
    python3 dispatch.py close <key|name> --force <reason> [--how <failed|stopped|done>]
    python3 dispatch.py say <key|name> <text…|file>
    python3 dispatch.py model <key|name> <model>
    python3 dispatch.py rename <key|name> <new name>
    python3 dispatch.py usage [--skill <skill>] [--codex | --claude-or-codex]

<key|name> is also a session id (a Codex thread id, `codex:` before it or not) or its first 8 characters
or more.

`cards` prints one line per card (key, name, host, triage, model, cwd), only the lines holding
<text> when given. `tl` prints the card's last timeline events in time order, one line each;
`last` prints the last things the card itself wrote (assistant_text only), line breaks kept:
what it asks the user and what it handed over. `model` switches the card's session to <model>
(fable, opus); exit 3 when the board refused, with the dialog the card sits on when that is
why. `rename` types `/rename` into the card, its own when a dispatcher came up under a derived name, and
waits until the board shows the new name (a card at work takes it at once: tried on Claude Code 2.1.358);
exit 1 when another card has that name, 3 when it did not show or the card sits on a dialog. `usage` prints one line per Claude account (Codex with --codex, both with --claude-or-codex) of the hosts cards open on,
the readings `auto` picks by (for a task running <skill> with --skill). `close` closes a
card once it has handed over or stopped (an hmz card: once its run has ended): a line it wrote holds HANDOFF or is, whole, a notice of a usage
limit, a lost login or an account on hold (LIMIT: a card stopped on one can write no handover, and the dispatcher closes it once
another card has taken its work over), and after the newest such line it took no input a person
typed (person_typed) or `say` typed from this card (asked_by: a request after the handover waits
for a newer one) and made no tool call, and no open item of the ledger (LEDGER, looked up from the
card's cwd) is still claimed under its name (open_claims: a handover written for one item would leave
a claim on another dangling); else it closes nothing, prints why
and exits 5. `--wait` polls the timeline every 20 s up to that long until it can close (a
`/goal` card the goal hook keeps sending back is closed the same round); 3 when the board
refused the close. With --force it closes a card that can write no handover and shows no notice (one that never
came up) without those checks, prints the ledger items it still claims, and ends its run record
with <reason> as <how>: failed by default (the card never came up), stopped when a working card is closed
on purpose (to reopen it on another model), done when its task was done. `say` types <text>, or the content of <file>, into the card (newlines become spaces); exit 3 when it
did not land, or without typing when the card sits on a dialog (an AskUserQuestion or a
permission prompt: typed text would answer or dismiss it). Every line this script types shows on the card's timeline as sent by the card it
runs in (type_in).
"""
import csv
import datetime
import fcntl
import functools
import json
import math
import os
import random
import re
import socket
import subprocess
import sys
import time
import urllib.request
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import yaml

import runs
from fleet import CONFIG, FLEET


def board_config() -> tuple[str, str]:
    """The board's URL and token. Only a board with peers (FLEET_PEERS in its env.sh) sees every
    host; from a host whose board has none, `board.tunnel_port` means the fleet's board is the ssh
    tunnel at 127.0.0.1:<tunnel_port>, and a closed tunnel exits with the command that opens it
    (ssh target `board.aggregator`; it assumes the aggregator's board port equals this host's PORT)."""
    board = FLEET.get("board", {})
    root = os.environ.get("CLAUDE_BOARD_DIR") or board.get("dir")
    if not root:
        sys.exit("no board checkout: no fleet config with board.dir was read (no ~/.humanize/fleet.yaml on this host?). Link it to the "
                 "fleet's one config, or set HUMANIZE_FLEET_CONFIG to it, and run again; CLAUDE_BOARD_DIR "
                 "alone lists only this host unless its board has peers.")
    root = os.path.expanduser(root)
    # FLEET_PEERS unset first: a tmux server can carry a stale one from the board that spawned it
    port, token, peers = subprocess.run(
        ["bash", "-c", 'unset FLEET_PEERS; cd "$1" && source scripts/env.sh && '
                       'printf "%s\\0%s\\0%s" "$PORT" "${FLEET_API_TOKEN-}" "${FLEET_PEERS-}"', "_", root],
        capture_output=True, text=True, check=True).stdout.split("\0")
    token = os.environ.get("CLAUDE_BOARD_TOKEN") or token
    if os.environ.get("CLAUDE_BOARD_URL"):
        return os.environ["CLAUDE_BOARD_URL"], token
    tunnel = board.get("tunnel_port")
    if peers or not tunnel:
        return f"http://127.0.0.1:{port}", token
    try:
        socket.create_connection(("127.0.0.1", tunnel), timeout=5).close()
    except OSError as e:
        sys.exit(f"this host's board has no peers, so the fleet's board is the ssh tunnel at 127.0.0.1:{tunnel}, "
                 f"which is not open ({e}). Open it and keep it running (e.g. in tmux):\n"
                 f"    ssh -N -L {tunnel}:127.0.0.1:{port} {board.get('aggregator') or '<aggregator host>'}\n"
                 f"or set CLAUDE_BOARD_URL.")
    return f"http://127.0.0.1:{tunnel}", token


URL, TOKEN = board_config()
# Claude Code takes a typed burst of 800+ chars as a paste, and a pasted `/goal …` is
# a plain message, not the command (seen 2026-10-23: 795 chars set the goal, 939 did not).
GOAL_MAX_CHARS = 800
# what a card writes once its handover is in the issue or the item; `close` closes only after it
HANDOFF = "交接已写完，可以关卡"
LEDGER = "docs/todo.md"
# What Claude Code itself writes, as the card's whole reply, when it cannot call the model (matched against every
# such reply of 30 days, 528, and against 61 texts that only quote one): the login is gone or its role lost
# access (SIGNED_OUT; the last form is Codex's, in the card's last_error), the account is on hold or its plan
# unpaid (ON_HOLD), which no wait and no login brings back, or a usage limit is hit; see notice().
SIGNED_OUT = re.compile(r"[^\n·]{1,60} · Please run /login|Failed to authenticate: [^\n]*"
                        r"|API Error: 403 Your role does not include access to this feature[^\n]*"
                        r"|Your access token could not be refreshed[^\n]*")
ON_HOLD = re.compile(r"Your account is on hold and can['’]t use Claude Code\.[^\n]*"
                     r"|Claude Code can['’]t use your Claude subscription, usually because [^\n]*")
LIMIT = re.compile(r"You['’]ve (?:hit|reached) your [^.\n·]*limit"
                   r"(?: · [^\n]*|\. (?:Run|Switch|See|Visit|Upgrade) [^\n]*)?|" + SIGNED_OUT.pattern + "|" + ON_HOLD.pattern)
SESSION_FULL = 80     # a 5-hour window this full (%) gets no new card: a full one stops every card on the account
WEEK_FULL = 95        # a week this used (%) gets no new card: the few % left go to the cards already on it.
                      # Ranking by quota left per hour until the reset put 2% left an hour before the reset
                      # first; two cards opened there at 98% and every card on the account stopped within
                      # the hour (user 2026-12-05「为啥还在[那台]发」)
SESSION_BUSY = 50     # a window this full (%) goes after the emptier ones: seen 2026-11-30, a third card on a
                      # Max 5x account at 62% filled the window in 47 minutes and stopped all three
PLAN_REF = 20         # both are % of a Max 20x window, the plan they were set on; see plan_scale
RECENT = 15 * 60      # an account that got a card this recently (s) goes after the ones that did not
ENTERPRISE_SCALE = PLAN_REF / 6  # an Enterprise seat's 5-hour window, as a Max plan multiple: a seat's window
                      # held about 30M (two that filled on 2026-12-15: 30.4M and 29.7M, extract.py --spent), and
                      # no Max 20x one filled in 30 days though some spent 100-180M within 5 hours. Provisional
                      # (user 2026-12-15「可以先按 1/6 来算。然后我们先观察一下，看看对不对。」): re-measure when a
                      # Max 20x window fills
WINDOW_TOKENS = 168e6 # input-equivalent tokens (extract.py --cost's weights) that fill a Max PLAN_REF 5-hour window.
                      # Provisional: 28M, the median of the 23 windows that filled (a "hit your 5-hour limit" notice)
                      # in the 30 days to 2026-12-14, all on the two Enterprise seats (most held 22-33M, and their
                      # usage readings against what they had spent agree), times PLAN_REF / ENTERPRISE_SCALE.
                      # Re-measure on a window that filled: extract.py --spent <its host's home> <its reset - 5 h>
                      # <the notice's time>, times PLAN_REF / its scale.
CODEX_PLUS_SCALE = PLAN_REF * 5.2e6 / WINDOW_TOKENS  # a ChatGPT Plus 5-hour window as a Max plan multiple: the one that
                      # was measured filled at about 5.2M (2026-12-24, 15 sessions in 2 h 47 min)
# p90 input-equivalent tokens per invocation of each skill: extract.py --cost's table, which each new
# skill-trace-review round (open_round.py) rewrites; a cache of the transcripts in this checkout's .humanize/
SKILL_COST = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..",
                                           ".humanize", "skill-cost.tsv"))


IDEA2TODO_PROMPT = (
    "我是 {me}（{host}），派单员，照 user 定的定时 idea2todo：调 idea2todo skill（Claude Code 用 Skill 工具调 idea2todo，"
    "Codex 用 $aris:idea2todo）、不带 idea 列表，在本仓跑一整轮，照它的规矩写台账、提交。{note}有新的要 user 定的，照它第 8 步写进"
    "汇报，末行写【等 user 定】；没有就不写这一行；最后单独写一句「交接已写完，可以关卡」。")


def call(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(URL + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)


def cards() -> dict:
    return {w["key"]: w for w in call("GET", "/api/windows")["windows"]}


def ignored_dir(d: str) -> None:
    """Make `d`, a directory that git-ignores itself (scan.py's state)."""
    os.makedirs(d, exist_ok=True)
    if not os.path.exists(os.path.join(d, ".gitignore")):
        with open(os.path.join(d, ".gitignore"), "w") as f:
            f.write("*\n")


def session_id() -> str | None:
    """This session's id as the board shows it on its card: Claude Code's session id, or the thread id
    of a Codex card. None outside a session."""
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID") or None


@functools.cache
def me() -> str:
    """The card this script runs in, by name: the one holding this session's id (session_id), as
    scan.py finds the dispatcher's own card. Empty outside a session. Read once, before the first line
    goes in, so a board that stops answering reads later still gets the lines."""
    sid = session_id()
    return next((w.get("name") or w["key"] for w in cards().values() if sid and w.get("session_id") == sid), "")


def type_in(key: str, text: str) -> dict:
    """Type `text` into card `key`, named on its timeline as sent by me() (`api` when empty)."""
    return call("POST", f"/api/windows/{key}/prompt", {"text": text, "by": me()})


def notice(text: str | None, kind: re.Pattern = LIMIT) -> str | None:
    """`text` when the whole of it is a notice of `kind`; None for a text that quotes one among other words."""
    text = (text or "").strip()
    return text if kind.fullmatch(text) else None


def board_label(host: str, hosts: set[str]) -> str:
    """`host` as one of `hosts`, the board's labels: a hostname ending in exactly one numeric label is that label."""
    ends = [h for h in hosts if h.isdigit() and re.fullmatch(rf".*\D0*{h}", host)]
    return ends[0] if host not in hosts and len(ends) == 1 else host


def lock_name(want: str):
    """Hold `want`, a card's name or the `<host>:<cwd>` it opens in, for this process until it exits (keep the
    file returned), against every session of the fleet that opens a card under the same name or in the same
    place; exits when another still holds it after 5 minutes, more than an opening takes. A POSIX lock, one
    byte per name in one file: the hosts reach the file over NFS and one of them by its local path, and
    between those two flock excludes nobody (tried 2026-12-21)."""
    path = os.path.join(os.path.dirname(os.path.realpath(CONFIG)), "markers", "card-names.lock")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    f = open(path, "a")
    for _ in range(60):
        try:
            fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, zlib.crc32(want.encode()))
            return f
        except (BlockingIOError, PermissionError):
            time.sleep(5)
    sys.exit(f"another session has been opening a card as {want!r} for 5 minutes: look at `cards`; nothing opened")


def free_name(want: str) -> str | None:
    """Closes the card named `want` when `close` would (settled), and waits for it to leave the board.
    Returns why the name stays taken, None once no card has it."""
    w = next((w for w in cards().values() if w.get("name") == want), None)
    if not w:
        return None
    at, typed, acted = settled(timeline(w["key"]), "")
    if not at or typed or acted:
        return (f"{want!r} is the name of card {w['key']} on {w.get('host')}, which has neither stopped nor handed over: "
                "someone reopened it already, or it needs another name; nothing opened")
    call("POST", f"/api/windows/{w['key']}/close", {})
    for _ in range(15):
        time.sleep(2)
        if all(x.get("name") != want for x in cards().values()):
            return None
    return f"card {w['key']} ({want}) was closed and is still on the board after 30 s; nothing opened"


def claim_unique_name(key: str, cwd: str, want: str | None = None) -> tuple[str | None, str | None]:
    """`/rename` card `key` to `want` (free_name made it free), by default a `<basename of cwd>-w<3 hex>` that
    no other card on the board has and no earlier card of the checkout had (a run record's directory
    ends in its card's name). Returns (name, warning); the warning says the card still has its derived
    name because the board never showed the new one."""
    now = cards()
    name = now.get(key, {}).get("name")
    taken = {w.get("name") for k, w in now.items() if k != key}
    d = runs.runs_dir(cwd)
    had = {n.split("-", 1)[1] for n in os.listdir(d) if "-" in n} if os.path.isdir(d) else set()
    base = os.path.basename(cwd)
    want = want or random.choice([n for n in (f"{base}-w{i:03x}" for i in range(4096)) if n not in taken | had])
    r = type_in(key, f"/rename {want}")
    if r.get("ok"):
        for _ in range(15):
            time.sleep(2)
            if cards().get(key, {}).get("name") == want:
                return want, None
    why = f"session name {name!r} is derived, so a later session can take it" if name else "the card has no session name"
    how = "did not show on the board within 30 s" if r.get("ok") else f"was not typed ({r})"
    return name, f"{why}, and `/rename {want}` {how}: claims and messages by name can reach the wrong card"


# The rows pick_host reads, per CLI: the weekly one (all models) and the 5-hour one.
WEEK_ROW = {"claude": "Current week (all models)", "codex": "Weekly limit"}
SESSION_ROW = {"claude": "Current session", "codex": "5h limit"}


def usage(host: str, cli: str = "claude") -> dict:
    """The host's Claude (or Codex) usage as the board reads it off /usage. A reading still `refreshing` is
    the panel's cached paint, which can lack a row: 2026-12-08 it lacked the Fable row of an
    account at Fable 100%, read as 0%, and three new cards opened on Fable were refused at once.
    Such a reading is asked for once more, then taken as not read (no `limits`)."""
    for _ in range(2):
        r = call("POST", "/api/usage", {"host": host, "cli": cli})
        if not r.get("refreshing"):
            return r
    return {"error": "the /usage panel was still refreshing (its cached paint can lack a row)"}


def row(limits: list[dict], label: str) -> dict | None:
    """The row named `label`. The panel may append a ` · <note>` to a row's name (2026-12-22:
    "Current week (all models) · Up to 2x"); an exact match then missed the weekly row, every
    Max account read as having no weekly limit, and `auto` split cards by count alone."""
    return next((x for x in limits if str(x.get("label")).split(" · ")[0] == label), None)


def plan_scale(host: str) -> int | None:
    """The host's Claude plan as a multiple of Pro (Max 5x: 5, Max 20x: 20), off `rateLimitTier` in
    the .credentials.json of its home at `dispatch.homes`; None when that does not read. A Max 5x
    window holds a quarter of a 20x one, so the same % leaves a quarter as much (2026-11-30: one
    Fable card with its subagents used a third of a 5x window an hour)."""
    homes = FLEET.get("dispatch", {}).get("homes")
    try:
        with open(os.path.join(homes.replace("<NN>", host), ".claude", ".credentials.json")) as f:
            m = re.search(r"_(\d+)x$", json.load(f)["claudeAiOauth"]["rateLimitTier"])
    except (AttributeError, OSError, KeyError, TypeError, ValueError):
        return None
    return int(m[1]) if m else None



def reset_at(text: str | None, now: float) -> float:
    """A `resets` of /api/usage ("Dec 2, 9pm (America/Los_Angeles)", "6:20pm (…)", either with a
    pace note after it: "… · day 2 of 7") in epoch seconds; inf when it does not read."""
    m = re.fullmatch(r"(?:([A-Z][a-z]{2}) (\d{1,2}), )?(\d{1,2})(?::(\d\d))?([ap]m) \(([^)]+)\)(?: · .*)?",
                     (text or "").strip())
    try:  # Codex's panel names the zone by its abbreviation ("Dec 21, 2:06pm (PST)")
        tz = ZoneInfo({"PST": "America/Los_Angeles", "PDT": "America/Los_Angeles"}.get(m[6], m[6])) if m else None
    except (KeyError, ValueError):
        tz = None
    if not tz:
        return math.inf
    t = datetime.datetime.fromtimestamp(now, tz)
    hour, minute = int(m[3]) % 12 + (12 if m[5] == "pm" else 0), int(m[4] or 0)
    if not m[1]:
        at = t.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return (at + datetime.timedelta(days=1 if at < t else 0)).timestamp()
    month = datetime.datetime.strptime(m[1], "%b").month
    for year in (t.year, t.year + 1):
        try:
            at = datetime.datetime(year, month, int(m[2]), hour, minute, tzinfo=tz)
        except ValueError:
            return math.inf
        if at.timestamp() > now - 86400:
            return at.timestamp()
    return math.inf


def task_cost(text: str, skill: str | None = None) -> tuple[str, float] | None:
    """(skill, p90 input-equivalent tokens of one invocation) of a task: `skill`, else the skill its prompt
    `text` starts with (`/<plugin>:<skill>` or `/<skill>`); None when SKILL_COST has no row for it."""
    m = re.match(r"/(?:[\w-]+:)?([\w-]+)", text)
    skill = (skill or (m and m[1]) or "").split(":")[-1]
    try:
        with open(SKILL_COST, encoding="utf-8") as f:
            rows = csv.DictReader((line for line in f if not line.startswith("#")), delimiter="\t")
            p90 = next((float(r["p90"]) for r in rows if r["skill"] == skill), None)
    except OSError:
        return None
    return None if p90 is None else (skill, p90)


def no_claude_on(host: str) -> str | None:
    """Why the fleet config opens no Claude card on `host` (`dispatch.no_card_hosts`); None when it does."""
    return {str(h): str(why) for h, why in (FLEET.get("dispatch", {}).get("no_card_hosts") or {}).items()}.get(host)


def pick_host(snap: dict, hosts: list[str], cost: tuple[str, float] | None = None,
              clis: tuple[str, ...] = ("claude",), also: tuple[str, ...] = ()) -> tuple[str | None, str | None, dict, list[str]]:
    """The host and CLI `auto` opens a card on, among `hosts` and the accounts of `clis`, with its
    account's usage limits and one line of readings per account (see the module docstring for the
    order); `cost` is the task's task_cost. Given both CLIs, their accounts are ranked together. The
    host must have quota for each CLI of `also` too, whose accounts are read but not ranked."""
    now, lines, read_clis = time.time(), [], (*clis, *also)
    tag = (lambda cli: "Codex " if cli == "codex" else "Claude ") if len(read_clis) > 1 else (lambda cli: "")
    need = cost and 100 * cost[1] / WINDOW_TOKENS  # % of a Max PLAN_REF window
    if cost:
        lines.append(f"{cost[0]} 一次的 p90：{cost[1] / 1e6:.1f}M 等效输入 token，按 {PLAN_REF}x 算占 5 小时窗 {need:.0f}%"
                     f"（窗容量 {WINDOW_TOKENS / 1e6:.0f}M，暂定）" + ("，一整窗装不下，只开在 5 小时窗还空着的账号" if need >= 100 else ""))
    homes = FLEET.get("dispatch", {}).get("homes")
    far = [h for h in hosts if homes and not os.path.isdir(homes.replace("<NN>", h))]
    if far:
        lines.append(f"{'、'.join(far)}：home 不在共享盘上，auto 不挑（要开在那台就写明主机）")
    windows = [w for w in snap["windows"] if not w.get("hidden")]
    shut = {}  # host -> why no Claude card opens there, whatever its account's quota
    for h in hosts if "claude" in read_clis else []:
        said = [w for w in windows if str(w.get("host")) == h and (w.get("platform") or "claude") == "claude"
                and w.get("current_task")]  # the first line of the last thing the card wrote
        newest = min(said, key=lambda w: w.get("idle_seconds") or 0, default={})
        if why := no_claude_on(h):
            shut[h] = f"fleet 配置 no_card_hosts：{one_line(why, 60)}"
        elif why := notice(newest.get("current_task"), SIGNED_OUT) or notice(newest.get("current_task"), ON_HOLD):
            shut[h] = f"最近的卡 {newest.get('name') or newest['key']} 停在「{one_line(why, 60)}」"
    lines += [f"{tag('claude')}{h}：跳过：{why}" for h, why in shut.items()]

    def read(job: tuple[str, str]) -> tuple[tuple[str, str], dict]:
        try:
            return job, usage(job[1], job[0])
        except OSError as e:
            return job, {"error": str(e)}

    with ThreadPoolExecutor(8) as pool:
        reads = dict(pool.map(read, [(c, h) for c in read_clis for h in hosts
                                     if h not in far and not (c == "claude" and h in shut)]))
    accounts: dict[tuple[str, str], dict] = {}
    for (cli, h), r in reads.items():
        if "limits" not in r:
            lines.append(f"{tag(cli)}{h}：用量没读到（{r.get('error') or r}）")
            continue
        odd = next((x.get("label") for x in r["limits"]
                    if not str(x.get("label")).startswith("Current ")), None) if cli == "claude" else None
        if odd is not None:
            lines.append(f"{tag(cli)}{h}：用量没读到（一行的行名读成 {odd!r}，/usage 面板变了样，board 的解析要跟着改）")
            continue
        who = (r.get("account") or {}).get("email") or h
        seat = cli == "claude" and "Enterprise" in str((r.get("account") or {}).get("login"))
        plus = cli == "codex" and str((r.get("account") or {}).get("login")).lower() == "chatgpt plus"
        accounts.setdefault((cli, who), {"cli": cli, "who": who, "seat": seat, "plus": plus, "hosts": [],
                                         "limits": r["limits"]})["hosts"].append(h)
    cards = Counter((w.get("platform") or "claude", str(w.get("host"))) for w in windows)
    fresh = Counter((w.get("platform") or "claude", str(w.get("host"))) for w in windows
                    if (w.get("started_at") or 0) / 1000 > now - RECENT)
    rows = []
    for a in accounts.values():
        cli = a["cli"]
        week, lim = None if a["seat"] else row(a["limits"], WEEK_ROW[cli]), a["limits"]
        scale = (ENTERPRISE_SCALE if a["seat"] else CODEX_PLUS_SCALE if a["plus"]
                 else next(filter(None, map(plan_scale, a["hosts"])), None) if cli == "claude" else None)
        used = (row(lim, SESSION_ROW[cli]) or {}).get("used", 0)
        reset = reset_at(week and week.get("resets"), now)
        caps = FLEET.get("dispatch", {}).get("week_caps") or {}
        cap = caps.get(a["who"], WEEK_FULL)
        r = {"cli": cli, "seat": a["seat"], "hosts": a["hosts"], "limits": lim, "week": week and week.get("used", 0),
             "fable": (row(lim, "Current week (Fable)") or {}).get("used", 0),
             "session": 100 - (100 - used) * (scale or PLAN_REF) / PLAN_REF,
             "reset": reset, "pace": (caps.get(a["who"], 100) - week.get("used", 0)) / max((reset - now) / 3600, 1) if week else 0.0,
             "cards": sum(cards[cli, h] for h in a["hosts"]), "fresh": sum(fresh[cli, h] for h in a["hosts"])}
        plan = ("Enterprise，约 1/6 个 Max 20x" if a["seat"] else
                f"ChatGPT Plus，约 1/{PLAN_REF / CODEX_PLUS_SCALE:.0f} 个 Max 20x" if a["plus"] else f"Max {scale}x")
        r["window"] = (f"5 小时窗 {used}%" + (f"（{plan}，按 {PLAN_REF}x 算 {r['session']:.0f}%）"
                                             if scale and scale != PLAN_REF else ""))
        barred = (FLEET.get("dispatch", {}).get("no_codex_accounts") or {}) if cli == "codex" else {}
        r["skip"] = ("fleet 配置 no_codex_accounts 不用这个账号" if a["who"] in barred
                     else f"周额度到 {cap}%" if (r["week"] or 0) >= cap
                     else r["window"] if (used if a["seat"] else r["session"]) >= SESSION_FULL
                     else f"{r['window']}，剩 {100 - r['session']:.0f}% 装不下 {cost[0]} 一次的 p90（{need:.0f}%）"
                     if cost and r["session"] + min(need, 100) > 100 else None)
        rows.append(r)
    for other in also:
        there = {h for r in rows if r["cli"] == other and not r["skip"] for h in r["hosts"]}
        for r in rows:
            if r["cli"] in clis and not r["skip"]:
                r["open"] = [h for h in r.get("open", r["hosts"]) if h in there]
                r["skip"] = None if r["open"] else f"它的主机上 {tag(other).strip()} 用不了"
    ok = [r for r in rows if r["cli"] in clis and not r["skip"]]
    best = None
    if ok:
        def tier(r: dict) -> tuple:
            return not r["seat"], r["session"] >= SESSION_BUSY, r["fresh"], r["week"] is None
        first = min(map(tier, ok))
        pool = [r for r in ok if tier(r) == first]
        best = min(pool, key=lambda r: (-r["pace"], r["session"], r["cards"]))
    for r in sorted(rows, key=lambda r: (r["cli"], r["hosts"])):
        when = (datetime.datetime.fromtimestamp(r["reset"], datetime.timezone.utc).strftime("%m-%d %H:%M UTC 重置")
                if r["reset"] != math.inf else "重置时刻没读出")
        week = "无周上限" + ("（Enterprise 席位，周那行不计）" if r["seat"] else "") if r["week"] is None else f"周 {r['week']}%（{when}，每小时可用 {r['pace']:.2f}%）"
        lines.append(f"{tag(r['cli'])}账号 {'+'.join(r['hosts'])}：{week}、"
                     + (f"Fable {r['fable']}%、" if r["cli"] == "claude" else "") + f"{r['window']}；"
                     f"卡 {r['cards']} 张，{RECENT // 60} 分钟内新开 {r['fresh']} 张"
                     + (f"；跳过：{r['skip']}" if r["skip"] else "；选中" if r is best else ""))
    if not best:
        return None, None, {}, lines
    return min(best.get("open", best["hosts"]), key=lambda h: cards[best["cli"], h]), best["cli"], best["limits"], lines


def clis_of(args: list[str]) -> tuple[str, ...]:
    """The CLIs whose accounts a card may open on: Claude, Codex with --codex, either with --claude-or-codex."""
    return ("claude", "codex") if "--claude-or-codex" in args else ("codex",) if "--codex" in args else ("claude",)


def hmz_setup(host: str, cwd: str, flow: str, said: list[str]) -> str | None:
    """Writes how `flow` runs in `cwd` into the host's hmz settings; returns why it could not.

    hmz asks, in a menu on the card, about a flow it has not been set up for in a directory. `said`
    answers it beforehand: `<role>=<cli>/<model>:<effort>` per agent role and `budget.<what>=<value>`
    (`budget.duration=PT12H`, `budget.cost=40`), which replace whatever was kept for this flow there.
    """
    homes = FLEET.get("dispatch", {}).get("homes")
    home = homes.replace("<NN>", host) if homes else os.path.expanduser("~")
    if not os.path.isdir(home):
        return f"the home of {host!r} is not reachable at {home}"
    agents, budget = {}, {}
    for one in said:
        key, _, value = one.partition("=")
        if key.startswith("budget."):
            budget[key[7:]] = value if key == "budget.duration" else float(value)
        else:
            agents[key] = value
    path = os.path.join(home, ".hmz", "settings.yaml")
    try:
        with open(path, encoding="utf-8") as f:
            held = yaml.safe_load(f) or {}
    except FileNotFoundError:
        held = {}
    held.setdefault("workspaces", {}).setdefault(cwd, {}).setdefault("flows", {})[flow] = {
        "agents": agents, **({"budget": budget} if budget else {})}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w", encoding="utf-8") as f:
        yaml.safe_dump(held, f, sort_keys=False, allow_unicode=True)
    os.replace(path + ".new", path)
    return None


def person_typed(e: dict) -> bool:
    """A timeline line a person typed (from the board page or at the terminal), not one a
    script, the overseer or a slash command put there."""
    by = (e.get("extra") or {}).get("by")
    text = (e.get("text") or "").strip()
    if e.get("kind") != "user_text" or (e.get("extra") or {}).get("meta") or not text:
        return False
    if by is not None:
        return by == "web"
    return not (text.startswith(("旁观", "[Request interrupted", "Stop hook", "<")) or re.fullmatch(r"[a-z-]+", text))


def find_card(said: str) -> dict:
    """The card a key, a session name or a session id (8 characters of it do) names; exits when none
    or several do."""
    ws, sid = cards().values(), said.removeprefix("codex:")
    hit = [w for w in ws if w["key"] == said] or [w for w in ws if w.get("name") == said] or [
        w for w in ws if len(sid) >= 8 and (w.get("session_id") or "").startswith(sid)]
    if len(hit) != 1:
        sys.exit(f"{len(hit) or 'no'} card(s) with key, name or session id {said!r} on the board")
    return hit[0]


def timeline(key: str) -> list[dict]:
    r = call("GET", f"/api/windows/{key}/timeline")
    if "events" not in r:  # the card left the board, e.g. its session exited during `close --wait`
        sys.exit(f"card {key} has no timeline on the board (gone?): {one_line(json.dumps(r, ensure_ascii=False), 200)}")
    return sorted(r["events"], key=lambda e: e.get("ts") or "")


def one_line(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1] + "…"


def list_cards(said: list[str]) -> int:
    for w in sorted(cards().values(), key=lambda w: (str(w.get("host")), w.get("name") or "")):
        line = "\t".join(str(x or "-") for x in (w["key"], w.get("name"), w.get("host"), w.get("triage") or w.get("status"),
                                                   w.get("model_label") or w.get("model"), w.get("cwd")))
        if not w.get("hidden") and (not said or said[0] in line):
            print(line)
    return 0


def show_timeline(said: list[str]) -> int:
    n, width = int(said[1]) if said[1:] else 20, int(said[2]) if said[2:] else 300
    for e in timeline(find_card(said[0])["key"])[-n:]:
        extra = e.get("extra") or {}
        text = e.get("text") or (json.dumps(extra, ensure_ascii=False) if e.get("kind") == "tool_use" else "")
        by = f" [{extra['by']}]" if extra.get("by") else ""
        print(f"{(e.get('ts') or '')[5:19]} {e.get('kind')}{' ' + e['tool'] if e.get('tool') else ''}{by}: "
              f"{one_line(text, width)}")
    return 0


def show_last(said: list[str]) -> int:
    n, width = int(said[1]) if said[1:] else 3, int(said[2]) if said[2:] else 2000
    wrote = [e for e in timeline(find_card(said[0])["key"]) if e.get("kind") == "assistant_text" and e.get("text")]
    for e in wrote[-n:]:
        text = e["text"].strip()
        print(f"--- {(e.get('ts') or '')[5:19]}\n{text if len(text) <= width else text[:width - 1] + '…'}")
    return 0


def set_model(said: list[str]) -> int:
    w = find_card(said[0])
    r = call("POST", f"/api/windows/{w['key']}/model", {"model": said[1]})
    if r.get("ok"):
        print(f"{w['key']} ({w.get('name')}) → {said[1]}")
        return 0
    on = f"; the card sits on a dialog ({w.get('waiting_for') or '?'}): answer that first" if w.get("status") == "waiting" else ""
    print(f"NOT switched {w['key']} ({w.get('name')}): {r.get('error') or r}{on}")
    return 3


def rename(said: list[str]) -> int:
    w, want = find_card(said[0]), said[1]
    if held := next((x for x in cards().values() if x.get("name") == want and x["key"] != w["key"]), None):
        print(f"{want!r} is the name of card {held['key']} on {held.get('host')}; {w['key']} ({w.get('name')}) not renamed")
        return 1
    if w.get("status") == "waiting":
        print(f"NOT renamed {w['key']} ({w.get('name')}): the card sits on a dialog ({w.get('waiting_for') or '?'})")
        return 3
    warning = claim_unique_name(w["key"], w["cwd"], want)[1]
    print(f"NOT renamed {w['key']}: {warning}" if warning else f"{w['key']} ({w.get('name')}) → {want}")
    return 3 if warning else 0


def show_usage(said: list[str]) -> int:
    snap = call("GET", "/api/windows")
    hosts = {snap["host"]} | {p["host"] for p in snap.get("peers", []) if p["online"]}
    allowed = FLEET.get("dispatch", {}).get("card_hosts")
    skill = option(said, "--skill")
    cost = task_cost("", skill) if skill else None
    print("\n".join(pick_host(snap, [h for h in map(str, allowed or sorted(hosts)) if h in hosts], cost,
                              clis_of(said))[3]))
    return 0


def goal_too_long(text: str) -> bool:
    """Whether `text` is a `/goal` prompt that would land as a paste. Says how long one is, so nobody counts it first."""
    if not text.startswith("/goal "):
        return False
    over = len(text) >= GOAL_MAX_CHARS
    print(f"/goal prompt is {len(text)} chars; keep it under {GOAL_MAX_CHARS} or it lands as a paste" if over
          else f"/goal {len(text)} 字，限 {GOAL_MAX_CHARS}", file=sys.stderr)
    return over


def say(said: list[str]) -> int:
    text = " ".join(said[1:])
    if os.path.isfile(text):  # its content: the card may run on a host that cannot read the path
        text = open(text, encoding="utf-8").read().strip()
    if goal_too_long(text):
        return 4
    w = find_card(said[0])
    if w.get("status") == "waiting":
        print(f"NOT sent to {w['key']} ({w.get('name')}): the card sits on a dialog ({w.get('waiting_for') or '?'}); "
              "text typed now answers or dismisses it, so the person answers it first")
        return 3
    r = type_in(w["key"], text)
    print(f"{'sent to' if r.get('ok') else 'NOT sent to'} {w['key']} ({w.get('name')})"
          + ("" if r.get("ok") else f": {r.get('error')}"))
    return 0 if r.get("ok") else 3


def asked_by(e: dict, mine: str) -> bool:
    """A line this script typed from card `mine` (say): asking a card for something after its
    handover makes that handover stale until it writes a newer one."""
    return bool(mine) and e.get("kind") == "user_text" and (e.get("extra") or {}).get("by") == mine


def open_claims(w: dict) -> list[str]:
    """Open items of the ledger above the card's cwd still claimed under the card's name; a Codex card, whose
    name on the board is a title, claims as `codex:<session id>`, and an hmz card as `hmz@<host>`, since its
    sessions change within the run. A goal claimed as `#N` is not seen: its issue says whose it is."""
    name, d = re.escape(w.get("name") or ""), os.path.realpath(w.get("cwd") or "/")
    if w.get("platform") == "hmz":
        name = r"hmz@\S*" + re.escape(str(w.get("host")))
    elif w.get("platform") == "codex" and w.get("session_id"):
        name = "(?:" + "|".join(filter(None, [name, re.escape(f"codex:{w['session_id']}")])) + ")"
    while not os.path.isfile(os.path.join(d, LEDGER)) and d != "/":
        d = os.path.dirname(d)
    if not name or not os.path.isfile(os.path.join(d, LEDGER)):
        return []
    mark = re.compile(r"\s*- \[ \] \[认领 " + name + r"[@\] ]")
    return [one_line(line, 80) for line in open(os.path.join(d, LEDGER), encoding="utf-8") if mark.match(line)]


def settled(events: list[dict], mine: str) -> tuple[dict | None, list[str], list[str]]:
    """The newest line in which the card handed over (HANDOFF) or stopped (notice), None without one, and what
    came after it: the lines a person typed, or `say` from card `mine`, and the tools the card called.
    With a line and nothing after it the card can be closed."""
    at = max((i for i, e in enumerate(events) if e.get("kind") == "assistant_text"
              and (HANDOFF in (e.get("text") or "") or notice(e.get("text")))), default=None)
    if at is None:
        return None, [], []
    return (events[at], [one_line(e["text"], 80) for e in events[at + 1:] if person_typed(e) or asked_by(e, mine)],
            [e.get("tool") or "?" for e in events[at + 1:] if e.get("kind") == "tool_use"])


def close_card(said: list[str]) -> int:
    wait, force, how = option(said, "--wait"), option(said, "--force"), option(said, "--how")
    if how not in (None, "failed", "stopped", "done") or (how and force is None):
        sys.exit("--how is failed, stopped or done, and goes with --force")
    w, mine = find_card(said[0]), me()
    if force is not None:
        return force_close(w, force, how or "failed")
    # a Codex card stopped on its limit writes nothing to its timeline: the notice sits in last_error while it is idle
    stuck = w.get("status") == "idle" and notice(w.get("last_error"))
    over = w.get("platform") == "hmz" and w.get("status") == "idle" and w.get("transcript_path")
    deadline = time.time() + float(wait or 0)
    while True:  # until it can be closed: a card back at work after a limit may still write its HANDOFF
        at, typed, acted = ({"ts": "last_error", "text": stuck}, [], []) if stuck else \
            ({"ts": "run ended"}, [], []) if over else settled(timeline(w["key"]), mine)
        if (at and not typed and not acted) or time.time() >= deadline:
            break
        time.sleep(20)
    out = {"key": w["key"], "name": w.get("name"), "closed": False}
    if not at:
        print(json.dumps({**out, "why": f"no 「{HANDOFF}」 and no notice of a usage limit, a lost login or an account on hold in its timeline"},
                         ensure_ascii=False))
        return 5
    claims = open_claims(w)
    if claims:
        print(json.dumps({**out, "handoff": at.get("ts"), "why": "it still claims open ledger items",
                          "claims": claims}, ensure_ascii=False))
        return 5
    if typed or acted:
        why = "after its handover it " + " and ".join(filter(None, [typed and "took input a person typed",
                                                                   acted and "made tool calls"]))
        print(json.dumps({**out, "handoff": at.get("ts"), "why": why, "typed": typed, "acted": acted},
                         ensure_ascii=False))
        return 5
    r = call("POST", f"/api/windows/{w['key']}/close", {})
    print(json.dumps({**out, "closed": bool(r.get("ok")), "handoff": at.get("ts"), "board": r},
                     ensure_ascii=False))
    return 0 if r.get("ok") else 3


def force_close(w: dict, why: str, how: str) -> int:
    """Close a card without waiting for a handover, and end its run record (the newest of its name; a Codex card has
    none) as `how` with `why`. The ledger items it still claims are printed for whoever takes them over."""
    if not why.strip():
        print("--force needs the reason: it goes into the card's run record", file=sys.stderr)
        return 1
    claims = open_claims(w)
    root = runs.runs_dir(w.get("cwd") or ".")
    held = sorted(d for d in os.listdir(root) if d.split("-", 1)[-1] == w.get("name")) if os.path.isdir(root) else []
    run = os.path.join(root, held[-1]) if held else None
    if run:  # ended before the close: the session's end hook then finds it ended and adds no "closed" after it
        runs.end(run, how, note=why)
    r = call("POST", f"/api/windows/{w['key']}/close", {})
    out = {"key": w["key"], "name": w.get("name"), "closed": bool(r.get("ok")), "forced": why, "how": how, "board": r,
           **({"run": run} if run else {}), **({"claims": claims} if claims else {})}
    print(json.dumps(out, ensure_ascii=False))
    return 0 if r.get("ok") else 3


def usage_lines(verb: str | None = None) -> str:
    """The usage lines of the docstring, one per form; those of subcommand `verb` when given."""
    lines = [line.strip() for line in __doc__.splitlines() if line.strip().startswith("python3 dispatch.py")]
    return "\n".join(line for line in lines if not verb or line.split()[2] == verb)


def option(args: list[str], flag: str) -> str | None:
    """Takes `flag <value>` out of `args` and returns the value; None when the flag is not there."""
    if flag not in args:
        return None
    at = args.index(flag)
    if at + 1 == len(args):
        sys.exit(f"{flag} needs a value")
    value = args[at + 1]
    del args[at:at + 2]
    return value


def open_idea2todo(said: list[str]) -> int:
    note = option(said, "--note")
    cwd = os.path.realpath(os.path.expanduser(said[0]))
    base = os.path.basename(cwd)
    text = IDEA2TODO_PROMPT.format(me=me() or f"{base}-dispatcher", host=socket.gethostname(),
                                   note=note.strip().rstrip("。") + "。" if note else "")
    return open_card("auto", cwd, " ".join(text.split()), ("claude", "codex"), f"{base}-idea2todo-{time.strftime('%m%d-%H%M')}")


def main() -> int:
    verbs = {"cards": (list_cards, 0), "tl": (show_timeline, 1), "last": (show_last, 1), "close": (close_card, 1),
             "say": (say, 2), "model": (set_model, 2), "rename": (rename, 2),
             "usage": (show_usage, 0), "idea2todo": (open_idea2todo, 1)}
    args = sys.argv[1:]
    verb = args[0] if args and args[0] in verbs else None
    helped = bool({"-h", "--help"} & set(args[:3] if verb == "say" else args))  # further on, it is what `say` says
    if helped or len(args) < (verbs[verb][1] + 1 if verb else 3):
        print(usage_lines(verb))
        return 0 if helped else 1
    if verb:
        return verbs[verb][0](args[1:])
    skill, want, autocompact = (option(args, flag) for flag in ("--skill", "--name", "--autocompact"))
    clis = clis_of(args)
    host, cwd, prompt_file, *more = [a for a in args if a not in ("--codex", "--claude-or-codex")]
    with open(prompt_file, encoding="utf-8") as f:
        text = " ".join(f.read().split())  # one paragraph: a line break would send what is above it
    return open_card(host, cwd, text, clis, want, skill, ("--autocompact", autocompact) if autocompact else (),
                     tuple(more[1:]) if more[:1] == ["--hmz"] else ())


def open_card(host: str, cwd: str, text: str, clis: tuple[str, ...], want: str | None = None, skill: str | None = None,
              claude_args: tuple[str, ...] = (), hmz: tuple[str, ...] = ()) -> int:
    """Opens the card and types `text` into it, as the module docstring says; `hmz` is the flow and what sets
    it up. Prints the JSON and returns the exit code."""
    cli, flow = clis[0], hmz[0] if hmz else None
    if goal_too_long(text):
        return 4
    held = lock_name(want) if want else None  # noqa: F841  (the lock goes with the file: kept to the end)
    snap = call("GET", "/api/windows")
    hosts = {snap["host"]} | {p["host"] for p in snap.get("peers", []) if p["online"]}
    allowed = FLEET.get("dispatch", {}).get("card_hosts")
    host, cwd = board_label(host, hosts), os.path.realpath(os.path.expanduser(cwd))
    running = {str(w.get("host")) for w in snap["windows"] if flow and w.get("platform") == "hmz"
               and w.get("status") == "busy" and os.path.realpath(w["cwd"]) == cwd}
    if host in running or (host == "auto" and running >= {str(h) for h in allowed or hosts} & hosts):
        print(f"an hmz run is going in {cwd} on {', '.join(sorted(running))}, and hmz holds one per directory", file=sys.stderr)
        return 1
    if host == "auto":
        also: tuple[str, ...] = ()
        if flow:
            roles = [value.split("/")[0] for key, _, value in (one.partition("=") for one in hmz[1:]) if not key.startswith("budget.")]
            if not roles:
                print("auto: name the flow's roles (<role>=<cli>/<model>:<effort>), they decide the host", file=sys.stderr)
                return 1
            clis, also = (roles[0],), tuple(dict.fromkeys(r for r in roles if r != roles[0]))
        host, cli, _, lines = pick_host(snap, [h for h in map(str, allowed or sorted(hosts)) if h in hosts - running],
                                        task_cost(text, skill), clis, also)
        print("\n".join(f"auto: {x}" for x in lines), file=sys.stderr)
        if not host:
            print("auto: no account to open a card on", file=sys.stderr)
            return 1
    elif len(clis) > 1:
        print("--claude-or-codex picks the account, and with it the host: give `auto`", file=sys.stderr)
        return 1
    if host not in hosts:
        print(f"no host {host!r} on the board at {URL} (online: {sorted(hosts)})", file=sys.stderr)
        return 1
    if allowed is not None and host not in map(str, allowed):
        print(f"host {host!r} is not in dispatch.card_hosts {allowed} of the fleet config", file=sys.stderr)
        return 1
    if cli == "claude" and not flow and (why := no_claude_on(host)):
        print(f"no Claude card on host {host!r} (dispatch.no_card_hosts of the fleet config): {why}", file=sys.stderr)
        return 1
    if flow and hmz[1:] and (why := hmz_setup(host, cwd, flow, hmz[1:])):
        print(f"hmz not set up: {why}", file=sys.stderr)
        return 1
    if want and (why := free_name(want)):
        print(why, file=sys.stderr)
        return 1
    # hmz renames a project's .humanize/ (its own folder's old name) to .hmz/ when it finds no .hmz/, and
    # our scan state, wake pid and run records go with it.
    if flow and os.path.isdir(os.path.join(cwd, ".humanize")):
        os.makedirs(os.path.join(cwd, ".hmz"), exist_ok=True)
    # Two openings at once in one place see each other's card as new, and neither can tell its own.
    held_place = lock_name(f"{host}:{cwd}")  # noqa: F841
    before = set(cards())
    since = time.time() * 1000 - 5000
    body = {"cwd": cwd, "platform": "hmz" if flow else cli, "host": host}
    if claude_args and cli == "claude":
        body["args"] = claude_args
    r = call("POST", "/api/windows/create", body)
    if not r.get("ok"):
        print(f"create failed: {r}", file=sys.stderr)
        return 1
    for _ in range(30):
        time.sleep(2)
        now = cards()
        new = [k for k, w in now.items() if k not in before and w["host"] == host
               and os.path.realpath(w["cwd"]) == cwd and w["started_at"] >= since]
        if flow:
            # A board older than claude-board 93c1e2d also shows the helpers hmz starts as cards.
            new = sorted(new, key=lambda k: now[k]["started_at"])[:1]
        if new:
            break
    else:
        print(f"no new card on {host} in {cwd} after 60 s (pane {r.get('pane_id')})", file=sys.stderr)
        return 2
    if len(new) > 1:
        print(f"{len(new)} new cards on {host} in {cwd} ({', '.join(new)}): can't tell which is ours, prompt not sent",
              file=sys.stderr)
        return 2
    key = new[0]
    time.sleep(8)
    if flow:
        # hmz names its own sessions, takes its agents' models from its settings and keeps the run's
        # record itself (an epic), which the board reports as the card's transcript once the flow starts.
        r = type_in(key, f"${flow} {' '.join(text.split())}")
        card: dict = {}
        # Polled even when the board says the line did not land: its second paste of a line hmz was
        # slow to start on is refused ("cannot choose a flow while one is running") by the run the
        # first one started. The epic is what says a run began.
        for _ in range(15):
            time.sleep(2)
            card = cards().get(key, {})
            if card.get("transcript_path"):
                break
        epic = card.get("transcript_path")
        homes = FLEET.get("dispatch", {}).get("homes")
        if epic and homes and "/.hmz/" in epic:  # the card host's path, as this machine reaches it
            epic = homes.replace("<NN>", host) + "/.hmz/" + epic.split("/.hmz/", 1)[1]
        out = {"key": key, "name": card.get("name"), "host": host, "flow": flow, "prompt": r,
               "run": os.path.dirname(epic) if epic else None}
        if epic and not r.get("ok"):
            out["warning"] = "the board reported the prompt as not sent, but hmz started the run"
        print(json.dumps(out, ensure_ascii=False))
        return 0 if r.get("ok") or epic else 3
    if cli == "codex":
        warning = None
        if want:
            try:
                warning = claim_unique_name(key, cwd, want)[1]
            except OSError as e:
                warning = f"session name not checked ({e}): messages by name can reach the wrong card"
        r = type_in(key, text)
        card: dict = {}
        for _ in range(15):  # the thread id (the card's name for claims) comes once the prompt is taken
            time.sleep(2)
            now = cards()
            card = now.get(key, {})
            if card.get("transcript_path"):
                break
        sid = card.get("session_id") or ""
        out = {"key": key, "name": f"codex:{sid}" if card.get("transcript_path") else None, "host": host,
               "model": card.get("model") or None, "prompt": r}
        if not out["name"]:
            warning = "; ".join(filter(None, [warning, "no thread id on the board within 30 s: read the card's "
                                                       "name off `cards` later"]))
        if warning:
            out["warning"] = warning
        print(json.dumps(out, ensure_ascii=False))
        return 0 if r.get("ok") else 3
    try:
        name, warning = claim_unique_name(key, cwd, want)
    except OSError as e:
        name, warning = None, f"session name not checked ({e}): claims and messages by name can reach the wrong card"
    try:
        model = "opus"
        m = call("POST", f"/api/windows/{key}/model", {"model": model})
    except OSError as e:
        model, m = None, {"ok": False, "error": str(e)}
    if model and not m.get("ok"):
        # A failed switch can leave the /model menu open, and then nothing typed reaches the
        # composer: close the menu.
        call("POST", f"/api/windows/{key}/keys", {"keys": ["Escape"]})
        time.sleep(1)
    if not m.get("ok"):
        why = f"switch to {model} failed" if model else "model not switched"
        warning = "; ".join(filter(None, [warning, f"{why} ({m.get('error')}): the card runs its default model"]))
    r = type_in(key, text)
    try:
        name = cards().get(key, {}).get("name", name)
    except OSError:
        pass
    out = {"key": key, "name": name, "host": host, "model": model if m.get("ok") else None, "prompt": r}
    try:
        # The transcript, and with it the session id, exists once the first prompt is taken.
        card = {"key": key, "name": name}
        for _ in range(10):
            card = {**card, **cards().get(key, {})}
            if card.get("session_id") and card.get("transcript_path"):
                break
            time.sleep(2)
        out["run"] = runs.open_run(text, cwd, host, card, out["model"], FLEET.get("dispatch", {}).get("homes"))
    except OSError as e:
        warning = "; ".join(filter(None, [warning, f"run record not written ({e})"]))
    if warning:
        out["warning"] = warning
    print(json.dumps(out, ensure_ascii=False))
    return 0 if r.get("ok") else 3


if __name__ == "__main__":
    sys.exit(main())
