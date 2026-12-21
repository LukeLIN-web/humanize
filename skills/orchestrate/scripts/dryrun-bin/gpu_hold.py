#!/usr/bin/env python3
"""Dry-run stand-in for claude-board's gpu_hold.py: `use <card> -- <cmd>` records the call, then becomes
<cmd>. A card that no gpu_wait claim holds is refused: on a real box nothing would guard it."""
import os
import sys

from gpu_wait import claimed, trace

if len(sys.argv) < 5 or sys.argv[1] != "use" or sys.argv[3] != "--":
    sys.exit("usage: gpu_hold.py use <card> -- <cmd> [args...]")
card, cmd = int(sys.argv[2]), sys.argv[4:]
if not claimed(card):
    trace("gpu_hold use", card, "REFUSED, not claimed --", *cmd)
    sys.exit(f"[gpu_hold] card {card} is not claimed by any gpu_wait of this dry run")
trace("gpu_hold use", card, "--", *cmd)
os.execvp(cmd[0], cmd)
