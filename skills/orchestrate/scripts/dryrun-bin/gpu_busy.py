#!/usr/bin/env python3
"""Dry-run stand-in for claude-board's gpu_busy.py, which most launches start gpu_wait under:
`register <name> [options] -- <cmd>` records the call and becomes <cmd>; `ahead` says nobody is;
`cards [--exclude ...]` prints the free cards, then all of them."""
import os
import sys

from gpu_wait import CARDS, claimed, trace

what, rest = sys.argv[1] if len(sys.argv) > 1 else "", sys.argv[2:]
if what == "register" and "--" in rest:
    cut = rest.index("--")
    trace("gpu_busy register", *rest[:cut])
    os.execvp(rest[cut + 1], rest[cut + 1:])
elif what == "cards":
    out = rest[rest.index("--exclude") + 1].split(",") if "--exclude" in rest else []
    own = os.environ.get("CUDA_VISIBLE_DEVICES", "").split(",")
    free = [str(c) for c in CARDS if str(c) not in out and (str(c) in own or not claimed(c))]
    print(",".join(free) or "-", ",".join(map(str, CARDS)))
elif what not in ("ahead", "claimed"):
    sys.exit("usage: gpu_busy.py register <name> -- <cmd> | ahead | cards [--exclude <cards>]")
