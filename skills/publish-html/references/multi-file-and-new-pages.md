# 多文件页、新页、缓存丢了、接入新项目

- **一页有附带文件**：`batches` 第一批的 `index.html` 是页面本身，别的是改过的附带文件，`remove` 是本地已经删掉的。附带文件靠脚本的扫描，不整份读。
- **`problems` 只有「引用的 X 本地没有」**：先 `list_files` 看远端，远端有 X 就照发（更新不删没提到的文件），没有就不发。
- **`capabilities` 不是 null**：发布时不传，远端已有的声明照旧；声明要新建或要改时用 `declare_capabilities`。
- **`--new` 点名的新页**（`url` 为 null）：别的账号上已经有一份的页不新建，更新那一份（user 2026-12-09「不能新建页, 我的意思是你加到老的 artifact.」）。第一批不带 `slug` 和 `base_version`，带 `title` 和 `icon`，后面的批带返回的 `slug` 和版本号。再把 URL 写进 `publish.json`；`accounts` 里有这个账号的那份就写回 `accounts`。
- **缓存 `docs/html/.published.json` 丢了**：下次会把没改的页再发一遍，多文件页整份重传。先 `list_files` 对一遍远端，远端有、本地没有的路径加进第一批的 `remove`。
- **接入新项目**：建 `docs/html/publish.json`（格式见 `scripts/publish.py` 开头），`.gitignore` 加 `docs/html/.published.json`，项目的 `.claude/skills/` 里软链到本 skill 目录。
