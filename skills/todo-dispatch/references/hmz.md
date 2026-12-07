# 开 hmz 卡（todo-dispatch 第 2 步）

条目要「做完再由另一个模型复审」时用。

`dispatch.py <host> <仓库路径> <派单文件> --hmz @user/goal_reviewed actor=<cli>/<模型>:<effort> reviewer=<cli>/<模型>:<effort> budget.duration=<ISO 时长>`，卡里跑的是 hmz，派单原文作为那个 flow 的任务；不改名、不切模型，记录由 hmz 自己写（输出的 `run` 是它的 epic 目录，用 `learn` skill 的 `digest.py` 读）。**角色用什么模型、预算给多少由你按这一条定**（user 2026-11-18「定角色用什么模型、预算给多少 让 dispatch 来定吧」），脚本把它们写进那台主机的 hmz 设置再开卡：actor 照开卡的规矩，那台账号的 Fable 周额度不到 90% 用 `claude/claude-fable-5-2:high`，到了用 `claude/claude-opus-5-5:high`；reviewer 用另一家的模型（如 `codex/gpt-6.2-sol:high`，以那台 `codex` 现有的模型为准）；`budget.duration` 按条目的预计墙钟留余量（`PT12H` 这种写法），到点 hmz 让它收尾。`budget.cost=<美元>` 只在两个角色的模型都在 hmz 价目表里时才能用，否则 hmz 拒绝起跑。不带角色和预算时照那台上次的设置跑，从没设过就停在配置菜单上、`run` 为空。home 不在共享盘上的主机写不了设置，脚本报错不开卡。
