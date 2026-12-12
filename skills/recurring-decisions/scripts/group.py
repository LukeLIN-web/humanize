"""Group the classified question/answer pairs of a run by kind.

    python3 group.py <run>

Reads <run>/classified*.jsonl (references/classify-brief.md) and prints, per kind, largest first: how many answers,
how often the user took the model's advice (took/against/no advice), how many answers said the question should not
have come to them (repeat_signal), then each row that generalises to a rule: date, project, ★ for a repeat signal,
the rule, and the user's words.
"""
import glob
import json
import os
import sys
from collections import defaultdict


def signal(r: dict) -> bool:
    v = r.get("repeat_signal")
    return bool(v) and str(v).strip().lower() not in ("false", "none", "")


def main(run: str):
    rows = []
    for f in sorted(glob.glob(os.path.join(run, "classified*.jsonl"))):
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    by_kind = defaultdict(list)
    for r in rows:
        for k in str(r.get("kind", "?")).split("+"):
            by_kind[k.strip()].append(r)
    print(f"{len(rows)} classified answers")
    for kind, rs in sorted(by_kind.items(), key=lambda kv: -len(kv[1])):
        took = sum(r.get("took_advice") is True for r in rs)
        against = sum(r.get("took_advice") is False for r in rs)
        print(f"\n## {kind}: {len(rs)} answers, advice taken {took} / against {against} / none {len(rs) - took - against},"
              f" repeat signal {sum(signal(r) for r in rs)}")
        for r in sorted(rs, key=lambda r: r.get("ts", "")):
            if r.get("rule"):
                star = "★" if signal(r) else " "
                print(f"  {r.get('ts', '')[:10]} {str(r.get('proj', ''))[-16:]:16} {star}{r['rule'][:80]}"
                      f"  || {str(r.get('answer', ''))[:70]}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
