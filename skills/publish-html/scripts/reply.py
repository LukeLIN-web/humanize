"""Print the final reply of a Claude Code session, read from its transcript, once its turn is over.

    python3 reply.py TRANSCRIPT

Exit 0: the reply is on stdout. Exit 3: the turn, or a background command it waits for, is still running. Exit 1, reason
on stderr: the API ended the turn (out of quota, logged out). Claude Code then writes the reason itself, as an assistant
message whose model is <synthetic>, and does nothing more.
"""
import json
import re
import sys

reply, over, dead, running = "", False, False, set()
with open(sys.argv[1], encoding="utf-8", errors="replace") as f:
    for line in f:
        try:
            row = json.loads(line)
        except ValueError:  # the line being written
            continue
        kind = row.get("type")
        if row.get("subtype") == "turn_duration":
            over = True
        elif kind == "assistant":
            over = False
            dead = row["message"].get("model") == "<synthetic>"
            reply = "\n".join(c["text"] for c in row["message"]["content"] if c["type"] == "text") or reply
        elif kind in ("user", "attachment"):  # a background command's end arrives as either, and a new turn reports it
            over = over and kind == "attachment"
            result = row.get("toolUseResult")
            if isinstance(result, dict) and result.get("backgroundTaskId"):
                running.add(result["backgroundTaskId"])
            running -= set(re.findall(r"<task-id>(\w+)</task-id>", line))
if dead:
    sys.exit(f"没发完，claude 停在：{reply}\n额度用完的，名单里没有别的账号就等它重置再跑。")
if not over or running:
    sys.exit(3)
print(reply)
