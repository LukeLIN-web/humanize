"""What has grown since the last round, and what is installed where against what is used.

    python3 inventory.py growth <run dir | since YYYY-MM-DD> <repo> [<repo> ...]
      (a run dir stands for the time the last finished round before it took its diffs: the mtime of
       growth.tsv, else skills.tsv, in the latest earlier dated directory beside it that has a
       report.md; else that directory's date)
    python3 inventory.py installs <skills.tsv from `extract.py <dir> --list --days 30`>

growth: each skill whose SKILL.md or references/ has commits since <since>: the bytes of SKILL.md
and of the .md files under references/ at the last commit before <since> (the base) and now, the
commits since and how many of them name skill-trace in their subject, and the base, so
`git -C <repo> diff <base> -- skills/<name>/SKILL.md skills/<name>/references/` shows the sentences
added since. Largest growth (SKILL.md and references/ together) first.

installs: one row per skill a session can be offered: by a host's ~/.claude/skills (hosts from the
fleet config, as in extract.py), the cwd repo's .claude/skills, or this repo's skills (the plugin).
Columns: status (unused: no calls nor path reads and not turned off everywhere; off; used), calls and path reads in the skills.tsv window, description bytes (every session lists
the description), SKILL.md bytes, hosts whose ~/.claude/skills links it, where skillOverrides turns
it off (host names, `repo` for the cwd repo's .claude/settings*.json, `<host>:plugin-ignored` for a
`<plugin>:<name>` key, which does not hide a plugin skill: only its own `disable-model-invocation: true`
does), whether the cwd repo links
it, and its real path. Skills with no use that are not turned off everywhere come first.
"""
import json
import os
import re
import subprocess
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import extract  # noqa: E402  (same directory; homes() and the fleet config live there)


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True).stdout.strip()


def refs_bytes(repo, rev, rel):
    """Bytes of the .md files under `rel`: at commit `rev`, or in the working tree when `rev` is None."""
    if rev is None:
        return sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(os.path.join(repo, rel))
                   for f in fs if f.endswith(".md"))
    lines = git(repo, "ls-tree", "-r", "-l", rev, "--", rel).splitlines() if rev else []
    return sum(int(meta.split()[3]) for meta, path in (x.split("\t", 1) for x in lines) if path.endswith(".md"))


def growth(since, repos):
    rows = []
    for repo in repos:
        base = git(repo, "rev-list", "-1", f"--before={since}", "HEAD")
        for name in sorted(os.listdir(os.path.join(repo, "skills"))):
            rel, refs = f"skills/{name}/SKILL.md", f"skills/{name}/references"
            if not os.path.isfile(os.path.join(repo, rel)):
                continue
            subjects = git(repo, "log", f"--since={since}", "--format=%s", "--", rel, refs).splitlines()
            if not subjects:
                continue
            old = git(repo, "cat-file", "-s", f"{base}:{rel}") if base else ""
            old = int(old) if old.isdigit() else 0
            now = os.path.getsize(os.path.join(repo, rel))
            refs_old, refs_now = refs_bytes(repo, base, refs), refs_bytes(repo, None, refs)
            rows.append((now + refs_now - old - refs_old, name, old, now, refs_old, refs_now, len(subjects),
                         sum("skill-trace" in s for s in subjects), repo, base[:9] or "-"))
    print("delta\tskill\tskill_md_then\tskill_md_now\trefs_then\trefs_now\tcommits\tskill_trace_commits\trepo\tbase")
    for r in sorted(rows, reverse=True):
        print("\t".join(f"{x:+d}" if i == 0 else str(x) for i, x in enumerate(r)))


def description_bytes(skill_md):
    text = open(skill_md, encoding="utf-8").read()
    m = re.match(r"---\n(.*?)\n---", text, re.S)
    if not m:
        return 0
    try:
        desc = (yaml.safe_load(m.group(1)) or {}).get("description") or ""
    except yaml.YAMLError:
        d = re.search(r"^description:\s*(.*?)(?=^[\w-]+:|\Z)", m.group(1), re.S | re.M)
        desc = d.group(1).strip() if d else ""
    return len(str(desc).encode())


