# 新仓库进图（第一次同步）

一个仓库刚加进图，或第一次跑这个 skill，碎片和分叉的副本可能上百条，一轮做不完就分批：

- 只接一个新仓库、不跑整轮：在 `graph.yaml` 的 `repos` 加它（`path`、`store`、`subscribes`、`kits`）→ `memsync.py status` 看它那几行 → `memsync.py apply`（没有按仓库的参数：别的仓库的 `+` 也一起修，照它打印的每个 checkout 提交；`!` 的项它只报不动）→ `kitsync.py apply <仓库>`。规则文件、脚本、CI 照 new-project-repo。
- 动手前把各机碎片目录打包进 hub 的 `.backup/`（gitignored）。
- 先合并分叉的副本（定 topic 正本），再并碎片：碎片里讲通用事实的，要拿去和已经定下的正本比。
- 并行派 agent 时按 topic 分批，每批只写正本、拆残余、删副本，**不碰任何 `MEMORY.md`**（会话和别的 agent 同时在写）；索引行写进报告，由你汇总写进 topic 的 `MEMORY.md` 和仓库的索引。
- 副本删了、软链还没建的这段时间，会话读不到这些 memory：合并收齐就立刻 apply。
- 碰到图之外的 store（老 clone 里的 `docs/memory` 之类）不动，汇报里列出来。

## 挂定时任务

在一台能连到 board 的主机上加一行 crontab，每天跑一次 `python3 <本 skill>/scripts/memsync.py --graph <hub>/graph.yaml due --open`（到期规则见正文开头）。全机队只挂一处。
