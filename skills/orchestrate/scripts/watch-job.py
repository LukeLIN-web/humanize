#!/usr/bin/env python3
"""Wait on a long job under a Monitor: poll its logs and print a line only when the agent has
something to act on, so the session wakes only then.

    watch-job.py --log 'run/logs/*.log' --log 'run/services/*.log' --match 'gate .*done' \\
        --ignore 'carb::windowing|services/proxy.*: Traceback' --pid 12345 --state run/watch.state \\
        --alive 'run/out/*.json' --done 'test $(ls run/out/*.json | wc -l) -ge 120'
    watch-job.py --check --log ... --match ... --ignore ...     # dry run over the whole logs

Prints (stdout; each line wakes the agent, lines of one round arrive as one notification):
- a new log line matching --match or a failure signature (ALERT), unless --ignore matches it; the same line of the same file only once; at most PER_FILE per file and
  ROUND_MAX per round. Dropped like --ignore's: what vLLM's frontend prints once its engine is gone
  (ENGINE_GONE), when the log shows before it that this engine was told to go, by its own `received
  signal=SIGTERM` or by supervise.py's ENGINE_TERM line, i.e. a stop somebody asked for; an engine that
  dies still wakes;
- DONE when the --done shell command exits 0 (exit 0); EXITED when every --pid is gone first
  (exit 2); --pid only sees processes on this host: a --pid not running on the first arm
  stops it at once with NO_PID (exit 2), the usual cause being a job on another host (give
  --alive there), and so does a --pid with a --state written on another host. Under
  relay-watch.sh (WATCH_RELAY=1 in the environment), which often runs on another host than
  the job, such a --pid is dropped with a PID_IGNORED line instead, as long as there is a
  --log or --alive to watch by: no EXITED then, and no CPU as a sign of life;
- STALL once when the whole job shows no sign of life for --stall seconds; again only after
  something moves. A sign of life is any of: a --log file grew; a path matching --alive
  changed (its mtime; the files are never read; `**` recurses); the --pid processes with
  their descendants used CPU (CPU_BUSY of one core or more between two rounds). So a log
  that is silent while the job is healthy (a wrapper's .out, a per-stage log, a log written
  only on errors) belongs in --log like any other: it is scanned and does not raise STALL
  while another log, a product or the CPU moves. A job whose only output is buffered or lands
  outside --log needs --alive or --pid, or it reads as stalled.
- EXPIRED after --for seconds (exit 1), with what moved meanwhile. It is not a finding:
  re-arm the same command and go on; it is no occasion to read the job's products.
  Under a Monitor: timeout_ms 1800000 with the default --for 1740. --state counts the
  expiries in a row (any other line resets the count); from the second on, the line says
  so and points to references/handoff.md (hand the wait off) instead of re-arming.

Re-arm with the same --state file: it carries on where the last run stopped, so lines written
between two runs are neither lost nor replayed and a stall is not reported twice. Without
--state (or on its first run) it starts at the current end of every log. Globs are expanded
again every round; a file that appears later is read from its start, one that shrank from 0.
It reads appended bytes, not inotify, so logs another host writes over NFS are seen.

--check reads every matching file from its start once and prints each kind of line it would
wake on (words with digits folded, first 100 characters) with how many lines and files, each
kind of failure line that --ignore drops, and every glob that matches no file. Run it on the
smoke run's logs before launching the full job: every failure the smoke hit must be listed
under the lines that wake, none under the dropped ones; lines a healthy job prints go into
--ignore; then --check again. The first run on a new --state file does the same pass by
itself over what the --log files already hold and, if any line there would wake, prints a
short CHECK block (those kinds and the dropped ones), so an unchecked filter shows up when the
watch is armed rather than one wake-up at a time.

A `.log` file that matches --alive but no --log glob is a log nobody reads for failures (a
per-worker or evaluator log the launcher writes next to its products): the first round that
sees one prints NOT IN --log once per --state, and --check lists them. A per-item `audit.log`
does not count: what it holds is that item's result.
"""
import argparse
import glob
import json
import os
import re
import socket
import subprocess
import sys
import time

