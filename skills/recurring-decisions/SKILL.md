---
name: recurring-decisions
description: 从各机的会话记录里抽出模型问 user、user 回答的每一对，找出 user 每次答法都一样的问题，写成以后不用再问的规则；同时列出现在还在等 user 定的问题，并把 user 已定过的偏好压成一页。user 说「总结一下要我定的问题」「我的偏好」「哪些问题我一直同样回答」「以后不用问我」「别老问我」「少问我点」时用。复盘一个会话用 learn；改 skill 正文用 skill-trace-review。
argument-hint: "[天数，默认 30；只看某个项目就给项目目录名的正则]"
---

# recurring-decisions：答过多次的问题不再问

user 每次停下来答一个问题，都是一次打断。同一类问题 user 答了几次、每次答法一样，这类问题就不该再问：写成规则，模型下次照做，只在回复里说一声做了什么。

`<run>` 是 `~/tmp/recurring-decisions/<YYYY-MM-DD>/`；上一轮的目录在它旁边。

## 1. 现在在等 user 的

```bash
python3 <本 skill>/scripts/qa_pairs.py --pending --hours 72
```

列出最后一句话带「【等 user 定】」、之后 user 还没回话的交互会话。再读项目自己记待定问题的地方（有的话，比如待办台账里「等 user 定」那段）。两边对一下：在别的会话里已经答了、台账已记下答复的，去掉。

## 2. 抽问答对

```bash
python3 <本 skill>/scripts/qa_pairs.py <run> [--days 30] [--project <正则>] [--archive <目录>]
```

各机 home 照 skill-trace-review 的 `extract.py` 读（fleet 配置），后台跑，几分钟。默认 30 天，正好是 Claude Code 留会话记录的天数；看更早的要 `--archive`（或 `$TRANSCRIPT_ARCHIVE`）指向归档。产出 `pairs.jsonl` 和按大小切好的 `chunk-<k>.jsonl`。上一轮之后的问答对才是新证据：上一轮在 30 天内的，`--days` 给到上一轮那天就够。

## 3. 归类

每个 chunk 派一个 general-purpose agent，后台跑，同时最多 4 个。派单写三样：先完整读 `<本 skill>/references/classify-brief.md` 照它做；输入 `<run>/chunk-<k>.jsonl`；输出 `<run>/classified-<k>.jsonl`。

## 4. 找出答法一样的，对照已有规则

合并各 `classified-*.jsonl`，按 `kind` 和 `rule` 分组。算「答法一样」的：
- 同一类问题答了两次以上，答法一致，没有一次相反；
- 或者只答过一次，但 user 说了「记住」「说过」「不用问」「你定」（`repeat_signal`）；
- 或者 user 一类问题几乎每次都「照建议」（`took_advice`）。这一种只能提议「这类照自己的建议做、回复里说一声」，交 user 点头，不直接写。

每条候选规则先查有没有人记过：grep 本项目的 memory 目录、共享的 memory、项目 `CLAUDE.md` 和规则文档。分三种处理：

| 情形 | 怎么做 |
|---|---|
| 没记过 | 直接写进 memory（feedback 类）：「遇到什么 → 怎么做」一句，下面引 user 原话和日期，注明「从历次回答归纳」；索引加一行。对所有项目都成立的写进共享的那份。 |
| 记过，记下以后还被问 | 规则没管用。找出是哪里在生成这个问题（某个 skill 的模板写着「交 user 定」、某条流程默认停下来问），改那里；或者把规则改成能照做的写法（触发条件、动作、数值写全）。 |
| 答法不一致、看情况 | 不写规则，在报告里列出分在哪，交 user。 |

不直接写、只提议：会把 user 留给自己的事交给模型定的（贡献、摘要、超预算花钱、对外发帖、推送这类），哪怕 user 每次答法一样。

## 5. 汇报

回复里直接给中文文字，不做页面。四段：
- **现在要你定的**：编号，每条一句问题加建议，注明在哪个会话或台账里等。
- **你的偏好**：从 memory 里 user 的裁定压出来，按类每条一句，只写现行的。
- **以后不再问的**：这一轮新写的规则、改了的规则，每条一句加写在哪。
- **要你点头的**：拿不准的候选规则，用一行「【等 user 定】」编号写全。

同样四段写进 `<run>/report.md`。

## 6. 下一轮先看上一轮

读上一轮的 `report.md`：上一轮写下的每条规则，在它写下之后的问答对里还有没有同类问题。还有，就说明没写对，按第 4 节「记过，记下以后还被问」那一行处理。
