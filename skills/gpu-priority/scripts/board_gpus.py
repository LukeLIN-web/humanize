"""One table of every GPU on every board host: who is on each card (board card
name, else project and command), the gpu_wait claims, and who is still queued
for a card. Reads the `gpus` rows of the board's /api/windows (claude-board
core/gpus.py), the same data the board's GPUs panel draws.

    python3 board_gpus.py [host ...] [--brief]

A host argument keeps the hosts whose name contains it or is contained in it
(the board may shorten a host's name); one that matches no board host is an
error, naming the hosts the board has. --brief leaves out the per-card rows:
only the host headers and the MEM, CLAIM, WAIT and FREE lines. MEM is the
host's memory now, in GiB, from the log gpu_decide.py signs by (gpu_queue.py's
MEMORY_LOG); "not read" when it has no row from the last three minutes.
"""
import argparse
import functools
import json
import os
import re
import socket
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../todo-dispatch/scripts"))
import dispatch  # noqa: E402  the board client todo-dispatch already uses
import gpu_queue  # noqa: E402

PROJECT = re.compile(dispatch.FLEET.get("gpu", {}).get("project_regex") or r"/workspace/([\w.-]+)|/tmp/([\w.-]+)")


@functools.cache
def host_of(ip: str) -> str:
    """The machine an ssh came from; an address with no name is left as is
    (on this fleet that is someone outside the cluster)."""
    try:
        return socket.gethostbyaddr(ip)[0]
    except OSError:
        return ip


def label(p: dict, names: dict[str, str], age: bool = True) -> str:
    if p["pid"] is None:
        return "(another container)"
    if p.get("gpu_request"):
        who = p["gpu_request"]
    elif p.get("card"):
        who = names.get(p["card"], p["card"])
    else:
        m = PROJECT.search(p["cwd"] + " " + p["cmd"])
        who = next((g for g in m.groups() if g), "?") if m else "?"
    argv = p["cmd"].split(" <- ")[-1].split()
    if "serve" in argv:  # a model server: the model and port say whose it is
        k = argv.index("serve")
        port = argv[argv.index("--port") + 1] if "--port" in argv[:-1] else "?"
        what = f'serve {os.path.basename(argv[k + 1].rstrip("/")) if k + 1 < len(argv) else "?"} :{port}'
    else:
        i = next((k for k, a in enumerate(argv) if a.endswith((".py", ".sh"))), 0)
        what = " ".join(argv[i:i + 3])
    when = f'{(time.time() - p["started_at"]) / 60:.0f}m' if p.get("started_at") else "?"
    via = f' ssh<{host_of(p["ssh_from"])}' if p.get("ssh_from") else ""
    return f'{who:<18} {what[-64:]:<64} {when if age else ""}{via}'


def memory(host: str) -> str:
    """The host's last row in the log gpu_queue.room reads: free and available memory, PSI, each node's free."""
    home = dispatch.FLEET.get("dispatch", {}).get("homes", "").replace("<NN>", host)
    try:
        with open(os.path.join(home, time.strftime(gpu_queue.MEMORY_LOG, time.gmtime())), "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 65536))
            row = json.loads(f.read().splitlines()[-1])
        if time.time() - row["t"] > gpu_queue.MEMORY_LOG_S:
            return "not read"
    except (OSError, ValueError, IndexError):
        return "not read"
    gib = lambda kb: f"{kb / 2**20:.0f}"
    return (f'free {gib(row["mem"]["MemFree"])}, available {gib(row["mem"]["MemAvailable"])}, PSI full {row["psi"]["full_avg10"]}, '
            f'free by node {" ".join(k + ":" + gib(n["free_kB"]) for k, n in row["nodes"].items())}')


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("hosts", nargs="*", help="only the hosts whose name contains one of these")
    ap.add_argument("--brief", action="store_true", help="no per-card rows")
    args = ap.parse_args()
    snap = dispatch.call("GET", "/api/windows")
    names = {w["key"]: w.get("name") or w["key"] for w in snap["windows"]}
    known = [h["host"] for h in snap.get("gpus", [])]
    missing = [a for a in args.hosts if not any(a in h or h in a for h in known)]
    if missing:  # a host spelled as the board does not spell it would print nothing
        sys.exit(f'no board host matches {" ".join(missing)}; board hosts: {" ".join(known)}')
    free: dict[str, list[int]] = {}
    for h in snap.get("gpus", []):
        if args.hosts and not any(a in h["host"] or h["host"] in a for a in args.hosts):
            continue
        print(f'== {h["host"]}{"  STALE" if h["stale"] else ""}\n  MEM {memory(h["host"])}')
        for c in [] if args.brief else h["cards"]:
            used = f'{c["used_mb"] / 1024:5.1f}/{c["total_mb"] / 1024:.0f}G' if c["total_mb"] else "  N/A"
            util = c["util"] if c["util"] is not None else "-"
            for k, p in enumerate(c["procs"] or [None]):
                head = f'  {c["index"]} {used} {util:>3}%' if k == 0 else " " * 20
                print(f'{head}  {label(p, names) if p else "-- free --"}')
        # CUDA ordinals, which differ from the nvidia-smi index above on a box
        # with a card CUDA can't see, so claims are listed by holder; one line
        # per kind of job, a card it holds k slots of repeated k times
        claims: dict[str, list[int]] = {}
        for cl in h["claims"]:
            claims.setdefault(label(cl, names, age=False), []).extend(cl["cuda"])
        for who, ords in claims.items():
            print(f'  CLAIM cuda {",".join(map(str, sorted(ords)))}  {who}')
        waits: dict[str, int] = {}
        for w in gpu_queue.waiters(h):
            m = re.search(r"--need-gb\s+(\S+)", w["cmd"])
            total, claimed = gpu_queue.claim_progress(h, w)
            progress = f" ({claimed}/{total} claimed, {total - claimed} more)" if claimed else ""
            key = f'need {m.group(1) if m else "?"}G x{total}{progress}  {label(w, names, age=False)}'
            waits[key] = waits.get(key, 0) + 1
        for key, k in waits.items():
            print(f'  WAIT {k} job{"s" if k > 1 else ""} {key}')
        if not h["stale"]:
            free[h["host"]] = free_cards(h)
    # the free cards in one line: what a launch or a dispatch goes by, read at
    # that moment, never copied from an earlier note of whose cards they are
    print("FREE (no job, no claim)  " + (" | ".join(
        f'{host}: {",".join(map(str, idx))}' for host, idx in free.items() if idx) or "none"))


# the MPS daemons sit on every card of a box that runs MPS; they are not a job
MPS = {"nvidia-cuda-mps-control", "nvidia-cuda-mps-server"}


def visible_cards(h: dict) -> list[dict]:
    """The cards CUDA can see, in its order: a card's place here is the ordinal claims and requests name."""
    return [c for c in h["cards"] if not any(p["pid"] is None for p in c["procs"] or [])]


def free_ordinals(h: dict) -> list[int]:
    """CUDA ordinals of the cards with no job and no gpu_wait claim."""
    claimed = {i for cl in h["claims"] for i in cl["cuda"]}
    return [i for i, c in enumerate(visible_cards(h)) if i not in claimed and all(
        os.path.basename((p["cmd"].split(" <- ")[-1].split() or [""])[0]) in MPS for p in c["procs"] or [])]


def free_cards(h: dict) -> list[int]:
    """Those cards by their nvidia-smi index."""
    cards = visible_cards(h)
    return [cards[i]["index"] for i in free_ordinals(h)]


if __name__ == "__main__":
    main()
