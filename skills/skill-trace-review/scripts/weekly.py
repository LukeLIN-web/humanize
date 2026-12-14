"""Open this week's skill-trace-review card on the board. Run by cron once a week.

    python3 weekly.py <cwd> [--dry-run]

<cwd> is the checkout the card opens in. The fleet config (~/.humanize/fleet.yaml, or
$HUMANIZE_FLEET_CONFIG) wires the board, as for todo-dispatch.

First it rewrites the per-skill cost table (`extract.py --cost`, last 30 days) at todo-dispatch's
SKILL_COST. Then it opens the card with `dispatch.py auto`, the rule that picks the host of every
card; with the table it also skips an account whose 5-hour window cannot hold this skill's p90. auto
never picks a host whose home is off the shared disk, which this run needs: the review reads every
host's transcripts from there.

The card's prompt is `/humanize:skill-trace-review`. Today's run directory
(<repo>/.humanize/skill-trace/<date>/) is created first, so a second call on the same day opens
nothing; when auto opened no card (exit 1) it is removed, so a later call tries again. --dry-run
prints `dispatch.py usage --skill skill-trace-review` with the table as it is, and opens nothing.
"""
import datetime
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DISPATCH = os.path.join(HERE, "..", "..", "todo-dispatch", "scripts")
STATE = os.path.realpath(os.path.join(HERE, "..", "..", "..", ".humanize", "skill-trace"))
SKILL = "skill-trace-review"


def main() -> int:
    cwd, dry = os.path.realpath(sys.argv[1]), "--dry-run" in sys.argv
    os.chdir(cwd)
    dispatch = os.path.join(DISPATCH, "dispatch.py")
    if dry:
        return subprocess.run([sys.executable, dispatch, "usage", "--skill", SKILL]).returncode
    run = os.path.join(STATE, datetime.date.today().isoformat())
    try:
        os.makedirs(run)
    except FileExistsError:
        print(f"{run} exists: this week's card was already opened")
        return 0
    sys.path.insert(0, DISPATCH)
    from dispatch import SKILL_COST
    with open(os.path.join(run, "cost.out"), "w") as out:
        if subprocess.run([sys.executable, os.path.join(HERE, "extract.py"), "--cost", SKILL_COST, "--days", "30"],
                          stdout=out, stderr=subprocess.STDOUT).returncode:
            print(f"the cost table was not rewritten (see {out.name}); auto reads the one it has")
    prompt = os.path.join(run, "prompt.txt")
    with open(prompt, "w") as f:
        f.write(f"/humanize:{SKILL}\n")
    r = subprocess.run([sys.executable, dispatch, "auto", cwd, prompt], capture_output=True, text=True)
    with open(os.path.join(run, "card.json"), "w") as f:
        f.write(r.stdout + r.stderr)
    print(r.stdout + r.stderr, end="")
    if r.returncode == 1:
        shutil.rmtree(run)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
