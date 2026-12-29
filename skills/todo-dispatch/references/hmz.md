# 开 hmz 卡（todo-dispatch 第 2 步）

`dispatch.py auto <仓库路径> <派单文件> --hmz @user/goal_reviewed actor=<cli>/<模型>:<effort> reviewer=<cli>/<模型>:<effort> budget.duration=<ISO 时长>`

actor 把派单当自己的 `/goal` 做完，另一家的模型在新会话里复审，最多两轮，每轮的问题 actor 改完才算完，所以不再另配监工。

- **主机**：写 `auto`，不先自己定哪台（认领名由那张卡自己填，见「派单」）：它挑两个角色的 CLI 都有额度的主机。一个目录同时只能有一个 hmz run：`auto` 报都占着时，这一条改开普通卡，不等。
- **角色用什么模型、预算给多少由你按这一条定**（user 2026-11-18）：actor 用哪家照 SKILL.md「开哪种卡」，reviewer 用另一家，两边都用 high。Claude 用 `claude/claude-opus-5-6:high`，Codex 用那台 `~/.codex/config.toml` 里的 `model`。`budget.duration` 按预计墙钟留余量（`PT6H` 这种写法），到点 hmz 让它收尾。`budget.cost=<美元>` 只在两个角色的模型都在 hmz 价目表里时才能用，否则 hmz 拒绝起跑。
- **派单**：骨架同 SKILL.md，① 写「认领名用 hmz@<你所在的主机>」，尖括号照抄，由它自己填（它的会话中途会换，一个目录又只有一个 run，这个名字才指得准），不加 `/goal `（flow 自己加），4000 字以内。复审的问题由 actor 在同一个 run 里改完，③ 里不写「等复审」。
- **看它**：卡不改名、不切模型、没有 `runs.py` 的记录；输出的 `run` 是 hmz 自己的记录目录，`epic.jsonl` 最后一行是 `ended` 就是跑完了（`how` 写怎么结束的），复审在仓库的 `.hmz/reviews/` 下。它问 user 的，board 上那张卡会显示「在问」，照第 7 步转。跑完、条目标了做完就 `dispatch.py close <key>`，还挂着认领它会拒；同一仓库要再开一个，先关这张。复盘用 `learn` skill 的 `digest.py` 读 `run`。
