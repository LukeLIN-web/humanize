"""Plan the Artifact publishes of a repo's HTML pages: which pages changed since this checkout last published them,
which of their files to upload or remove, and which page rules a page breaks.

What is published is HEAD, never the working tree, where another session's uncommitted edits may sit: the files to
upload are written out of HEAD into a temp directory, and an item's paths point there.

The artifact tools exist only inside a Claude session, so this script does not publish: the publish-html skill runs it,
publishes each item, then records it with --mark. The pages and their URLs live in the repo's docs/html/publish.json;
what was published is a local cache next to it (.published.json, untracked), and losing it only makes the next run
publish unchanged pages again. Run from the repo root.

    python3 publish.py              # JSON list, one item per page to publish
    python3 publish.py --new PAGE   # the same, plus PAGE although it has no URL yet (only when the user names it)
    python3 publish.py --mark PAGE --commit C --version V   # after publishing: record what is now live, and print the
                                    # pages still to publish. An item's "mark" is this line up to V, the version id the
                                    # publish returned
    python3 publish.py --live [PAGE...]  # what is live now: each PAGE's URL and version, then the pages still to publish

A page whose URL is null was never published on that account. It is left out of the list: a page is first published
only when the user names it (user 2026-12-08: never-published pages are not published), and --new is how it is named.

An item's batches are publish_files calls: each one's files and remove go into the call as they are. The page itself is
index.html, the file its link opens, whatever its local name. last_version is the version id of our last publish (null
when it was not recorded): the live page still carrying it means nobody else has changed it since.

Each item carries, beside its url, the account the session publishes as (the login email before the @): a URL of
another account reads as "artifact not found", and the account name says whose page it is. allow_accounts and
accounts are keyed by that name, since what a host can publish to follows its login, which can change. A host whose
account is not in allow_accounts publishes nothing: the listing works out what the allowed accounts still have to
publish (the cache is per checkout, shared by every host that mounts it), prints [] when that is nothing, and
otherwise exits naming those pages and, from the fleet config, one command per host that is logged in to an allowed
account and trusts this repo: run here, it logs in there through the remote-tmux skill and runs publish.sh.

publish.json:
    {"title_prefix": "Proj_",                  # every page's <title> starts with it
     "leak": "node\\d+|/shared/|outputs/",      # regex a page read outside the lab must not match
     "allow_accounts": ["accountA", "accountB"], # the only claude.ai accounts that publish; omit to let any publish
     "accounts": {"accountB": {"docs/html/idea.html": "https://claude.ai/artifact/…"}},
                                                # an account that keeps its own copies: only these pages, to these URLs
     "pages": {"docs/html/idea.html": {"url": "https://claude.ai/artifact/…"},
               "code/vis/index.html": {"url": "…", "files": ["media/*.mp4"], "capabilities": {"downloads": true}},
               "docs/html/todo.html": {"url": "…", "public": false},
               "docs/html/new.html": {"url": null}}}
    files are globs relative to the page's directory; url null is a page not yet published there (see --new); capabilities is what
    the page declares through declare_capabilities (a publish leaves the live declaration as it is). An accounts copy
    takes its files from the page's entry in pages and is cached apart (page@account), so two accounts never mark each
    other done.
"""
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "skill-trace-review", "scripts"))
import extract  # noqa: E402

MANIFEST = os.path.join("docs", "html", "publish.json")
STATE = os.path.join("docs", "html", ".published.json")
TEXT = (".html", ".js", ".css", ".json", ".svg")
VERSIONS = "@versions"  # the cache key that holds page -> version id of our last publish
BATCH_BYTES = 60e6  # one publish carries at most 64 MB and 256 files
REMOTE = os.path.normpath(os.path.join(HERE, "..", "..", "remote-tmux", "scripts"))


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def sha(content):
    return hashlib.sha256(content).hexdigest()


def files_of(commit, page, globs):
    """published path -> its content in `commit`; the page itself under its own name, left out if not committed"""
    d = os.path.dirname(page)
    want = [page.split("/")] + [os.path.normpath(os.path.join(d, g)).split("/") for g in globs]
    out = {}
    for path in git("ls-tree", "-r", "-z", "--name-only", commit).decode().split("\0"):
        parts = path.split("/")
        if any(len(parts) == len(w) and all(map(fnmatch.fnmatchcase, parts, w)) for w in want):
            out[os.path.relpath(path, d)] = git("cat-file", "blob", f"{commit}:{path}")
    return out


def export(content, name):
    """a file outside the repo holding `content`; its directory is named by the content, so it never changes"""
    d = os.path.join(tempfile.gettempdir(), f"publish-html-{os.getuid()}", sha(content)[:16])
    path = os.path.join(d, name)
    if not os.path.exists(path):
        os.makedirs(d, mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=d, delete=False) as f:
            f.write(content)
        os.replace(f.name, path)
    return path