def settings(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def turned_off(st, where, off):
    """skillOverrides "off" on `<name>` turns off the skill a home or repo links. A `<plugin>:<name>` key
    is listed as `<where>:plugin-ignored`: plugin skills are not affected by skillOverrides."""
    for k, v in (st.get("skillOverrides") or {}).items():
        if v == "off":
            off.setdefault(k.split(":")[-1], set()).add(where + (":plugin-ignored" if ":" in k else ""))


def model_hidden(skill_md):
    """A plugin skill leaves the model's listing only through `disable-model-invocation: true`."""
    m = re.match(r"---\n(.*?)\n---", open(skill_md, encoding="utf-8").read(), re.S)
    return bool(m and re.search(r"^disable-model-invocation:\s*true\s*$", m.group(1), re.M))


def installs(tsv):
    used = {}
    with open(tsv, encoding="utf-8") as f:
        for line in f:
            p = line.rstrip("\n").split("\t")
            if line.startswith("#") or len(p) < 7 or not p[1].isdigit():
                continue
            used[p[5]] = (int(p[1]), int(p[2]))
    skills = {}  # name -> {"hosts": set, "repo": bool, "plugin": bool, "path": str}

    def add(name, skill_md, **flag):
        s = skills.setdefault(name, {"hosts": set(), "repo": False, "plugin": False, "path": os.path.realpath(skill_md)})
        for k, v in flag.items():
            s["hosts"].add(v) if k == "host" else s.__setitem__(k, v)

    hosts, off, seen, plugin_hosts = [], {}, set(), set()
    for h in extract.homes():
        try:  # one home reached twice (here and over NFS) has one inode on two devices
            ino = os.stat(os.path.join(h, ".claude")).st_ino
        except OSError:
            continue
        if ino in seen:
            continue
        seen.add(ino)
        host = os.path.basename(h.rstrip("/")) if h != os.path.expanduser("~") else "here"
        hosts.append((host, h))
        d = os.path.join(h, ".claude", "skills")
        for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if os.path.isfile(os.path.join(d, name, "SKILL.md")):
                add(name, os.path.join(d, name, "SKILL.md"), host=host)
        st = settings(os.path.join(h, ".claude", "settings.json"))
        turned_off(st, host, off)
        if any(k.startswith("humanize@") and v for k, v in (st.get("enabledPlugins") or {}).items()):
            plugin_hosts.add(host)
    top = git(".", "rev-parse", "--show-toplevel")
    if top:
        d = os.path.join(top, ".claude", "skills")
        for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if os.path.isfile(os.path.join(d, name, "SKILL.md")):
                add(name, os.path.join(d, name, "SKILL.md"), repo=True)
        for f in ("settings.json", "settings.local.json"):
            turned_off(settings(os.path.join(top, ".claude", f)), "repo", off)
    plugin = os.path.dirname(os.path.dirname(HERE))
    for name in sorted(os.listdir(plugin)):
        if os.path.isfile(os.path.join(plugin, name, "SKILL.md")):
            add(name, os.path.join(plugin, name, "SKILL.md"), plugin=True)

    rows = []
    for name, s in skills.items():
        calls, reads = used.get(name, (0, 0))
        o = off.get(name, set())
        all_hosts = {h for h, _ in hosts}
        everywhere = "repo" in o or ((s["hosts"] | (all_hosts if s["repo"] else set())) <= o
                                     and (not s["plugin"] or not plugin_hosts or model_hidden(s["path"])))
        status = "off" if everywhere else "unused" if calls + reads == 0 else "used"
        rows.append(("unused off used".split().index(status), calls + reads, name, status, calls, reads,
                     description_bytes(s["path"]), os.path.getsize(s["path"]), ",".join(sorted(s["hosts"])) or "-",
                     ",".join(sorted(o)) or "-", "y" if s["repo"] else "-", "y" if s["plugin"] else "-", s["path"]))
    print("# hosts read: " + " ".join(f"{h}={p}" for h, p in hosts))
    print("skill\tstatus\tcalls\tpath_reads\tdesc_bytes\tbytes\tlinked_on_hosts\toff_in\tcwd_repo_link\tplugin\tpath")
    for r in sorted(rows, key=lambda r: (r[0], r[1], -r[5])):
        print("\t".join(str(x) for x in r[2:]))


def since_of(arg):
    """A date means its midnight. A run dir means the time the last finished round beside it took its
    diffs (mtime of its growth.tsv, else skills.tsv), so commits that round already reviewed are not
    counted again; with neither file it falls back to its date. A round without report.md was cut off
    and reviewed little, so its commits still count."""
    if not os.path.isdir(arg):
        return f"{arg} 00:00"
    run = os.path.abspath(arg)
    name, parent = os.path.basename(run), os.path.dirname(run)
    before = sorted(d for d in os.listdir(parent) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) and d < name
                    and os.path.isfile(os.path.join(parent, d, "report.md")))
    if not before:
        sys.exit(f"growth: no earlier round with a report.md beside {run}; give the date instead")
    for f in ("growth.tsv", "skills.tsv"):
        path = os.path.join(parent, before[-1], f)
        if os.path.isfile(path):
            return f"@{int(os.path.getmtime(path))}"
    return f"{before[-1]} 00:00"


def main():
    a = sys.argv[1:]
    if a[:1] == ["growth"] and len(a) >= 3:
        return growth(since_of(a[1]), a[2:])
    if a[:1] == ["installs"] and len(a) == 2:
        return installs(a[1])
    sys.exit(__doc__)


if __name__ == "__main__":
    main()
