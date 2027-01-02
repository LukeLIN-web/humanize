#!/usr/bin/env python3
"""The lead's decisions on GPU requests: sign one, or defer some. Every other command is gpu_queue.py's.

grant JOB --note TEXT [--why TEXT] [--reserve GIB] [--early]  # check the hosts, write the plan, commit it
block JOB [JOB ...] --minutes M [--reason TEXT]               # write the plan, commit it

It is a file of its own because a sealed launch package calls gpu_queue.py and checks its bytes before it launches:
a change there stops every package that has not launched yet. No package calls this one.

grant refuses, listing every reason: a request that is not waiting for a decision, still has `missing` or
finds too few free cards now (--early signs those two ahead), a plan with uncommitted edits, a host whose memory
PSI full is PSI_FULL or more now, and a host the plan gives a floor (a line `- GPU-MEM-FLOOR HOST GIB` anywhere in
it) that would keep less than that once --reserve, what this job and the running ones will still take on each
host, is off its MemAvailable, or whose memory log does not read. It prints what it read, the host memory peaks
(`mem-gb=GIB` in the note of a request) of this request and of the ones signed there that have not claimed yet,
for --reserve to cover, and the rows of the plan's 「主机约束」 that name the host (standing), which it does not check.
block puts one timed deferral per job where its old decision is, else at the end of the active section; without
--reason each keeps the reason it was deferred with. Each command leaves one commit that holds only the plan.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import gpu_queue as q

PSI_FULL = 5  # % of the last 10 s in which every task stood waiting for memory: 212 of the 215 readings `grant`
              # printed 2026-12-26 to 12-29 were under 1, the other three were 8.1, 8.1 and 10.4


def peak(row):
    """The most host memory the job holds on one host, GiB, as its note gives it."""
    said = re.search(r"\bmem-gb=(\d+(?:\.\d+)?)", row["note"])
    return float(said[1]) if said else None


def to_come(path, row, host):
    """The host memory peaks `grant` cannot see in MemAvailable: this request's and those of the ones signed on
    `host` that have not claimed a card yet."""
    peaks = {r["job"]: peak(r) for r in q.requests(path)
             if r["job"] != row["job"] and r["state"] in ("granted", "preparing") and "claimed" not in r
             and host in (n["host"] for n in r["needs"])}
    said = lambda x: "not given" if x is None else f"{x:g} GiB"
    return (f"{host}: host memory peak of this request {said(peak(row))}; signed there and not claimed yet: "
            + (f"{sum(x or 0 for x in peaks.values()):g} GiB (" + ", ".join(f"{j} {said(x)}" for j, x in peaks.items()) + ")"
               if peaks else "none"))


def standing(plan, host):
    """The rows of the plan's 「主机约束」 that name `host`: whole, by the number it ends in, or within a range of them."""
    rows = re.search(r"^## 主机约束\n(.*?)(?=^## |\Z)", plan, re.M | re.S)
    number = re.search(r"\d*$", host)[0]

    def named(row):
        alone = number and re.search(rf"(?<![A-Za-z0-9_:.#-]){number}(?![A-Za-z0-9_:.%-])(?! *(?:[GM]i?B|分钟|小时|秒|次|行|天))", row)
        return (alone or re.search(rf"(?<![A-Za-z0-9]){re.escape(host)}(?![A-Za-z0-9])", row)
                or number and any(int(a) <= int(number) <= int(b) for a, b in re.findall(r"(?<![A-Za-z0-9])(\d+)–(\d+)", row)))
    return [row for row in (rows[1] if rows else "").splitlines()
            if row.startswith("- ") and not row.startswith("- GPU-MEM-FLOOR ") and named(row)]


def place(lines, job):
    """Where the decision of `job` goes: in place of its old one, else at the end of the active section."""
    if at := q.decided(lines, job):
        return at
    start = lines.index("## 现在") + 1
    end = next((i for i, line in enumerate(lines) if i >= start and line.startswith("## ")), len(lines))
    while end > start and not lines[end - 1].strip():
        end -= 1
    return slice(end, end)


