#!/usr/bin/env python3
"""GPU requests shared by the dispatchers. Only the active section of the fleet plan can grant one.

A ready request with one leg of at most LANE_CARDS cards and LANE_MINUTES minutes, all inside the cards of a
`- GPU-LANE HOST CUDA,CUDA` line there, is granted without a line of its own, one per repo at a time. Its work
is stopped when its minutes since the first claim run out; after that it needs a decision line like any other.

request JOB --repo REPO --digest SHA --need HOST:COUNT:CUDA,CUDA --minutes M [--mem-gb GIB] [--missing TEXT] [--note TEXT]
status [JOB]                     # JSON, including the exact row the lead can put in the plan
block JOB [JOB ...] --minutes M [--reason TEXT]  # the lead defers: write the plan, commit it
grant JOB --note TEXT [--why TEXT] [--reserve GIB] [--early]  # the lead signs: check, write the plan, commit it
prune                            # the lead drops the plan lines of finished requests and commits
check JOB --digest SHA [--wait]  # exit 0 only while ready and granted
launch JOB --digest SHA --need-gb G [--hold] [--count N] -- COMMAND ...
finish JOB --digest SHA [--result TEXT] # retire a completed or withdrawn request

grant refuses, listing every reason: a request that is not waiting for a decision, still has `missing` or
finds too few free cards or a memory PSI full of PSI_FULL or more now (--early signs those three ahead), a plan
with uncommitted edits, and a host the plan gives a floor (a line `- GPU-MEM-FLOOR HOST GIB` anywhere in it) that
would keep less than that once --reserve, what this job and the running ones will still take on each host, is
off its MemAvailable, or whose memory log does not read. It prints what it read, and the host memory peaks
(--mem-gb) of this request and of the ones signed there that have not claimed yet, for --reserve to cover.
block puts one timed deferral per job where its old decision is, else at the end of the active section; without
--reason each keeps the reason it was deferred with. grant, block and prune each leave one commit that holds
only the plan.
"""
import argparse
import fcntl
import graphlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

from fleet import FLEET

LANE_CARDS = 2
LANE_MINUTES = 45
LANE_KILL_S = 60  # between the TERM at the end of a lane grant and the KILL
MEMORY_LOG = "tmp/hostmem/%Y-%m.jsonl"  # under a host's home, UTC month: claude-board's scripts/hostmem.py, a row a minute
MEMORY_LOG_S = 180  # a last row older than this says nothing about now
PSI_FULL = 5  # % of the last 10 s in which every task stood waiting for memory: 212 of the 215 readings `grant`
              # printed 2026-12-26 to 12-29 were under 1, the other three were 8.1, 8.1 and 10.4


def scope(spec):
    host, count, ids = spec.split(":")
    cards = sorted({int(x) for x in ids.split(",")})
    if not re.fullmatch(r"[\w.-]+", host) or not 0 < int(count) <= len(cards) or cards[0] < 0:
        raise ValueError("expected HOST:COUNT:CUDA,CUDA with enough candidates")
    return {"host": host, "count": int(count), "cuda": cards}


def token(row):
    needs = " ".join(f"{n['host']}:{n['count']}:" + ",".join(map(str, n["cuda"])) for n in row["needs"])
    return f"{row['job']} {row['digest']} {needs} {row['minutes']}m"


def current(plan):
    """The words of each line in the active section."""
    active = False
    for line in plan.splitlines():
        if line.startswith("## "):
            active = line.strip() == "## \u73b0\u5728"
        elif active:
            yield line.split()


def decision(row, plan, now):
    """An exact, unique active line. Explanations live on separate lines."""
    matches = [" ".join(fields) for fields in current(plan)
               if fields[:1] == ["-"] and fields[1:2] in (["GPU-GRANT"], ["GPU-BLOCK"]) and fields[2:3] == [row["job"]]]
    if row.get("finished"):
        return "finished", ""
    if len(matches) > 1:
        return "conflict", "multiple decisions"
    if matches:
        key = token(row)
        if matches[0] == "- GPU-GRANT " + key:
            return ("preparing" if row.get("missing") else "granted"), ""
        prefix = "- GPU-BLOCK " + key + " "
        if matches[0].startswith(prefix):
            until, _, reason = matches[0][len(prefix):].partition(" ")
            if until.isdecimal() and reason:
                when = time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(int(until)))
                return ("blocked" if int(until) > now else "due"), f"{reason} until {when}"
        return "conflict", "check the plan token"
    return "pending", ""