# "ECC error", not a bare "ECC": Isaac Sim logs "ECC is enabled on physical device" at every start.
# "\bOOM", not a bare "OOM": object names in perception logs (CANNED_MUSHROOM) contain it.
# "ERROR" as well as "Error": shell launchers and logging print the level in capitals.
# Not PyTorch's allocator warning that one request did not fit: every healthy vLLM start prints it, and a
# request that fails for good raises an OutOfMemoryError, a line of its own.
# Nor vLLM's start-up INFO line on kv_cache_memory_bytes ("If OOM'ed, check the difference of initial free
# memory ..."): advice printed at every start with that option, not an event.
ALERT = (r"^(?!.*CUDACachingAllocator\.cpp.*memory (?:allocation|mapping) failed with OOM)"
         r"(?!.*kv_cache_memory_bytes.*If OOM'ed, check the difference of initial free memory).*"
         r"(?:Traceback|Error|ERROR|FAILED|Killed|\bOOM|out of memory|core dumped|Segmentation fault"
         r"|ECC error|Xid|\brc=[1-9])")
# What vLLM's frontend prints whenever its engine is gone: its last line (the Rust one), every line of the traceback of
# the task that reads from the engine, and the line of versions before those.
ENGINE_GONE = re.compile(r"LLM became permanently unhealthy|\bERROR \S+ \S+ \[async_llm\.py:\d+\]"
                         r"|Engine core proc \S+ died unexpectedly")
# How an engine names itself and says that it was told to go, and how supervise.py says so in the same log: older engines do not.
ENGINE_SAID = re.compile(r"\(EngineCore\w* pid=(\d+)\)(.*received signal=SIGTERM)?|^ENGINE_TERM (\d.*) frontend \d", re.M)
LOOK_BACK = 4 << 20      # bytes before that line searched for it: requests still being answered are logged in between
# Per-item logs named so hold what an audit found in that item: a result, not a failure of the job.
ITEM_LOG = "audit.log"
PER_FILE = 5
ROUND_MAX = 20
SEEN_MAX = 5000
KIND_CHARS = 100
CPU_BUSY = 0.05          # cores, averaged between two rounds, that count as the job working
ARM_KINDS = 5            # kinds per list in the CHECK block of a first run
TICK = os.sysconf("SC_CLK_TCK")


EMITTED = [0]            # lines this run has printed: any of them resets the count of expiries in a row


def emit(line):
    EMITTED[0] += 1
    print(line, flush=True)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def files_of(pattern):
    # relay-watch.sh writes relay.<host>.log into the launch directory: a `<dir>/*.log` glob would read the
    # relay's own `watch rc=1` lines as failures and wake the dispatcher every expiry
    return sorted(p for p in glob.glob(pattern) if not re.fullmatch(r"relay\.[^/]*\.log", os.path.basename(p)))


