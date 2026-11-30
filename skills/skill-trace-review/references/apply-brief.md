# 照审稿报告改 skill

先读 skill-trace-review 的 SKILL.md 第 4、5、6 节，照着做。

- 运行目录：{RUN}
  - 审稿报告：`audit-*.md`
  - trace：`<skill>.txt`
  - 上一轮的目录：{PREVIOUS}
- 你负责的 skill 和仓库：{SKILLS}
- 审稿报告：{AUDITS}
- 判「重复」和「和 user 裁定冲突」时要查的：项目规则文件、memory 目录 {RULES}（memory 用 `grep -R`，里面很多是软链）。
- 本组要注意的：{NOTES}

改哪些、哪些留给 user，照 SKILL.md 第 5 节；每条都要当场核过。每个 skill 一个提交，只带自己改的路径，不推送，不用 stash、amend。

## 交回

写进 `<run>/applied-<负责的 skill，用 + 连>.md`，每个 skill 一节。最后的回复只给每个 skill 的正文字节前后、提交号、要 user 定的条目，不重贴全文。

- 正文字节：改前 → 改后。
- 改了的：`位置 | 改了什么 | 证据 | 下一轮 trace 该看到什么 | 提交`。
- 没改的：`报告条目 | 原因（等 user／太新／核不过／别人在改）| 一句话说明`。
- 要 user 定的：每条写明是哪句话（引原文）、为什么要动、各选项（别漏「删掉」「不动」）、建议哪个。

会话记录里读到口令、token，不抄进报告，只报在哪一场会话。
