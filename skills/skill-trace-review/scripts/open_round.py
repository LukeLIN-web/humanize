"""Open a skill-trace-review card when a round is due. Run by cron once a day.

    python3 open_round.py <cwd> [--dry-run]

<cwd> is the checkout the card opens in. The fleet config (~/.humanize/fleet.yaml, or
$HUMANIZE_FLEET_CONFIG) wires the board, as for todo-dispatch.

A round is its run directory, <repo>/.humanize/skill-trace/<date>/, and is finished once report.md is
in it. A round later than the last finished one was cut off, and a new card goes on with it; with none,
a new round starts when the last finished one is EVERY days old (user 2026-12-25, down from 7; the daily look
and going on with a cut-off round the next day: user 2026-12-21). The card carries its round's name, so `dispatch.py auto --name`
opens nothing while that card is at work, and closes one that stopped on a usage limit first. A round
started by hand has no card.json: it counts as at work for a day after the last file was added to it.

A new round first rewrites the per-skill cost table (`extract.py --cost`, last 30 days) at todo-dispatch's
SKILL_COST; with it `dispatch.py auto` also skips an account whose 5-hour window cannot hold this skill's
p90. auto never picks a host whose home is off the shared disk, which this run needs: the review reads every
host's transcripts from there. When no card was opened (exit 1), the directory of a new round is removed,
so the next day tries again. --dry-run prints the round it would open and `dispatch.py usage --skill
skill-trace-review`, and opens nothing.
"""
import datetime
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DISPATCH = os.path.join(HERE, "..", "..", "todo-dispatch", "scripts")
STATE = os.path.realpath(os.path.join(HERE, "..", "..", "..", ".humanize", "skill-trace"))
SKILL = "skill-trace-review"
EVERY = 4


def due_round(state: str, today: datetime.date) -> tuple[str | None, str]:
    """The round to open a card for, as its directory's name (None when there is none), and why."""
    rounds = sorted(d for d in os.listdir(state) if re.fullmatch(r"\d{4}-\d\d-\d\d", d))
    last = max((d for d in rounds if os.path.exists(os.path.join(state, d, "report.md"))), default=None)
    if rounds and rounds[-1] != last:
        cut = os.path.join(state, rounds[-1])
        if not os.path.exists(os.path.join(cut, "card.json")) and time.time() - os.path.getmtime(cut) < 86400:
            return None, f"{rounds[-1]} was started by hand and got a file within the last day"
        return rounds[-1], "it has no report.md"
    if last and (today - datetime.date.fromisoformat(last)).days < EVERY:
        return None, f"the last finished round, {last}, is under {EVERY} days old"
    return today.isoformat(), f"the last finished round is {last}"


def main() -> int:
    cwd, dry = os.path.realpath(sys.argv[1]), "--dry-run" in sys.argv
    os.chdir(cwd)
    today = datetime.date.today()
    day, why = due_round(STATE, today)
    print(f"{today}: {f'round {day}' if day else 'no card'} ({why})", flush=True)
    dispatch = os.path.join(DISPATCH, "dispatch.py")
    if dry:
        return subprocess.run([sys.executable, dispatch, "usage", "--skill", SKILL]).returncode
    if not day:
        return 0
    run = os.path.join(STATE, day)
    new = not os.path.isdir(run)
    prompt = os.path.join(run, "prompt.txt")
    if new:
        os.makedirs(run)
        with open(prompt, "w") as f:
            f.write(f"/humanize:{SKILL} {run}\n")
        sys.path.insert(0, DISPATCH)
        from dispatch import SKILL_COST
        with open(os.path.join(run, "cost.out"), "w") as out:
            if subprocess.run([sys.executable, os.path.join(HERE, "extract.py"), "--cost", SKILL_COST, "--days", "30"],
                              stdout=out, stderr=subprocess.STDOUT).returncode:
                print(f"the cost table was not rewritten (see {out.name}); auto reads the one it has")
    r = subprocess.run([sys.executable, dispatch, "auto", cwd, prompt, "--name", f"{SKILL}-{day}"],
                       capture_output=True, text=True)
    print(r.stdout + r.stderr, end="")
    if r.returncode != 1:
        with open(os.path.join(run, "card.json"), "w") as f:
            f.write(r.stdout + r.stderr)
    elif new:
        shutil.rmtree(run)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