def lanes(plan):
    """Cards the lead opened to small requests on each host, and the lane lines that do not parse."""
    cards, bad = defaultdict(set), []
    for fields in current(plan):
        if fields[1:2] == ["GPU-LANE"]:
            if len(fields) == 4 and fields[0] == "-" and re.fullmatch(r"\d+(,\d+)*", fields[3]):
                cards[fields[2]].update(map(int, fields[3].split(",")))
            else:
                bad.append(" ".join(fields))
    return cards, bad


def in_lane(row, plan):
    """Small enough, and every candidate card is in a lane on that host."""
    if len(row["needs"]) != 1 or row["minutes"] > LANE_MINUTES or row.get("missing"):
        return False
    need = row["needs"][0]
    return need["count"] <= LANE_CARDS and set(need["cuda"]) <= lanes(plan)[0][need["host"]]


def lane_end(row):
    """A lane grant lasts its minutes from the first claim, or from the grant until then."""
    return row.get("claimed", row["lane"]) + 60 * row["minutes"] + LANE_KILL_S


def lane(root, row, plan, now):
    """One live lane grant per repo. A claimed one runs out its time even if the lane closes; an unclaimed
    one is dropped when the lane closes or its time passes, and has to win the repo's turn again."""
    if "lane" in row:
        live = now < lane_end(row) - LANE_KILL_S
        if "claimed" in row:
            return (("preparing" if row.get("missing") else "granted"), "lane") if live else ("pending", "lane time used")
        if live and in_lane(row, plan):
            return "granted", "lane"
        del row["lane"]
    if "claimed" in row or not in_lane(row, plan):
        return "pending", ""
    for file in root.glob("*.json"):
        other = json.loads(file.read_text())
        if (other["job"] != row["job"] and other["repo"] == row["repo"] and "lane" in other
                and not other.get("finished") and now < lane_end(other)):
            return "pending", "lane taken by " + other["job"]
    row["lane"] = now
    return "granted", "lane"


def read_plan(path):
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def update(path, job, args=None):
    """Serialize retries across hosts. Readers never see a partially written request."""
    if not re.fullmatch(r"[A-Za-z0-9][\w.-]*", job):
        raise ValueError(f"not a job slug: {job}")
    root = path.parent / "markers" / "gpu-requests"
    root.mkdir(parents=True, exist_ok=True)
    file = root / (job + ".json")
    # POSIX locks: some hosts reach this directory over NFS and one by its local path, and flock does not
    # exclude across those two.
    with (root / (job + ".lock")).open("a") as lock, (root / ".lane.lock").open("a") as turn:
        fcntl.lockf(lock, fcntl.LOCK_EX)
        now = int(time.time())
        old = json.loads(file.read_text()) if file.exists() else {}
        row = dict(old)
        if args and args.action == "request":
            if args.minutes <= 0 or len({n["host"] for n in args.need}) != len(args.need):
                raise ValueError("use positive minutes and one need per host")
            fixed = {"job": job, "repo": args.repo, "digest": args.digest, "needs": args.need, "minutes": args.minutes}
            if old and (old.get("finished") or any(old[k] != v for k, v in fixed.items())):
                raise ValueError("changed or retired request, use a new phase id")
            row.update(fixed, requested=old.get("requested", now), missing=args.missing, note=args.note)
            if args.mem_gb is not None:
                row["mem_gb"] = args.mem_gb
            if not args.missing:
                row.setdefault("ready", now)
        if not row:
            raise ValueError(f"unknown request {job}")
        if args and getattr(args, "digest", row["digest"]) != row["digest"]:
            raise ValueError("artifact digest mismatch")
        if args and args.action == "finish":
            row.setdefault("finished", now)
            if getattr(args, "result", ""):
                row.setdefault("result", args.result)
        plan = read_plan(path)
        state, reason = decision(row, plan, now)
        if state == "pending" and ("lane" in row or in_lane(row, plan)):
            fcntl.lockf(turn, fcntl.LOCK_EX)  # held through the write, so two jobs of a repo cannot both pass
            state, reason = lane(root, row, plan, now)
        if state in ("granted", "preparing", "blocked"):
            row.setdefault("answered", now)
        if state == "granted":
            row.setdefault("granted", now)
            if args and args.action == "execute" and os.getenv("GPU_REQUEST_ID") == job:
                row.setdefault("claimed", now)
        if row != old:
            tmp = file.with_suffix(".tmp")
            tmp.write_text(json.dumps(row, ensure_ascii=False) + "\n")
            os.replace(tmp, file)
        elapsed = {f"{a}_to_{b}_s": row[b] - row[a] for a, b in (
            ("requested", "answered"), ("requested", "granted"), ("ready", "claimed"), ("granted", "claimed"))
            if a in row and b in row}
        return dict(row, state=state, reason=reason, grant="- GPU-GRANT " + token(row), **elapsed)