def grant(path, row, args):
    """Sign one request, after every check a machine can make."""
    if row["state"] not in ("pending", "blocked", "due"):
        raise ValueError(f"not signed: {row['job']} is {row['state']} {row['reason']}".rstrip())
    if not args.note.strip() or "\n" in args.note:
        raise ValueError("--note is one line")
    early, floors = ["missing " + row["missing"]] if row["missing"] else [], []
    for need in row["needs"]:
        plan = q.read_plan(path)
        said, cards, memory = q.room(need, plan, args.reserve, time.time())
        print(said, to_come(path, row, need["host"]), *standing(plan, need["host"]), sep="\n", file=sys.stderr)
        psi = re.search(r"PSI full ([\d.]+)$", said)  # room gives it only in its line
        early += [cards] if cards else []
        floors += [f"{need['host']} is short of memory now, PSI full {psi[1]}"] if psi and float(psi[1]) >= PSI_FULL else []
        floors += [memory] if memory else []
    if bad := ([] if args.early else early) + floors:
        raise ValueError("not signed: " + "; ".join(bad))
    lines = q.read_plan(path).splitlines()  # again: reading the hosts took a while
    lines[place(lines, row["job"])] = [row["grant"], f"- 上一行是 {args.note.strip().rstrip('。')}（{time.strftime('%m-%d %H:%M')} 签）。跑完两行都删。"]
    q.write_plan(path, lines, f"签 {row['job']}", args.why)


def block(path, rows, minutes, reason):
    """Defer requests in one commit, or none of them. Returns the lines written."""
    if minutes <= 0 or reason is not None and (not reason.strip() or "\n" in reason):
        raise ValueError("use a positive delay and one line of explanation")
    lines, until, new, bad = q.read_plan(path).splitlines(), int(time.time()) + minutes * 60, [], []
    for row in rows:
        running = "claimed" in row and row["state"] in ("granted", "preparing")
        if running or row["state"] in ("conflict", "finished"):
            bad.append(f"{row['job']} is {'claimed' if running else row['state']} {row['reason']}".rstrip())
            continue
        at, key = place(lines, row["job"]), f"- GPU-BLOCK {q.token(row)} "
        old = lines[at]
        why = reason or (old[0].removeprefix(key).partition(" ")[2] if old and old[0].startswith(key) else "")
        if not why:
            bad.append(f"{row['job']} has no reason to keep, give --reason")
            continue
        new.append(f"{key}{until} {why.strip()}")
        lines[at] = [new[-1]] + ([] if reason else old[1:])  # the line that explains an unchanged reason stays
    if bad:
        raise ValueError("not deferred: " + "; ".join(bad))
    jobs = [row["job"] for row in rows]
    q.write_plan(path, lines, f"推迟 {jobs[0] if len(jobs) == 1 else f'{len(jobs)} 件'}到 {time.strftime('%m-%d %H:%M', time.localtime(until))}",
                 "\n".join(jobs + ([reason] if reason else ["理由没变"])))
    return new


def renewal(seen):
    """The command that renews the deferrals that ran out, from the requests gpu_queue.scan kept."""
    due = [job for job, (state, *_) in seen.items() if state == "due"]
    if due:
        yield (f"GPU defer: `python3 {Path(__file__).resolve()} block {' '.join(due)} --minutes M` renews the due "
               "ones not signed now, each with its old reason (--reason TEXT when it changed)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="action", required=True)
    p = sub.add_parser("grant")
    p.add_argument("jobs", nargs=1, metavar="job")
    p.add_argument("--note", required=True, help="whose, done by when, what goes first; the line under the grant")
    p.add_argument("--why", default="", help="the reasoning, for the commit message")
    p.add_argument("--reserve", type=float, default=0, help="GiB this job and the running ones will still take")
    p.add_argument("--early", action="store_true", help="sign with something missing or too few cards free now")
    p = sub.add_parser("block")
    p.add_argument("jobs", nargs="+", metavar="job")
    p.add_argument("--minutes", type=int, required=True)
    p.add_argument("--reason", help="what they wait for, one line; without it each keeps the reason it has")
    args = ap.parse_args()
    config = q.FLEET.get("gpu", {}).get("plan")
    if not config:
        ap.error("configure gpu.plan")
    path = Path(config)
    try:
        for job in args.jobs:
            if not re.fullmatch(r"[A-Za-z0-9][\w.-]*", job):
                raise ValueError(f"not a job slug: {job}")
        rows = [q.update(path, job) for job in dict.fromkeys(args.jobs)]
        if args.action == "grant":
            grant(path, rows[0], args)
            print(json.dumps(q.update(path, args.jobs[0]), ensure_ascii=False))
        else:
            print("\n".join(block(path, rows, args.minutes, args.reason)))
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        ap.error(str(e))
    return 0


if __name__ == "__main__":
    sys.exit(main())
