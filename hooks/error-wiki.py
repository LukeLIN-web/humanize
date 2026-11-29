#!/usr/bin/env python3
"""PostToolUse / PostToolUseFailure (Bash): a tool result that matches a page in error-wiki/
gets that page appended as context, once per session per page. Never blocks."""
import json
import os
import pathlib
import re
import sys

WIKI = pathlib.Path(__file__).with_name("error-wiki")
SEEN = pathlib.Path(os.environ.get("XDG_CACHE_HOME", pathlib.Path.home() / ".cache")) / "humanize" / "error-wiki"


def pages():
    for p in sorted(WIKI.glob("*.md")):
        head, body = p.read_text().split("\n---\n", 1)
        match = re.search(r"^match: (.+)$", head, re.M).group(1)
        yield p.stem, re.compile(match, re.M), body.strip()


def main():
    d = json.load(sys.stdin)
    r = d.get("tool_response") or {}
    out = d.get("error") or f"{r.get('stdout', '')}\n{r.get('stderr', '')}"
    seen_file = SEEN / re.sub(r"[^\w-]", "_", d.get("session_id", "none"))
    seen = set(seen_file.read_text().split()) if seen_file.exists() else set()
    hits = [(name, body) for name, rx, body in pages() if name not in seen and rx.search(out)]
    if not hits:
        return
    SEEN.mkdir(parents=True, exist_ok=True)
    with seen_file.open("a") as f:
        f.writelines(name + "\n" for name, _ in hits)
    ctx = "\n\n".join(f"[error-wiki/{name}] {body}" for name, body in hits)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": d["hook_event_name"], "additionalContext": ctx}}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