def requests(path, repo=None, previous=()):
    for file in sorted((path.parent / "markers" / "gpu-requests").glob("*.json")):
        row = json.loads(file.read_text())
        if repo and row["repo"] != repo:
            continue
        if not row.get("finished") or file.stem in previous:
            yield update(path, file.stem)


def scan(config, repo, last, keep, out, now):
    if not config:
        return
    keep["requests"] = {}
    try:
        keep["bad_lanes"] = lanes(read_plan(Path(config)))[1]
        if keep["bad_lanes"] and keep["bad_lanes"] != last.get("bad_lanes"):
            out.append("GPU lane lines ignored, use - GPU-LANE HOST CUDA,CUDA: " + " | ".join(keep["bad_lanes"]))
        done, due = False, []
        for r in requests(Path(config), repo, last.get("requests", {})):
            job, state = r["job"], r["state"]
            if state == "finished":
                out.append(f"GPU finished {job} {r.get('result', '')}".rstrip())
                done = True
                continue
            note = f"{r['note']} host memory peak {r['mem_gb']:g} GiB".strip() if r.get("mem_gb") else r["note"]
            key = [state, r["reason"], r["missing"], note]
            keep["requests"][job] = key
            due += [job] if state == "due" else []
            if state in ("pending", "conflict", "due") or last.get("requests", {}).get(job) != key:
                age = int((now - r["requested"]) / 60)
                urgent = " wait exceeds run estimate" if age >= r["minutes"] and state != "granted" else ""
                out.append(f"GPU {state} {r['repo']} {age}m{urgent} | {r['grant']} | "
                           f"{r['reason']} {r['missing'] or 'ready'} {note}".rstrip())
        if due and not repo:
            out.append(f"GPU defer: `python3 {Path(__file__).resolve()} block {' '.join(due)} --minutes M` renews the due "
                       "ones not signed now, each with its old reason (--reason TEXT when it changed)")
        if done and not repo:
            out.append(f"GPU prune: `python3 {Path(__file__).resolve()} prune` drops the plan lines of the finished")
    except (ValueError, OSError, KeyError) as e:
        out.append(f"GPU request scan incomplete: {e}")


def waiters(host):
    """A claim helper can appear between the lock and process samples."""
    return (p for p in host["waiting"] if "gpu_wait.py claim " not in p["cmd"])


def claim_progress(host, waiter):
    """The total requested and the part already claimed by this local queue entry."""
    options = waiter["cmd"].partition(" -- ")[0]
    num = re.search(r"--num-gpus[= ](\d+)", options)
    count = int(num[1]) if num else 1
    job = waiter.get("gpu_request")
    if count <= 1 or "--ahead" not in options.split() or not job or waiter.get("registration") != job:
        return count, 0
    cards = {i for p in host["claims"] if p.get("gpu_request") == job for i in p["cuda"]}
    return count, len(cards)


def contention(snap, now):
    """Possible dependencies only. Never release a card based on a sampled wait graph."""
    names = {w["key"]: w.get("name") or w["key"] for w in snap.get("windows", [])}

    def owner(proc):
        match = re.search(r"gpu_queue[.]py execute ([\w.-]+)", proc.get("cmd", ""))
        return proc.get("gpu_request") or (match[1] if match else names.get(proc.get("card")))

    hosts = [h for h in snap.get("gpus", []) if not h["stale"]]
    held = defaultdict(dict)
    blockers = defaultdict(set)
    for h in hosts:
        for p in h["claims"]:
            if job := owner(p):
                for card in p["cuda"]:
                    held[job][h["host"], card] = p.get("started_at") or now
    for h in hosts:
        host = h["host"]
        for p in waiters(h):
            job = owner(p)
            options = p["cmd"].partition(" -- ")[0]
            if "gpu_wait.py" not in options:
                continue
            count, claimed = claim_progress(h, p)
            remaining = count - claimed
            skip = re.search(r"--exclude[= ]([0-9,]+)", options)
            excluded = set(map(int, re.findall(r"\d+", skip[1]))) if skip else set()
            candidates = set(range(len(h["cards"]))) - excluded
            if "candidates" in p:
                registered = p["candidates"]
                if registered is not None:
                    extra = set(registered) & excluded
                    candidates.intersection_update(registered)
                else:
                    extra = excluded
                if extra:
                    yield f"GPU scope {host} {p['registration']} registered but excluded {sorted(extra)}"
            if not job:
                continue
            if held[job]:
                since = p.get("started_at") or now
                minutes = sum(max(0, now - max(since, t)) for t in held[job].values()) / 60
                progress = (f"{host} {claimed}/{count} claimed, {remaining} more" if claimed
                            else f"waiting for {host} x{count}")
                yield (f"GPU {job} holding {sorted(held[job])} {progress} "
                       f"among CUDA {sorted(candidates)} ({minutes:.1f} card-min overlap)")
            owners = defaultdict(set)
            for other, cards in held.items():
                for machine, card in cards:
                    if machine == host and card in candidates:
                        owners[card].add(other)
            if len(candidates) - len(owners) < remaining:
                for jobs in owners.values():
                    blockers[job].update(jobs - {job})
    try:
        graphlib.TopologicalSorter(blockers).prepare()
    except graphlib.CycleError as error:
        yield "GPU possible wait cycle " + " -> ".join(reversed(error.args[1]))


