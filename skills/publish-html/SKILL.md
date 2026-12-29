---
name: publish-html
description: 把项目里改过的 HTML 页发回各自的 Artifact URL——发一下 / 发布 / publish / 推到 artifact。项目的 docs/html/publish.json 登记过的页（或生成它们的脚本）改完以后，不等 user 说就跑一遍。
argument-hint: "[可选：点名的页]"
---

# 发一下

改完先提交再跑，不等 user 说（user 2026-10-26）：`publish.py` 只发 HEAD 里的内容，工作区里没提交的改动不带。

页面 → Artifact URL、每页一起发的文件、标题前缀、扫描用的正则、哪些账号能发，都写在项目的 `docs/html/publish.json`。哪页归哪个账号、哪个账号能发只看它，memory 和别的文档不另记一份（user 2026-12-08）。发布时 `publish.py` 列出的每一项就是全部输入：不读 `publish.json` 和脚本源码；`problems` 不空才读项目的 `docs/html/CLAUDE.md`（页面写法）。

从没发过的页不发（user 2026-12-08）：在这个账号上 `url` 还是 null 的页，`publish.py` 不列。user 点名要发某一张新页时，才用 `publish.py --new <页>` 把它列进来。

1. 在仓库根跑 `python3 <本 skill>/scripts/publish.py`：列出要发的页（JSON）；空列表就是都发过了，收尾；user 说的是「更新」某一页，就先照结果页改内容再来。每项的 `account` 是这台机器上 claude 登录的账号。账号不在 `allow_accounts` 里、名单里的账号又还有页要发时，它打出这些页和登着名单账号的主机、命令：照 `references/publish-from-another-host.md` 发。会话里没有 `mcp__claude-artifacts__*` 工具（Codex、`claude -p`）、账号在名单里：跑 `PUBLISH_HTML_MODEL=haiku bash <本 skill>/scripts/publish.sh`，它起一个交互式 claude 做第 2、3 步，打出第 4 步的回复，末尾是线上各页的版本和还没发的页：不另跑 `publish.py` 复核。
2. 每一项：
   - `problems` 不空：这页不发，报给 user，照 `docs/html/CLAUDE.md` 改页面或改生成它的脚本再重跑。
   - 读：`get_artifact`（`slug` 传 `url`）拿 `version`、`read`、`title`。`version` 等于这一项的 `last_version`，线上就是我们上次发的，直接发，不再核；不等或 `last_version` 是 null，看 `list_files` 给的 `index.html` 的 sha256：和 `git show <提交>:<页> | sha256sum` 里最近某一版相同，也是我们发的，直接发；都不同才用 `read_file` 取下来 diff，把别人的改动并进来。报 not found 是这页不归这个账号：不发，报给 user。
   - 发：`batches` 里每一批调一次 `publish_files`：`files`、`remove` 照抄这一批，`slug` 传 `url`，`base_version` 第一批用上面的 `version`、后面用上一批返回的；`read` 是 owner 就不带 `shared_live`（带了会被拒），是别的值就带，是 public 再带 `artifact_title`。被 409 拒而 `version` 仍等于 `last_version`，是别的会话发过一版：`read_file` 读一遍 `index.html`，原样再发。
   - 先读 `references/multi-file-and-new-pages.md` 的几种：一页有附带文件，`capabilities` 不是 null，`--new` 的新页，`problems` 只有「引用的 X 本地没有」。
   - 发完：`python3 <本 skill>/scripts/publish.py <这一项的 mark> <最后一批返回的版本号>`。
3. 改了 `publish.json` 就提交它（commit 带 pathspec）。
4. 回复：每页一行，链接、旁边写 `account`（user 2026-11-06）和版本号；没发的页写原因。参数是调用方点名的页或一句说明，脚本列出的其余页照发；点名的页还没有 URL 时用 `--new` 列它。

`docs/html/.published.json` 是这份 checkout 的缓存，挂着它的机器共用；丢了，或要接入新项目，先读 `references/multi-file-and-new-pages.md`。
