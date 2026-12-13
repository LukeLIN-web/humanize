---
name: publish-html
description: 把项目里改过的 HTML 页发回各自的 Artifact URL——发一下 / 发布 / publish / 推到 artifact。项目的 docs/html/publish.json 登记过的页（或生成它们的脚本）改完以后，不等 user 说就跑一遍。
argument-hint: "[可选：点名的页；scripts/publish.sh 传的是要新建的 .md 报告路径]"
---

# 发一下

改完就跑，不等 user 说：user 2026-10-26「把发一下弄成一个脚本, 这样以后 run一下就行了. 以后每次改完 run一下.」

页面 → Artifact URL、每页一起发的文件、标题前缀、扫描用的正则、哪些账号能发，都写在项目的 `docs/html/publish.json`。哪页归哪个账号、哪个账号能发只看它，memory 和别的文档不另记一份（user 2026-12-08「memory 不应该记这些……应该始终看 json」）。发布时 `publish.py` 列出的每一项就是全部输入：不读 `publish.json` 和脚本源码；`problems` 不空才读项目的 `docs/html/CLAUDE.md`（页面写法）。

`publish.py` 读的是工作区的文件、不是 HEAD：工作区里有别的会话没提交的页改动时先别发，等它提交了再发。

从没发过的页不发（user 2026-12-08「从没发过的页 不要发.」）：在这个账号上 `url` 还是 null 的页，`publish.py` 不列。user 点名要发某一张新页时，才用 `publish.py --new <页>` 把它列进来。

1. 在仓库根跑 `python3 <本 skill>/scripts/publish.py`：列出要发的页（JSON）；没改过的页不在里面，空列表就是都发过了。每项的 `account` 是这台机器上 claude 登录的账号。账号不在 `allow_accounts` 里时，脚本替名单里的账号算：都发过了就打 `[]`；还有要发的就退出，列出这些页，指向换机发的做法（`references/publish-from-another-host.md`），照它做。
2. 每一项：
   - `problems` 不空：这页不发，报给 user，照 `docs/html/CLAUDE.md` 改页面或改生成它的脚本再重跑。只有「引用的 X 本地没有」一条时，先 `Artifact list`（`scope: "files"`）看远端：远端有 X 就照发（更新不删远端没提到的文件）。
   - 读：页面以外一起发的文件靠脚本的扫描，不整份读。`url` 本会话还没 read 过，先 `Artifact read` 它（不带 `path`，带 `path` 不算）。报 not found 是这页不归这个账号，换机发它（第 1 步的参考页）；这个账号的页全报 not found，先把它从 `allow_accounts` 去掉、提交。
   - 发：`files` 里每一批发一次，同一个 `url` 和 `file_path`；批不空就作 `files` 传（值为 null 是删远端那个文件）。`capabilities` 不是 null 就每批都作 `capabilities` 传（是 null 就不传，远端已有的声明照旧）。`--new` 点名的新页（`url` 为 null）：第一批不带 `url`、带 `icon` 发，后面的批带拿到的 URL，再把 URL 写进 `publish.json`（`accounts` 里的那份就写回 `accounts`）。
   - 会话里的工具是 `mcp__claude-artifacts__*` 时，上面的 `Artifact` 动作这样对。read：`get_artifact`（`slug` 传 URL），拿 `version`、`read`、`title`，不用整页 `read_artifact`。看远端文件：`list_files`。发：`publish_files`，带 `slug`、`base_version`，`read` 不是 owner 时带 `shared_live`（是 public 再带 `artifact_title`），每批的文件写成 `files: [{as: 远端路径, path: 本地绝对路径}]`，页面本身（`file_path`）的远端路径是 `index.html`，不是本地文件名：发成别的名字，链接打开的入口页还是旧的；值为 null 的路径放进 `remove`；新页不带 `slug`，带 `title` 和 `icon`。`capabilities` 发布时不传，声明要新建或要改时用 `declare_capabilities`。
   - 发完：`python3 <本 skill>/scripts/publish.py --mark <page>`。
3. 改了 `publish.json` 就提交它（commit 带 pathspec）。
4. 回复：每页一行，链接、旁边写 `account`（user 2026-11-06「以后 url 加一下 账户名字, 这样就知道了是谁的」）和版本号；没发的页写原因。参数是 `publish.sh` 传的 `.md` 路径时，这个文件还不存在：做完所有步骤后直接 Write 同一份回复，之前不读它；脚本看到它就关掉会话。别的参数是调用方点名的页或一句说明，脚本列出的其余页照发；点名的页还没有 URL 时用 `--new` 列它。

`docs/html/.published.json` 是本机缓存。缓存丢了或换了机器，下次会把没改的页再发一遍，多文件页会整份重传：先 `Artifact list`（`scope: "files"`）对一遍远端，远端有、本地没有的路径在第一批里设 null。

新项目接入：建 `docs/html/publish.json`（格式见 `scripts/publish.py` 开头），`.gitignore` 加 `docs/html/.published.json`，项目的 `.claude/skills/` 里软链到本 skill 目录。
