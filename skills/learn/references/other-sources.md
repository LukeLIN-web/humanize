# 复盘的来源不是本会话时

正文的步骤照走，这里是多出来的部分。

## 来源

- **别的会话**：它的 session id，或 transcript、Codex rollout 的路径。
- **派单卡**：它的 run 记录 `<checkout>/.humanize/runs/<UTC 时刻>-<卡名>/`（`python3 <todo-dispatch>/scripts/runs.py list` 列出），
  连旁观者会话一起读；`usage`（token，hmz 价目表有的模型才有钱数）在卡的会话结束时才写。
- **hmz run**：它的 epic 目录；不给来源时取当前目录最新的 epic。

## digest

不带 `--only` 跑，除头部、Time per role、Sent back without progress 外还有另外几节：等得最久的、最慢的和失败的工具调用、重复的命令、
user 打的字、审稿。写任何一条之前先读它指的那几行：

```bash
cd /tmp && python3 -I <本 skill 目录>/scripts/digest.py <来源> --show <行号> [--log <日志>]   # Claude 日志那一行前后的可读视图
python3 <skill-trace-review>/scripts/extract.py --calls <rollout> --text --grep <正则>   # Codex 的
```

## 多出来的候选（「卡在哪、哪里慢」）

- **连续被顶回的段**（Sent back 一节），或收尾停在等 user 拍板：先看 goal 条件里「把判断写进条目、问了 user」算不算达成。不算的话改产出那段条件的原文（派单骨架 ③、flow 模板），让「列为待 user 决定」也算完成；或者让 flow 不把任务禁止动手的发现再交回去。
- **空等按什么结束的拆分**里另外三种：
  - inside a prompt 长：actor 在等审稿人是正常的，否则指向钩子或一次等待，写之前先看日志里那段空档。
  - typed prompt 长：agent 停下来等人；人隔很久才回来问进度，查它停之前有没有挂一个会唤醒自己的等待。
  - after the run ended 长：活做完了、user 隔了很久才追问，不是 agent 卡住，不用查。
- **审稿**：actor 没解决的发现，或者审稿人挑出来的问题其实出在任务原文。

## 多出来的归属

| 是什么 | 写到哪 |
|---|---|
| hmz flow 的提示词（任务模板、把审稿发现交回去的模板）导致的 | 改那个 flow 的模板 |
| 起这次 run 的任务原文导致的（条件满足不了、和任务矛盾） | 产出那段原文的模板（派单模板、flow 模板）；手写的 goal 就记成写 goal 的规矩进 memory |

改 hmz 本身不在「能当场修的先修」之列，除非 user 要。
