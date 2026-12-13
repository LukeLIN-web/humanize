"""Plan the Artifact publishes of a repo's HTML pages: which pages changed since this checkout last published them,
which of their files to upload or remove, and which page rules a page breaks.

The Artifact tool exists only inside a Claude session, so this script does not publish: the publish-html skill runs it,
publishes each item, then records it with --mark. The pages and their URLs live in the repo's docs/html/publish.json;
what was published is a local cache next to it (.published.json, untracked), and losing it only makes the next run
publish unchanged pages again. Run from the repo root.

    python3 publish.py              # JSON list, one item per page to publish
    python3 publish.py --new PAGE   # the same, plus PAGE although it has no URL yet (only when the user names it)
    python3 publish.py --mark PAGE  # after publishing PAGE: record what is now live

A page whose URL is null was never published on that account. It is left out of the list: a page is first published
only when the user names it (user 2026-12-08: never-published pages are not published), and --new is how it is named.

Each item carries, beside its url, the account the session publishes as (the login email before the @): a URL of
another account reads as "artifact not found", and the account name says whose page it is. allow_accounts and
accounts are keyed by that name, since what a host can publish to follows its login, which can change. A host whose
account is not in allow_accounts publishes nothing: the listing works out what the allowed accounts still have to
publish (the cache is per checkout, shared by every host that mounts it), prints [] when that is nothing, and
otherwise exits naming those pages and the page that says how to publish from another host.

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
    files are globs relative to the page's directory; url null is a page not yet published there (see --new); capabilities is the page's
    runtime capability declaration, sent with every publish of it. An accounts copy takes its
    files from the page's entry in pages and is cached apart (page@account), so two accounts never mark each other done.
"""
import glob
import hashlib
import json
import os
import re
import sys

MANIFEST = os.path.join("docs", "html", "publish.json")
STATE = os.path.join("docs", "html", ".published.json")
TEXT = (".html", ".js", ".css", ".json", ".svg")
BATCH_BYTES = 60e6  # one publish carries at most 64 MB and 255 files
ELSEWHERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references",
                         "publish-from-another-host.md")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def files_of(page, globs):
    """published path -> source path; the page itself under its own name"""
    d = os.path.dirname(page)
    out = {os.path.basename(page): page}
    for g in globs:
        for p in sorted(glob.glob(os.path.join(d, g))):
            out[os.path.relpath(p, d)] = p
    return out


def problems(cfg, page, files, public):
    src = read(page)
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
        for pub, path in files.items():
            hits = sorted(set(leak.findall(read(path)))) if path.endswith(TEXT) else []
            if hits:
                out.append(f"{pub} 带机器名、本机路径或产物名：{', '.join(hits)}")
    return out


def batches(files):
    """split {published path: source or None} into publishes under the size and count limits"""
    out, cur, size = [], {}, 0
    for pub, path in files.items():
        n = os.path.getsize(path) if path else 0
        if cur and (size + n > BATCH_BYTES or len(cur) >= 250):
            out.append(cur)
            cur, size = {}, 0
        cur[pub] = path
        size += n
    return out + [cur]


def load():
    return json.loads(read(STATE)) if os.path.exists(STATE) else {}


def account():
    """the claude.ai account claude on this host is logged in as, or None when it has no claude.ai login"""
    path = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~"), ".claude.json")
    try:
        return json.loads(read(path))["oauthAccount"]["emailAddress"].split("@")[0]
    except (OSError, KeyError, TypeError):
        return None


def target(cfg, who):
    """the pages account `who` publishes, with its URLs, and the suffix its cache entries carry"""
    own = cfg.get("accounts", {}).get(who)
    if own is not None:
        return {page: {**cfg["pages"][page], "url": url} for page, url in own.items()}, "@" + who
    return cfg["pages"], ""


def plan(cfg, pages, key, who, new=()):
    state, items = load(), []
    for page, p in pages.items():
        if p["url"] is None and page not in new:
            continue
        files = files_of(page, p.get("files", []))
        was = state.get(page + key, {})
        now = {pub: sha(path) for pub, path in files.items()}
        name = os.path.basename(page)
        upload = {pub: os.path.abspath(files[pub]) for pub in now if pub != name and was.get(pub) != now[pub]}
        removed = {pub: None for pub in was if pub not in now}
        if was.get(name) == now[name] and not upload and not removed:
            continue
        items.append({"page": page, "url": p["url"], "account": who, "file_path": os.path.abspath(page),
                      "files": batches({**upload, **removed}), "capabilities": p.get("capabilities"),
                      "problems": problems(cfg, page, files, p.get("public", True))})
    return items


def mark(pages, key, page):
    state = load()
    state[page + key] = {pub: sha(path) for pub, path in files_of(page, pages[page].get("files", [])).items()}
    with open(STATE, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    if not os.path.exists(MANIFEST):
        sys.exit(f"没有 {MANIFEST}：在仓库根跑；项目还没接入就照 publish-html 的 SKILL.md 末段建它，格式见 {os.path.abspath(__file__)} 开头")
    cfg = json.loads(read(MANIFEST))
    who = account()
    allow = cfg.get("allow_accounts")
    if allow is not None and who not in allow:
        waiting = [f"{item['page']}（{a}）" for a in allow for item in plan(cfg, *target(cfg, a), a)]
        if not waiting and not sys.argv[1:]:
            print("[]")
            sys.exit(0)
        sys.exit(f"这台机器登录的 claude.ai 账号 {who} 不在 allow_accounts {allow} 里，不发。"
                 + (f"名单里的账号还有这些页要发：{'、'.join(waiting)}。" if waiting else "")
                 + f"换台登录这些账号的机器发，做法见 {ELSEWHERE}")
    pages, key = target(cfg, who)
    if sys.argv[1:2] == ["--mark"]:
        for page in sys.argv[2:]:
            mark(pages, key, page)
    else:
        new = sys.argv[2:] if sys.argv[1:2] == ["--new"] else ()
        unknown = [page for page in new if page not in pages]
        if unknown:
            sys.exit(f"{', '.join(unknown)} 不在这个账号要发的页里（publish.json 的 pages 或 accounts）：先登记再 --new")
        print(json.dumps(plan(cfg, pages, key, who, new), ensure_ascii=False, indent=1))