def problems(cfg, page, files, public):
    if os.path.basename(page) not in files:
        return ["页面还没提交：发的是 HEAD，先提交再发"]
    src = files[os.path.basename(page)].decode()
    out = []
    # the Artifact server takes only files that begin with a doctype; the charset in the file keeps a local open readable
    if not re.match(r"(?i)<!doctype html>", src):
        out.append("不以 <!DOCTYPE html> 开头：Artifact 服务器不收")
    if '<meta charset="utf-8">' not in src[:1024]:
        out.append('开头 1 KB 里没有 <meta charset="utf-8">')
    if f"<title>{cfg['title_prefix']}" not in src:
        out.append(f"<title> 不以 {cfg['title_prefix']} 开头")
    # an update keeps the artifact's other files, so a reference missing here is fine if the live page already has it
    out += [f"引用的 {ref} 本地没有：远端已有就照发，没有就别发" for ref in re.findall(r'\bsrc="([^":?#$]+)"', src)
            if ref not in files]
    if public:
        leak = re.compile(cfg["leak"])
        for pub, content in files.items():
            hits = sorted(set(leak.findall(content.decode()))) if pub.endswith(TEXT) else []
            if hits:
                out.append(f"{pub} 带机器名、本机路径或产物名：{', '.join(hits)}")
    return out


def batches(files):
    """split {published path: source, or None to remove it} into publish_files calls under the size and count limits"""
    out, size = [], 0
    for pub, path in files.items():
        n = os.path.getsize(path) if path else 0
        if not out or size + n > BATCH_BYTES or len(out[-1]["files"]) + len(out[-1]["remove"]) >= 250:
            out.append({"files": [], "remove": []})
            size = 0
        if path:
            out[-1]["files"].append({"as": pub, "path": path})
        else:
            out[-1]["remove"].append(pub)
        size += n
    return out


def load():
    return json.loads(read(STATE)) if os.path.exists(STATE) else {}


def login(home):
    """what claude under this home is: its claude.ai account, or None without a login, and the paths it trusts"""
    try:
        d = json.loads(read(os.path.join(home, ".claude.json")))
    except (OSError, ValueError):
        return None, []
    email = (d.get("oauthAccount") or {}).get("emailAddress")
    return (email.split("@")[0] if email else None,
            [p for p, v in d.get("projects", {}).items() if v.get("hasTrustDialogAccepted")])


def elsewhere(allow, args):
    """how to publish as one of the accounts in `allow`: a command per host logged in to one, else who each host is"""
    fleet = extract.fleet().get("dispatch", {})
    before, _, after = fleet.get("homes", "").partition("<NN>")
    publish = f"PUBLISH_HTML_MODEL=haiku bash {shlex.join([os.path.join(HERE, 'publish.sh'), *args])}"
    if not before:
        return f"换台登录这些账号的机器发：经 remote-tmux 登过去，在仓库根跑 {publish}"
    homes = {home.removeprefix(before).removesuffix(after): home for home in extract.homes()
             if home.startswith(before)}  # without this host's own ~, which has its path under `homes` too
    # a symlink or an NFS mount is another path to the same inode
    repo, me = (os.stat(os.path.expanduser(p)).st_ino for p in (".", "~"))
    # hosts are named alike: this one's name with its label in `homes` swapped for the other's
    here = next((host for host, home in homes.items() if os.stat(home).st_ino == me), None)
    name = subprocess.run(["hostname", "-s"], check=True, capture_output=True, text=True).stdout.strip()
    front, named, back = name.rpartition(here) if here else ("", "", "")
    commands, others = [], []
    for host, home in homes.items():
        who, trusted = login(home)
        paths = [p for p in trusted if os.path.isdir(p) and os.stat(p).st_ino == repo]
        if host in fleet.get("no_card_hosts", {}):
            others.append(f"{host} {who or '没登录'}（集群配置写了不在这台起 claude）")
        elif who not in allow:
            others.append(f"{host} {who or '没登录'}")
        elif not paths:
            others.append(f"{host} {who}（没信任过本仓库：先在那台的仓库根手动开一次 claude，接受提示）")
        else:
            to = front + host + back if named else host
            there = f"cd {shlex.quote(paths[0])} && git log -1 --format=%h && {publish}"
            commands.append(f"主机 {host}（账号 {who}）：\n"
                            f"K=<私有 socket>; S=publish-$$; R={shlex.quote(REMOTE)}; "
                            f'"$R/ropen.sh" "$K" "$S" {to} && "$R/rrun.sh" "$K" "$S" {to} 1900 {shlex.quote(there)}; '
                            f'e=$?; tmux -L "$K" kill-session -t "=$S"; (exit $e)')
    if commands:
        return "\n".join(["照下面的命令发，不等 user 说；几台任选一台，<私有 socket> 换成你用 remote-tmux 的那个，"
                          "整条用 run_in_background 发（都是 user 2026-12-08）：", *commands,
                          "约 20 秒，退出时打出那边的回复、线上各页的版本和还没发的页：转给 user，不另跑 publish.py 复核，"
                          "也不另写日志和等待循环。ssh 断了就再跑一遍，它只发还没发的。"])
    return "没有机器登着名单里的账号，这次不发，报给 user。各机登的账号：" + "、".join(others)