def size_of(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def newest_mtime(paths):
    times = []
    for p in paths:
        try:
            times.append(os.path.getmtime(p))
        except OSError:
            pass
    return max(times) if times else None


def tree_cpu(pids):
    """CPU seconds used so far by the live processes among pids, their descendants and, for a
    pid that leads a session, the rest of that session (how a setsid job is found); None when
    none of pids is alive."""
    procs = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as f:
                rest = f.read().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        procs[int(name)] = (int(rest[1]), int(rest[3]), int(rest[11]) + int(rest[12]))  # ppid, session, ticks
    roots = {p for p in pids if p in procs}
    if not roots:
        return None
    sessions = {p for p in roots if procs[p][1] == p}
    kids = {}
    for pid, (ppid, _, _) in procs.items():
        kids.setdefault(ppid, []).append(pid)
    tree, todo = set(), list(roots)
    while todo:
        pid = todo.pop()
        if pid not in tree:
            tree.add(pid)
            todo.extend(kids.get(pid, []))
    tree |= {pid for pid, (_, sid, _) in procs.items() if sid in sessions}
    return sum(procs[pid][2] for pid in tree) / TICK


def planned_stop(path, ln, end):
    """ln says that a vLLM engine is gone, and the last engine heard of before it had been told to go."""
    if not ENGINE_GONE.search(ln):
        return False
    with open(path, "rb") as f:
        f.seek(max(0, end - LOOK_BACK))
        before, found, _ = f.read(end - f.tell()).decode(errors="replace").partition(ln)
    last, told = set(), set()
    for pid, signal, stopped in ENGINE_SAID.findall(before):
        last = {pid} if pid else set(re.findall(r"(\d+)\(", stopped))
        if signal or stopped:
            told |= last
    return bool(found and last & told)


def ignored(ignore, path, ln, end):
    """--ignore matches the line itself (stripped, so ^ anchors at its first character) or
    `<path>: <line>` (so a pattern can name the log it applies to), or it is a planned stop;
    end: an offset in path at or after the end of the line."""
    return bool(ignore) and bool(ignore.search(ln) or ignore.search(f"{path}: {ln}")) or planned_stop(path, ln, end)


def survey(a, pattern, ignore):
    """Read every --log file from its start: the kinds of line that would wake, the kinds of
    failure line dropped, the globs without files, how many files and lines."""
    wake, dropped, globs_empty, files, n_lines = {}, {}, [], set(), 0
    for g in a.log:
        paths = files_of(g)
        if not paths:
            globs_empty.append(g)
        for path in paths:
            if path in files:
                continue
            files.add(path)
            with open(path, "rb") as f:
                for raw in f:
                    n_lines += 1
                    ln = raw.decode(errors="replace").strip()
                    if not pattern.search(ln):
                        continue
                    kinds = dropped if ignored(ignore, path, ln, f.tell()) else wake
                    k = kinds.setdefault(re.sub(r"\w*\d[\w,.:-]*", "N", ln)[:KIND_CHARS], [0, set(), path, ln])
                    k[0] += 1
                    k[1].add(path)
    ranked = [sorted(kinds.values(), key=lambda k: -k[0]) for kinds in (wake, dropped)]
    return ranked[0], ranked[1], globs_empty, len(files), n_lines


def kind_lines(ranked, limit):
    out = [f"{count:6d} lines {len(paths):4d} files | {ln[:240]} | first in {os.path.basename(first)}"
           for count, paths, first, ln in ranked[:limit]]
    if len(ranked) > limit:
        out.append(f"(+{len(ranked) - limit} more kinds)")
    return out


def unread_logs(a):
    """`.log` files under --alive that no --log glob reads. --alive is globbed first: a log created between
    the two globs then lands in neither or in both, never in --alive alone."""
    alive = {p for g in a.alive for p in glob.glob(g, recursive=True)
             if p.endswith(".log") and os.path.basename(p) != ITEM_LOG}
    read = {p for g in a.log for p in files_of(g)}
    return sorted(alive - read)


def check(a, pattern, ignore):
    wake, dropped, globs_empty, n_files, n_lines = survey(a, pattern, ignore)
    print(f"CHECK: {n_files} files, {n_lines} lines, {len(wake)} kinds of line would wake you")
    print("\n".join(kind_lines(wake, 40)))
    if dropped:
        print(f"DROPPED by --ignore or as a planned stop: {len(dropped)} kinds of failure line (narrow --ignore if one is a real failure)")
        print("\n".join(kind_lines(dropped, 20)))
    for g in globs_empty:
        print(f"NO FILES: {g}")
    unread = unread_logs(a)
    if unread:
        print(f"NOT IN --log: {len(unread)} .log files under --alive, e.g. " + ", ".join(unread[:3]))


def check_on_arm(a, pattern, ignore):
    wake, dropped, _, n_files, n_lines = survey(a, pattern, ignore)
    if not wake:     # dropped lines alone do not wake: a filter set after --check drops some on purpose
        return
    out = [f"CHECK on first arm ({n_files} files, {n_lines} lines already in --log; shown once per --state): "
           f"{len(wake)} kinds of line would wake you, --ignore drops {len(dropped)} kinds of failure line. "
           "Put what a healthy job prints into --ignore, narrow --ignore if it drops a real failure, "
           "then start again with a new --state; --check lists every kind."]
    for title, ranked in (("would wake", wake), ("dropped", dropped)):
        out += [f"{title}: {ln}" for ln in kind_lines(ranked, ARM_KINDS)]
    emit("\n".join(out))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--log", action="append", default=[], help="glob, repeatable; read for lines, growth is a sign of life")
    ap.add_argument("--alive", action="append", default=[],
                    help="glob of what the job writes besides its logs (products; ** recurses), repeatable; "
                         "never read, a change of mtime is a sign of life")
    ap.add_argument("--match", action="append", default=[], help="regex of milestone lines to print as well as the failure signatures; repeatable, ORed")
    ap.add_argument("--ignore", action="append", default=[], help="regex of lines never to print (what a healthy job prints anyway), matched against the stripped line and against `<path>: <line>`; repeatable, ORed")
    ap.add_argument("--done", help="shell command; exit 0 means finished (judge by the job's products)")
    ap.add_argument("--pid", type=int, action="append", default=[], help="pid on this host, repeatable; CPU used under it is a sign of life")
    ap.add_argument("--state", help="file that carries offsets, printed lines, the stall and the count of expiries "
                                    "in a row across re-arms")
    ap.add_argument("--every", type=float, default=60, help="seconds between rounds")
    ap.add_argument("--stall", type=float, default=1800, help="seconds without log growth (nor a change under --alive, nor CPU under --pid) that make a STALL")
    ap.add_argument("--for", dest="duration", type=float, default=1740, help="seconds before EXPIRED (exit 1), to be re-armed")
    ap.add_argument("--check", action="store_true", help="dry run over the whole logs, then exit")
    a = ap.parse_args()
    if a.state and not os.path.isdir(os.path.dirname(os.path.abspath(a.state))):
        ap.error(f"--state {a.state}: its directory does not exist; put it where it exists now (the launch directory), "
                 "not in a directory the job will make")
    anyof = lambda rx: "|".join(f"(?:{r})" for r in rx)   # repeated --match / --ignore: a line passes if any of them matches
    pattern = re.compile(f"{anyof(a.match)}|{ALERT}" if a.match else ALERT)
    ignore = re.compile(anyof(a.ignore)) if a.ignore else None

    def wanted(path, ln):
        return bool(pattern.search(ln)) and not ignored(ignore, path, ln, offsets[path])

    if a.check:
        check(a, pattern, ignore)
        return

    state = {}
    if a.state and os.path.exists(a.state):
        with open(a.state) as f:
            state = json.load(f)
    resumed = bool(state)
    host = socket.gethostname()
    pid_host = state.get("host", host)   # None: a relay wrote the --state first and its host had no such --pid
    gone = [p for p in a.pid if not alive(p)]
    if a.pid and os.environ.get("WATCH_RELAY") == "1" and (a.log or a.alive) \
            and (pid_host != host or (gone and not resumed)):
        print(f"PID_IGNORED: {' '.join(map(str, a.pid))} not on {host}, where the relay runs: watching by --log and "
              "--alive, so the job's end shows in --done and STALL only", flush=True)   # not emit: nothing to act on
        a.pid, gone = [], []
        pid_host = pid_host if resumed else None
    elif a.pid and pid_host not in (host, None):   # e.g. another host's session resuming a --state
        emit(f"NO_PID: --state was written on {pid_host}, this is {host}; --pid sees only this host's "
             "processes, so to watch from here drop --pid and give --alive")
        sys.exit(2)
    else:
        pid_host = host
    if gone and not resumed:  # a job on another host is a pid this host does not have: say so, not EXITED
        emit(f"NO_PID: {' '.join(map(str, gone))} not running on {host} at start; "
             "--pid sees only this host's processes, so for a job on another host drop --pid and give --alive")
        sys.exit(2)
    offsets = state.get("offsets", {})
    seen = dict.fromkeys(state.get("seen", []))
    stalled = bool(state.get("stalled"))
    unread_told = bool(state.get("unread_told"))
    expiries = state.get("expiries", 0)
    start = time.time()
    cpu_at, cpu_used = state.get("cpu") or (start, None)
    cpu_moved = state.get("cpu_moved", start)   # a new watch gives the processes --stall seconds
    if not resumed:
        offsets = {p: size_of(p) or 0 for g in a.log for p in files_of(g)}
        if a.state:
            check_on_arm(a, pattern, ignore)
    new_lines, latest = 0, ""

    def save():
        if a.state:
            tmp = a.state + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"offsets": offsets, "seen": list(seen)[-SEEN_MAX:], "stalled": ["job"] * stalled,
                           "cpu": [cpu_at, cpu_used], "cpu_moved": cpu_moved, "unread_told": unread_told,
                           "expiries": expiries, "host": pid_host}, f)
            os.replace(tmp, a.state)

    while True:
        printed, held, held_files = 0, 0, set()
        for path in sorted({p for g in a.log for p in files_of(g)}):
            size = size_of(path)
            if size is None:
                continue
            off = offsets.get(path, 0)
            if size < off:
                off = 0
            if size == off:
                offsets[path] = off
                continue
            with open(path, "rb") as f:
                f.seek(off)
                chunk = f.read(size - off)
            complete = chunk.rfind(b"\n") + 1
            offsets[path] = off + complete
            lines = [ln.strip() for ln in chunk[:complete].decode(errors="replace").splitlines()]
            if not lines:
                continue
            new_lines += len(lines)
            latest = f"{path}: {lines[-1][:200]}"
            hits = [ln for ln in dict.fromkeys(lines) if wanted(path, ln) and f"{path}\t{ln}" not in seen]
            for ln in hits:
                seen[f"{path}\t{ln}"] = None
            for i, ln in enumerate(hits):
                if i < PER_FILE and printed < ROUND_MAX:
                    emit(f"{path}: {ln[:300]}")
                    printed += 1
                else:
                    held += 1
                    held_files.add(path)
        if held:
            emit(f"(+{held} more lines in {len(held_files)} files)")
        unread = [] if unread_told else unread_logs(a)
        if unread:
            emit(f"NOT IN --log: {len(unread)} .log files under --alive are not read for failures, e.g. "
                 + ", ".join(unread[:3]) + "; add a --log glob for them, --check, and re-arm with the same --state")
            unread_told = True
        now = time.time()
        signs = {"log": newest_mtime(p for g in a.log for p in files_of(g)),
                 "alive": newest_mtime(p for g in a.alive for p in glob.glob(g, recursive=True))}
        if a.pid:
            used = tree_cpu(a.pid)
            if used is not None and cpu_used is not None and now > cpu_at:
                # less CPU than before means a process of the tree exited: that is movement too
                if used < cpu_used or used - cpu_used >= CPU_BUSY * (now - cpu_at):
                    cpu_moved = now
            cpu_at, cpu_used = now, used
            signs["cpu"] = cpu_moved
        moved = max((t for t in signs.values() if t is not None), default=None)
        if moved is not None and now - moved > a.stall:
            if not stalled:
                quiet = ["no --log file grew"] + ["nothing under --alive changed"] * bool(a.alive) \
                    + [f"the --pid processes used under {CPU_BUSY:.0%} of a core"] * bool(a.pid)
                emit(f"STALL: no sign of life for {(now - moved) / 60:.0f} min: {', '.join(quiet)}")
                stalled = True
        elif moved is not None:
            stalled = False
        if EMITTED[0]:
            expiries = 0
        save()
        if a.done and subprocess.run(["bash", "-c", a.done], capture_output=True).returncode == 0:
            emit(f"DONE: {a.done}")
            expiries = 0
            save()
            sys.exit(0)
        if a.pid and not any(alive(p) for p in a.pid):
            emit(f"EXITED: pid {' '.join(map(str, a.pid))} gone" + (", --done not met" if a.done else "")
                 + f"; last: {latest}")
            expiries = 0
            save()
            sys.exit(2)
        if now - start > a.duration:
            life = "none seen" if moved is None else f"{max(now - moved, 0) / 60:.0f} min ago"
            head = f"EXPIRED after {(now - start) / 60:.0f} min (+{new_lines} log lines, last sign of life {life})"
            if a.state:
                expiries += 1
                save()
            if expiries >= 2:
                emit(f"{head}, {expiries} in a row on this --state with nothing printed between: hand the wait "
                     "off per orchestrate's references/handoff.md on this wake instead of re-arming, "
                     "unless that page keeps it with you; no reading of products, no progress report")
            else:
                emit(f"{head}: nothing to act on in this line, re-arm the same command"
                     + (" with the same --state" if a.state else "") + "; no reading of products, no progress report")
            sys.exit(1)
        time.sleep(a.every)


if __name__ == "__main__":
    main()
