#!/usr/bin/env python3
"""private-names.py -- stop a commit whose added lines, new file names or message carry a private name.

This repo is public. The names (private projects, hosts, card types, accounts, papers) are themselves private, so
they live outside it, in every file `.git/info/private-patterns*` of the clone; a clone without one checks nothing.
One name per line, `#` comments: a plain line matches as a whole word in any case, `re:` starts a regular expression.
Word ends are ASCII, so a name written right against Chinese text is found too.

  private-names.py --staged          the pre-commit hook
  private-names.py --message FILE    the commit-msg hook
"""
import re
import subprocess
import sys
from pathlib import Path


def git(*args):
    return subprocess.run(["git", "-c", "core.quotepath=false", *args], check=True, capture_output=True).stdout.decode(
        "utf-8", "replace")


def rules():
    here = Path(git("rev-parse", "--git-path", "info").strip())
    for path in sorted(here.glob("private-patterns*")):
        for line in path.read_text(encoding="utf-8").splitlines():   # a dead link stops the commit
            line = line.strip()
            if line and not line.startswith("#"):
                rx = line[3:] if line.startswith("re:") else rf"(?<!\w){re.escape(line)}(?!\w)"
                yield re.compile(rx, re.I | re.A)


def staged():
    """(where, text) of every added line and of every path that is new."""
    for path in git("diff", "--cached", "--name-only", "--diff-filter=ACR").splitlines():
        yield f"file name {path}", path
    path, n = None, 0
    for line in git("diff", "--cached", "-U0", "--no-color", "--no-ext-diff").splitlines():
        if line.startswith("+++ "):
            path = line[6:]
        elif line.startswith("@@"):
            n = int(re.search(r"\+(\d+)", line).group(1))
        elif line.startswith("+"):
            yield f"{path}:{n}", line[1:]
            n += 1


def message(file):
    text = Path(file).read_text(encoding="utf-8", errors="replace")
    for n, line in enumerate(text.split("\n# ------------------------ >8 ---")[0].splitlines(), 1):
        yield f"commit message line {n}", line


patterns = list(rules())
items = staged() if sys.argv[1] == "--staged" else message(sys.argv[2])
hits = [f"  {where}: {', '.join(found)}" for where, text in items
        if (found := dict.fromkeys(m.group() for rx in patterns for m in rx.finditer(text)))]
if hits:
    print("private names, and this repo is public:", *hits,
          "Write a placeholder instead (<project>, <host>, <card>, <account>), then commit again.", sep="\n", file=sys.stderr)
    sys.exit(1)
