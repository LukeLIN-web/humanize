#!/usr/bin/env python3
"""PostToolUse / PostToolUseFailure (Bash): point at the docs a tool call touches, one line each,
once per session per target; the model decides whether to read them. Never blocks.
- a skill script in the command (`<skills root>/<skill>/scripts/<name>`) -> the lines of that skill's
  SKILL.md and references/*.md that name it;
- a page in wiki/, or a file in the session's memory store (`memory/` beside its transcript), whose
  `command:` matches the command or whose `match:` matches the output -> that page. A memory file keeps
  its keys in its frontmatter, quoted or not, so the store stays the one place its lesson is written."""
import json
import os
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
WIKI = HERE / "wiki"
SEEN = pathlib.Path(os.environ.get("XDG_CACHE_HOME", pathlib.Path.home() / ".cache")) / "humanize" / "wiki-index"


def wiki_hits(cmd, out, transcript):
    pages = sorted(WIKI.glob("*.md"))
    if transcript:
        pages += sorted((pathlib.Path(transcript).parent / "memory").glob("*.md"))
    for p in pages:
        head = p.read_text().split("\n---\n", 1)[0]
        keys = {k: v.strip().strip("'\"") for k, v in re.findall(r"^\s*(match|command): (.+)$", head, re.M)}
        if ("command" in keys and re.search(keys["command"], cmd, re.M)) or (
            "match" in keys and re.search(keys["match"], out, re.M)
        ):
            yield f"{p.parent.name}/{p.stem}", f"这类情况见 {p}"


def skill_hits(cmd, cwd):
    roots = [pathlib.Path.home() / ".claude/skills", pathlib.Path(cwd) / ".claude/skills", HERE.parent / "skills"]
    for name in dict.fromkeys(re.findall(r"[\w-]+\.(?:py|sh)\b", cmd)):
        script = next((s for root in roots for s in root.glob(f"*/scripts/{name}")), None)
        if not script:
            continue
        skill = script.parent.parent
        refs = []
        for doc in [skill / "SKILL.md", *sorted((skill / "references").glob("*.md"))]:
            lines = [str(i) for i, l in enumerate(doc.read_text().splitlines(), 1) if name in l] if doc.exists() else []
            if lines:
                refs.append(f"{doc}:{','.join(lines[:8])}")
        if refs:
            yield name, f"{name} 的说明在 {'; '.join(refs)}"


def main():
    d = json.load(sys.stdin)
    cmd = d.get("tool_input", {}).get("command", "")
    r = d.get("tool_response") or {}
    out = d.get("error") or f"{r.get('stdout', '')}\n{r.get('stderr', '')}"
    seen_file = SEEN / re.sub(r"[^\w-]", "_", d.get("session_id", "none"))
    seen = set(seen_file.read_text().split("\n")) if seen_file.exists() else set()
    hits = [(k, line) for k, line in [*skill_hits(cmd, d.get("cwd", ".")), *wiki_hits(cmd, out, d.get("transcript_path"))] if k not in seen]
    if not hits:
        return
    SEEN.mkdir(parents=True, exist_ok=True)
    with seen_file.open("a") as f:
        f.writelines(k + "\n" for k, _ in hits)
    ctx = "\n".join(f"[wiki-index] {line}（要查再读）" for _, line in hits)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": d["hook_event_name"], "additionalContext": ctx}}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