def room(need, plan, reserve, now):
    """What one leg finds on its host: a line of what was read, what --early signs ahead of (too few free cards,
    memory pressure), too little memory."""
    # Imported here: both read the board's config, which a requester may not have, and board_gpus imports this file.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gpu-priority" / "scripts"))
    import board_gpus
    import dispatch
    name = need["host"]
    host = next((h for h in dispatch.call("GET", "/api/windows").get("gpus", [])
                 if not h["stale"] and (h["host"] in name or name in h["host"])), None)
    if not host:
        return f"{name}: no current row on the board", [f"{name} not read"], ""
    free = [i for i in board_gpus.free_ordinals(host) if i in need["cuda"]]
    early = [] if len(free) >= need["count"] else [f"{name} has {len(free)} of {need['count']} cards free"]
    floor = re.search(rf"^- GPU-MEM-FLOOR {re.escape(name)} (\d+)$", plan, re.M)
    floor = int(floor[1]) if floor else 0
    homes = FLEET.get("dispatch", {}).get("homes", "").replace("<NN>", host["host"])
    try:
        with open(os.path.join(homes, time.strftime(MEMORY_LOG, time.gmtime(now))), "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 65536))
            row = json.loads(f.read().splitlines()[-1])
        if now - row["t"] > MEMORY_LOG_S:
            raise ValueError("old")
    except (OSError, ValueError, IndexError):
        return f"{name}: free CUDA {free}, memory not read", early, f"{name} memory not read" if floor else ""
    left, psi = row["mem"]["MemAvailable"] / 2**20 - reserve, row["psi"]["full_avg10"]
    early += [f"{name} is short of memory now, PSI full {psi}"] if psi >= PSI_FULL else []
    return (f"{name}: free CUDA {free}, {left:.0f} GiB available after the reserve (floor {floor or 'not in the plan'}), "
            f"PSI full {psi}", early, f"{name} keeps {left:.0f} GiB, floor {floor}" if left < floor else "")


def to_come(path, row, host):
    """The host memory peaks `grant` cannot see in MemAvailable: this request's and those of the ones signed on
    `host` that have not claimed a card yet."""
    peaks = {r["job"]: r.get("mem_gb") for r in requests(path)
             if r["job"] != row["job"] and r["state"] in ("granted", "preparing") and "claimed" not in r
             and host in (n["host"] for n in r["needs"])}
    said = lambda x: "not given" if x is None else f"{x:g} GiB"
    return (f"{host}: host memory peak of this request {said(row.get('mem_gb'))}; signed there and not claimed yet: "
            + (f"{sum(x or 0 for x in peaks.values()):g} GiB (" + ", ".join(f"{j} {said(x)}" for j, x in peaks.items()) + ")"
               if peaks else "none"))


def write_plan(path, lines, title, body=""):
    """Replace the plan in one step and commit it alone, unless it holds someone's uncommitted edits."""
    git = ["git", "-C", str(path.parent)]
    if subprocess.run([*git, "diff", "--quiet", "HEAD", "--", path.name]).returncode:
        raise ValueError("the plan has uncommitted edits or is not in git, commit it first")
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    subprocess.run([*git, "commit", "-q", "-m", time.strftime("%m-%d %H:%M ") + title, *(["-m", body] if body else []),
                    "--", path.name], check=True)


def decided(lines, job):
    """The slice of the active section's line that decides `job`, with the 「上一行」 line that explains it."""
    active = False
    for i, line in enumerate(lines):
        words = line.split()
        if line.startswith("## "):
            active = line.strip() == "## 现在"
        elif active and words[:1] == ["-"] and words[1:3] in (["GPU-GRANT", job], ["GPU-BLOCK", job]):
            return slice(i, i + 2 if "".join(lines[i + 1:i + 2]).startswith("- 上一行") else i + 1)
    return None


def place(lines, job):
    """Where the decision of `job` goes: in place of its old one, else at the end of the active section."""
    if at := decided(lines, job):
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
    bad = [] if args.early or not row["missing"] else ["missing " + row["missing"]]
    for need in row["needs"]:
        said, early, memory = room(need, read_plan(path), args.reserve, time.time())
        print(said, to_come(path, row, need["host"]), sep="\n", file=sys.stderr)
        bad += ([] if args.early else early) + ([memory] if memory else [])
    if bad:
        raise ValueError("not signed: " + "; ".join(bad))
    lines = read_plan(path).splitlines()  # again: reading the hosts took a while
    lines[place(lines, row["job"])] = [row["grant"], f"- 上一行是 {args.note.strip().rstrip('。')}（{time.strftime('%m-%d %H:%M')} 签）。跑完两行都删。"]
    write_plan(path, lines, f"签 {row['job']}", args.why)


def block(path, rows, minutes, reason):
    """Defer requests in one commit, or none of them. Returns the lines written."""
    if minutes <= 0 or reason is not None and (not reason.strip() or "\n" in reason):
        raise ValueError("use a positive delay and one line of explanation")
    lines, until, new, bad = read_plan(path).splitlines(), int(time.time()) + minutes * 60, [], []
    for row in rows:
        running = "claimed" in row and row["state"] in ("granted", "preparing")
        if running or row["state"] in ("conflict", "finished"):
            bad.append(f"{row['job']} is {'claimed' if running else row['state']} {row['reason']}".rstrip())
            continue
        at, key = place(lines, row["job"]), f"- GPU-BLOCK {token(row)} "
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
    write_plan(path, lines, f"推迟 {jobs[0] if len(jobs) == 1 else f'{len(jobs)} 件'}到 {time.strftime('%m-%d %H:%M', time.localtime(until))}",
               "\n".join(jobs + ([reason] if reason else ["理由没变"])))
    return new


def prune(path):
    """Drop the decisions of finished requests from the active section. Returns the lines dropped."""
    lines, gone, jobs = read_plan(path).splitlines(), [], []
    for file in sorted((path.parent / "markers" / "gpu-requests").glob("*.json")):
        while (at := decided(lines, file.stem)) and json.loads(file.read_text()).get("finished"):
            gone += lines[at]
            jobs.append(file.stem)
            del lines[at]
    if gone:
        write_plan(path, lines, f"删跑完的 {len(jobs)} 件", "\n".join(jobs))
    return gone


def launch(row, args, command):
    """Register the local leg. Re-read the grant inside the claim before starting any work."""
    host = socket.gethostname().split(".")[0]
    need = next((n for n in row["needs"] if n["host"] == host), None)
    if not need or not command:
        raise ValueError("missing command or no leg on this host")
    count = need["count"] if args.count is None else args.count
    if not 0 < count <= need["count"]:
        raise ValueError("invalid claim size")
    if args.action == "execute":
        cards = set(map(int, os.environ["CUDA_VISIBLE_DEVICES"].split(",")))
        if len(cards) != count or not cards.issubset(need["cuda"]):
            raise ValueError("claim outside approved scope")
        if row["reason"] == "lane":
            left = max(1, int(lane_end(row) - LANE_KILL_S - time.time()))
            command = ["timeout", f"--kill-after={LANE_KILL_S}", f"{left}s", *command]
        os.execvp(command[0], command)
    board = os.environ.get("CLAUDE_BOARD_DIR") or FLEET["board"]["dir"]
    scripts = Path(board).expanduser().resolve() / "scripts"
    py = sys.executable
    probe = subprocess.check_output([py, "-c", "import gpu_wait; print(*gpu_wait.cuda_uuids())"], cwd=scripts)
    visible = set(map(int, probe.split()))
    usable = visible.intersection(need["cuda"]) - set(args.avoid)
    if len(usable) < count:
        raise ValueError("not enough visible CUDA ordinals in this grant")
    exclude = ",".join(map(str, sorted(visible - usable)))
    os.environ.update(GPU_TOOLS=str(scripts), GPU_REQUEST_ID=row["job"])
    os.execv(py, [py, str(scripts / "gpu_busy.py"), "register", row["job"], "--",
                  py, str(scripts / "gpu_wait.py"), "--ahead", "--exclude", exclude,
                  "--num-gpus", str(count), "--need-gb", str(args.need_gb),
                  "--interval-min", "0.25", "--timeout-min", str(args.timeout_min),
                  *(["--hold"] if args.hold else []), "--",
                  py, str(Path(__file__).resolve()), "execute", row["job"], "--digest", row["digest"],
                  "--count", str(count), "--", *command])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("prune").set_defaults(job=None)
    p = sub.add_parser("block")
    p.add_argument("jobs", nargs="+", metavar="job")
    p.add_argument("--minutes", type=int, required=True)
    p.add_argument("--reason", help="what they wait for, one line; without it each keeps the reason it has")
    for verb in ("request", "finish", "check", "status", "grant", "launch", "execute"):
        p = sub.add_parser(verb)
        p.add_argument("job", nargs="?" if verb == "status" else None)
        if verb in ("request", "finish", "check", "launch", "execute"):
            p.add_argument("--digest", required=True)
        if verb == "request":
            p.add_argument("--minutes", type=int, required=True)
            p.add_argument("--mem-gb", type=float, help="peak host memory it takes on each host, GiB")
            p.add_argument("--need", type=scope, action="append", required=True)
            p.add_argument("--repo", required=True)
            p.add_argument("--missing", default="")
            p.add_argument("--note", default="")
        if verb == "check":
            p.add_argument("--wait", action="store_true", help="poll the plan without taking a place on the host")
        if verb == "finish":
            p.add_argument("--result", default="", help="one-line outcome for the next dispatcher scan")
        if verb == "grant":
            p.add_argument("--note", required=True, help="whose, done by when, what goes first; the line under the grant")
            p.add_argument("--why", default="", help="the reasoning, for the commit message")
            p.add_argument("--reserve", type=float, default=0, help="GiB this job and the running ones will still take")
            p.add_argument("--early", action="store_true", help="sign with something missing, too few cards free or memory pressure now")
        if verb in ("launch", "execute"):
            p.add_argument("--count", type=int)
        if verb == "launch":
            p.add_argument("--need-gb", required=True, type=float)
            p.add_argument("--hold", action="store_true")
            p.add_argument("--avoid", type=lambda s: [int(x) for x in s.split(",")], default=[],
                           help="granted CUDA ordinals to leave alone, such as one that faulted: 6 or 5,6")
            p.add_argument("--timeout-min", type=float, default=15)
    cut = sys.argv.index("--") if "--" in sys.argv else len(sys.argv)
    args = ap.parse_args(sys.argv[1:cut])
    config = FLEET.get("gpu", {}).get("plan")
    if not config:
        ap.error("configure gpu.plan")
    path = Path(config)
    if args.action in ("prune", "block"):
        try:
            print("\n".join(prune(path) if args.action == "prune" else
                            block(path, [update(path, job) for job in dict.fromkeys(args.jobs)], args.minutes, args.reason))
                  or "nothing to prune")
        except (OSError, ValueError, subprocess.CalledProcessError) as e:
            ap.error(str(e))
        return 0
    if args.job is None:
        print(json.dumps(list(requests(path)), ensure_ascii=False))
        return 0
    if not re.fullmatch("[0-9a-f]{8,64}", getattr(args, "digest", "00000000")):
        ap.error("use a hex digest")
    try:
        row = update(path, args.job, args)
        if args.action == "check" and args.wait:
            previous = None
            while row["state"] in ("pending", "preparing", "blocked", "due"):
                current = row["state"], row["reason"], row["missing"]
                if current != previous:
                    print(time.strftime("%FT%T%z"), row["job"], *current, file=sys.stderr, flush=True)
                    previous = current
                time.sleep(60)
                row = update(path, args.job, args)
        if args.action == "grant":
            grant(path, row, args)
            row = update(path, args.job, args)
        if args.action in ("launch", "execute"):
            if row["state"] != "granted":
                print(row["state"], file=sys.stderr)
                return 3
            launch(row, args, sys.argv[cut + 1:])
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        ap.error(str(e))
    print(json.dumps(row, ensure_ascii=False))
    return 3 if args.action == "check" and row["state"] != "granted" else 0


if __name__ == "__main__":
    sys.exit(main())