def target(cfg, who):
    """the pages account `who` publishes, with its URLs, and the suffix its cache entries carry"""
    own = cfg.get("accounts", {}).get(who)
    if own is not None:
        return {page: {**cfg["pages"][page], "url": url} for page, url in own.items()}, "@" + who
    return cfg["pages"], ""


def plan(cfg, pages, key, who, new=()):
    state, items, commit = load(), [], git("rev-parse", "HEAD").decode().strip()
    for page, p in pages.items():
        if p["url"] is None and page not in new:
            continue
        files = files_of(commit, page, p.get("files", []))
        was = state.get(page + key, {})
        name = os.path.basename(page)
        changed = {pub for pub, content in files.items() if was.get(pub) != sha(content)}
        removed = {pub: None for pub in was if pub not in files and pub != name}
        if name in files and not changed and not removed:
            continue
        upload = {"index.html" if pub == name else pub: export(files[pub], os.path.basename(pub))
                  for pub in sorted(files, key=lambda pub: (pub != name, pub)) if pub == name or pub in changed}
        items.append({"page": page, "url": p["url"], "account": who, "capabilities": p.get("capabilities"),
                      "last_version": state.get(VERSIONS, {}).get(page + key),
                      "batches": batches({**upload, **removed}) if name in files else [],
                      "problems": problems(cfg, page, files, p.get("public", True)),
                      "uncommitted": bool(git("status", "--porcelain", "--", page)),  # edits that this publish leaves out
                      "mark": f"--mark {shlex.quote(page)} --commit {commit[:12]} --version"})
    return items


def mark(pages, key, page, commit, version):
    state = load()
    state[page + key] = {pub: sha(content) for pub, content in files_of(commit, page, pages[page].get("files", [])).items()}
    state.setdefault(VERSIONS, {})[page + key] = version
    with open(STATE, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)


def live_report(pages, key, asked, left):
    """for a caller that did not publish itself: whether what is live is what HEAD holds"""
    versions = load().get(VERSIONS, {})
    head = git("rev-parse", "--short", "HEAD").decode().strip()
    out = [f"{page} {pages[page]['url']} 版本 {versions.get(page + key) or '没记'}，"
           + (f"HEAD（{head}）里还有没发的改动" if page in left else f"和 HEAD（{head}）一致") for page in asked if page in pages]
    return "\n".join([*out, "还没发的页：" + ("、".join(left) or f"无，登记过 URL 的页线上都和 HEAD（{head}）一致")])


if __name__ == "__main__":
    if not os.path.exists(MANIFEST):
        sys.exit(f"没有 {MANIFEST}：在仓库根跑；项目还没接入就照 publish-html 的 "
                 f"references/multi-file-and-new-pages.md 建它，格式见 {os.path.abspath(__file__)} 开头")
    cfg = json.loads(read(MANIFEST))
    who, _ = login(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~"))
    args = sys.argv[1:]
    marking = args[:1] == ["--mark"]
    live = {"--commit": "HEAD", "--version": None}
    for flag in live:
        if marking and flag in args:
            i = args.index(flag)
            live[flag], args[i:i + 2] = args[i + 1], []
    new = args[1:] if args[:1] == ["--new"] else []
    allow = cfg.get("allow_accounts")
    allowed = allow is None or who in allow
    accounts = [who] if allowed else allow
    unknown = [page for page in new if not any(page in target(cfg, a)[0] for a in accounts)]
    if unknown:
        sys.exit(f"{', '.join(unknown)} 不在要发的页里（publish.json 的 pages 或 accounts）：先登记再 --new")
    if allowed and marking:
        pages, key = target(cfg, who)
        for page in args[1:]:
            mark(pages, key, page, live["--commit"], live["--version"])
        args = ["--live"]
    items = [item for a in accounts for item in plan(cfg, *target(cfg, a), a, new)]
    if allowed and args[:1] == ["--live"]:
        print(live_report(*target(cfg, who), args[1:], [item["page"] for item in items]))
        sys.exit()
    if not allowed and (items or marking):
        waiting = "、".join(f"{item['page']}（{item['account']}）" for item in items)
        sys.exit(f"这台机器登录的 claude.ai 账号 {who} 不在 allow_accounts {allow} 里，不发。"
                 + (f"名单里的账号还有这些页要发：{waiting}。" if waiting else "") + elsewhere(allow, args if new else []))
    print(json.dumps(items, ensure_ascii=False, indent=1))
