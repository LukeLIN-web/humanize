#!/usr/bin/env python3
"""Whether a Claude Code session has stopped on its own usage limit, and when that resets.

usage: claude_limit.py <pid>

<pid> is the session's process group: what its tmux pane has in the foreground. When the last turn
in its transcript is the CLI's usage-limit error, prints the reset in epoch seconds (0 when the
error names no time this can read) and exits 0. Otherwise exits 1: also when the session is not found.
The transcript, not the screen: a session's screen can quote the limit another session hit.
"""
import datetime
import glob
import json
import os
import re
import sys
import zoneinfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import codex_thread  # noqa: E402
import pane  # noqa: E402

# "9pm (America/Los_Angeles)", "2:20pm (UTC)", "Dec 23, 9pm (America/Los_Angeles)", "Dec 23"
RESET = re.compile(r"(?:(?P<month>[A-Z][a-z]{2})[a-z]* (?P<day>\d{1,2})(?:,| at)?\s*)?"
                   r"(?:(?P<hour>\d{1,2})(?::(?P<minute>\d\d))?\s*(?P<half>[ap]m))?\s*(?:\((?P<zone>[^)]+)\))?$", re.I)


def transcript(group):
    """The transcript of the session running in this process group."""
    for path in glob.glob("/proc/[0-9]*"):
        pid = int(os.path.basename(path))
        try:
            if os.getpgid(pid) != group:
                continue
            env = codex_thread.environ(pid)
        except OSError:
            continue
        home = env.get("CLAUDE_CONFIG_DIR") or os.path.join(env.get("HOME") or os.path.expanduser("~"), ".claude")
        try:
            sid = json.load(open(os.path.join(home, "sessions", f"{pid}.json")))["sessionId"]
        except (OSError, ValueError, KeyError):
            continue
        return next(iter(glob.glob(os.path.join(home, "projects", "*", f"{sid}.jsonl"))), None)


def last_turn(path):
    for line in reversed(open(path, "rb").read().splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue  # still being written
        if d.get("type") in ("user", "assistant") and not d.get("isSidechain") and not d.get("isMeta"):
            return d
    return {}


def resets(text, said):
    """Epoch seconds of the reset that `text`, an error of the time `said`, names; 0 when it names none."""
    m = RESET.match(text.strip())
    if not m or not (m["month"] or m["hour"]):
        return 0
    try:
        zone = zoneinfo.ZoneInfo(m["zone"]) if m["zone"] else None
        at = said.astimezone(zone)
        hour = int(m["hour"]) % 12 + (12 if m["half"].lower() == "pm" else 0) if m["hour"] else 0
        day = at.replace(hour=hour, minute=int(m["minute"] or 0), second=0, microsecond=0)
        if m["month"]:
            month = datetime.datetime.strptime(m["month"], "%b").month
            # No year is given: a month already behind is next year's.
            day = day.replace(year=at.year + (month < at.month), month=month, day=int(m["day"]))
        elif day <= at:
            day += datetime.timedelta(days=1)
        return int(day.timestamp())
    except (ValueError, zoneinfo.ZoneInfoNotFoundError):
        return 0


def limit(turn):
    """The reset of the usage-limit error this turn is, 0 when unreadable; None when it is no such error."""
    if not (turn.get("isApiErrorMessage") and turn.get("error") == "rate_limit"):
        return None
    content = (turn.get("message") or {}).get("content")
    m = pane.LIMIT.search(" ".join(b.get("text", "") for b in content if isinstance(b, dict)))
    said = datetime.datetime.fromisoformat(turn["timestamp"].replace("Z", "+00:00"))  # Python < 3.11 takes no Z
    return resets(m.group(1), said) if m else None


def main():
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        sys.exit(__doc__)
    path = transcript(int(sys.argv[1]))
    at = limit(last_turn(path)) if path else None
    if at is None:
        sys.exit(1)
    print(at)


if __name__ == "__main__":
    main()
