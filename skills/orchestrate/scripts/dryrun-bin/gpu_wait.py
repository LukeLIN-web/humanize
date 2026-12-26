#!/usr/bin/env python3
"""Dry-run stand-in for claude-board's gpu_wait.py: the same options, messages and exit codes, no GPU
looked at. Started through `dryrun-bin/run`, which says what each DRY_ variable does.

Cards come from DRY_CARDS. A card is claimed by a lock that the job inherits from fd 10 up, as from the
real one, so jobs started side by side get different cards and a card is free again once its job is gone.
When DRY_CARDS cannot satisfy the request at all, it times out at once instead of after --timeout-min.
With --hold the card is held again once the job is gone, and the launch log gets that line after the job's
own last one, as from the real one.
"""
import argparse
import fcntl
import os
import subprocess
import sys
import time
from datetime import datetime

DIR = os.environ.get("DRY_DIR") or ("--help" in sys.argv and ".") or sys.exit("dryrun-bin: DRY_DIR is not set; start the launch through dryrun-bin/run")
CARDS = [int(c) for c in os.environ.get("DRY_CARDS", "100,101,102,103,104,105,106,107").split(",") if c]
CLAIM_FD = 10
HELD_AGAIN = """import os, sys, time
while os.path.exists("/proc/" + sys.argv[1]):
    time.sleep(0.2)
time.sleep(0.5)
for card in sys.argv[2].split(","):
    print(f"[gpu_hold] {time.strftime('%H:%M:%S')} GPU {card}: holding 97.5 GiB", flush=True)"""


def trace(*words):
    with open(os.path.join(DIR, "trace"), "a") as f:
        f.write(" ".join(map(str, words)) + "\n")


def say(msg, file=None):
    now = datetime.now().astimezone().isoformat(sep=" ", timespec="seconds")
    print(f"[gpu_wait {now}]\n{msg}", file=file, flush=True)


def cuda_uuids():
    return {c: f"GPU-00000000-0000-0000-0000-{c:012d}" for c in CARDS}


def visible_uuids():
    pin = os.environ.get("CUDA_VISIBLE_DEVICES")
    return list(cuda_uuids().values()) if pin is None else \
        [e if e.startswith("GPU-") else cuda_uuids()[int(e)] for e in pin.split(",") if e]


def claim(card, slots=1):
    """An fd that holds one of the card's slots, or None when all are held."""
    os.makedirs(os.path.join(DIR, "locks"), exist_ok=True)
    for s in range(slots):
        fd = os.open(os.path.join(DIR, "locks", f"card{card}.{s}"), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            os.close(fd)
    return None


def claimed(card):
    fd = claim(card)
    if fd is not None:
        os.close(fd)
    return fd is None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--need-gb", type=float, default=60.0)
    ap.add_argument("--num-gpus", type=int, default=1)
    ap.add_argument("--slots", type=int, default=1)
    ap.add_argument("--interval-min", type=float, default=20.0)
    ap.add_argument("--timeout-min", type=float, default=1440.0)
    ap.add_argument("--stall-alert-min", type=float, default=60.0)
    ap.add_argument("--exclude", default="")
    ap.add_argument("--ahead", action="store_true")
    ap.add_argument("--race", metavar="DIR")
    ap.add_argument("--hold", action="store_true")
    ap.add_argument("--fill-headroom-mb", type=int)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        ap.error("no command given after --")
    options = sys.argv[1:sys.argv.index("--") if "--" in sys.argv else -len(cmd)]
    out = {int(x) for x in a.exclude.split(",") if x.strip()}
    cards = [c for c in CARDS if c not in out]
    deadline = time.monotonic() + (a.timeout_min * 60 if len(cards) >= a.num_gpus else 0)
    won = a.race and os.path.join(a.race, "won")

    def lost():
        trace("gpu_wait", *options, "-> race lost")
        say(f"[gpu_wait] another gpu_wait runs the job ({won}); not running it here", file=sys.stderr)
        sys.exit(3)

    while True:
        if won and os.path.exists(won):
            lost()
        taken = {}
        for c in cards:
            if len(taken) < a.num_gpus and (fd := claim(c, a.slots)) is not None:
                taken[c] = fd
        if len(taken) == a.num_gpus:
            break
        for fd in taken.values():
            os.close(fd)
        if time.monotonic() >= deadline:
            trace("gpu_wait", *options, "-> none")
            say(f"[gpu_wait] timed out after {a.timeout_min:g} min — no {a.num_gpus} free card(s)", file=sys.stderr)
            sys.exit(2)
        time.sleep(0.2)
    if won:
        os.makedirs(a.race, exist_ok=True)
        try:
            os.mkdir(won)
        except FileExistsError:
            lost()
        with open(os.path.join(won, "by"), "w") as f:
            f.write(f"{os.environ.get('DRY_HOST') or os.uname().nodename} pid {os.getpid()}")
    pin = ",".join(map(str, taken))
    trace("gpu_wait", *options, "->", pin)
    say(f"[gpu_wait] claimed + running on GPU {pin}")
    if a.hold:   # an orphan in its own session, without the claim's fds
        subprocess.run(["setsid", "-f", sys.executable, "-c", HELD_AGAIN, str(os.getpid()), pin], check=True)
    for i, fd in enumerate(taken.values()):
        os.dup2(fd, CLAIM_FD + i)
        os.set_inheritable(CLAIM_FD + i, True)
    os.execvpe(cmd[0], cmd, dict(os.environ, CUDA_VISIBLE_DEVICES=pin))


if __name__ == "__main__":
    main()
