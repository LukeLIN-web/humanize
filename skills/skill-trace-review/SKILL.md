---
name: skill-trace-review
description: 从各机的会话记录里抽出 skill 的每一次调用，逐句判断正文里哪些话是多余的，哪些规则没管用，哪些答案模型每次都要现推，然后直接改 skill。由定时任务每隔几天开卡跑一轮；user 说「看看 skill 的 trace」「skill 里哪些话多余」「skill 体检」「精简 skill」时也用。复盘一个会话用 learn；审钩子、CLI 调用用 toolchain-trace-audit。
argument-hint: "[skill 名…；不给就挑本周花得最多的；定时开的卡给的是 <run> 的路径]"
---

# skill-trace-review：照调用 trace 改 skill

每次调用都会把 SKILL.md 全文读进上下文，有的 skill 循环里每轮都读一遍。判断一句话有没有用，看 trace：模型照它做了什么，user 对结果说了什么。不看它读起来像不像有用。

产出是改好的 skill，外加一份报告。定时任务每天跑一次 `scripts/open_round.py`：离上一轮满 4 天才开卡（user 2026-12-25，天数在脚本的 `EVERY`），断掉的一轮第二天开卡接着做（细节见它的 docstring），卡里跑本 skill。

`<run>` 指本 skill 所在仓库根下的 `.humanize/skill-trace/<YYYY-MM-DD>/`，不入库。定时开的卡从参数里拿到它，手动跑就自己建当天的。上一轮的目录在它旁边。

`<run>` 里已经有 trace 或 `audit-*.md`、没有 `report.md` 的，是断掉的一轮，接着做：现成的 trace 和写完的审稿报告直接用，各仓库用 `git log --since=<那天>` 看哪些已经改完提交了，只做剩下的。写出 `report.md` 这一轮才算做完，所以它最后写。

## 1. 挑 skill，抽 trace

各机的 home 从 fleet 配置（`~/.humanize/fleet.yaml`，或 `$HUMANIZE_FLEET_CONFIG`）读，停开卡的主机也读；在哪个目录跑都一样。找不到配置就只读本机，stderr 会警告。stderr 的 `homes not read:` 一行列出没读到的，写进报告。`--list` 约 15 秒，抽二十几个 skill 约 1 分钟。

```bash
python3 <本 skill>/scripts/extract.py <run> --list       # 近 7 天：Claude 调用次数、按路径读的次数、Codex 整篇读次数、正文字节、成本、路径 → <run>/skills.tsv
python3 <本 skill>/scripts/extract.py <run> <skill> ...  # 每个 skill 最近 60 次调用的 trace → <run>/<skill>.txt；Codex 读过的另出 <run>/<skill>.codex.txt
python3 <本 skill>/scripts/inventory.py growth <run> <本 skill 所在仓库> "$(cat ~/.aris/repo)" > <run>/growth.tsv  # 上一轮以来有提交的 SKILL.md 和 references/*.md：字节前后、提交数、base
```

挑哪些：
- 只挑路径落在我们能提交的仓库里的 skill。插件缓存里别人的 skill 和内置 skill 不审。
- 按「次数×字节」从大到小挑。
- 再加上上一轮报告里「下一轮该看到什么」还没核过的 skill。
- `growth.tsv` 里变长的 skill 也挑，近 7 天没调用的也挑：没 trace 就只审「新增的句子」（user 2026-12-09 选 A）。
- user 点了名的，照点名挑。

一轮最多 10 个审稿 agent，小 skill 两三个合给一个 agent。分批派：同时在跑的 agent 不超过 6 个（user 2026-12-12 选 A），交回一个补一个，第 4 节改稿的 agent 也算在这 6 个里。一次全派出去会撞满账号的 5 小时窗，撞满时还没交回的 agent 一份报告都留不下。撞限中断的，窗口重置后接着派没交回的组，`<run>/audit-*.md` 里已经写完的 skill 不重审；上一轮目录里没有 `report.md` 的，也这样接着做完。

Codex 跑的 skill（比如钩子起的旁观者）另有 `<skill>.codex.txt`，派单时一起给。

## 2. 先读上一轮

每个 skill 的上一轮在最近一份提到它的报告里，不一定是最近那个目录：`grep -l <skill> <run>/../*/report.md | tail -1`，同目录里文件名带它的 `applied-*.md` 是细节。只读这两份里它的条目，旧报告不整篇读：
- 改过的每一条都写了「下一轮 trace 该看到什么」。这一轮照着核，没看到就说明没改对，把那条重开。
- user 驳回过的不再提；user 定了的照做。

**清点**：最近一次清点（`ls -d <run>/../*/inventory | tail -1`）在 28 天以前或从没做过，这一轮照 `references/inventory.md` 加做（user 2026-12-09 选 A）。

## 3. 派审

每个 skill（或一组小 skill）派一个 general-purpose agent，后台跑，照第 1 节的上限分批。派单只写这几样，不贴 brief 的全文：
- 先完整读 `<本 skill>/references/brief.md`，照它做；
- 它的填空：skill 名和正文路径、trace 文件（没有就写「无」）、上一轮关于它的条目在哪份文件、`growth.tsv` 里它那一行的仓库和 base；
- 报告写进 `<run>/audit-<skill，用 + 连>.md`，临时文件放 `<run>/tmp/<这个 agent 的名>/`，不和别的 agent 共用。

## 4. 核

agent 报的行号和计数常有偏差。要改的每一条，动手前当场核三件事：
- 那一行的原文还在，而且就是它说的那句；
- 它引的调用 #k，trace 里确实是那样；
- 说「重复」的，另一处确实写着同一条规则。

核不过的丢掉。别的会话正在改的文件（`git status` 显示有未提交改动，或 mtime 在 10 分钟内）这一轮不改，记进报告。

改的地方多，就按仓库分组派 agent 去改，相关的 skill 放在同一组。派单写：先完整读 `<本 skill>/references/apply-brief.md` 照它做，再给它的填空和它自己的临时目录。

## 5. 改

**核过、把握高或中的直接改**（user 2026-11-25 把中把握的也交给 agent 做）：
- brief 里五类多余的话（1–5）。重复的只留一处正本，其余删掉或换成一句指针。
- 新增的句子里只在某类作业才用得上的检查项，挪进这个 skill `references/` 里管这一类的清单（没有就建），正文留一句指针；教人绕开脚本或工具别扭用法的说明，改脚本、删句。和 learn 第 3 节是同一道把关。
- 没管用的规则，改成能照做的写法：缺数值的补上数值，和 user 裁定冲突的照裁定改，写错的路径改对。
- 模型每次都现推的答案（每次读源码才拼出来的命令、每次重写的小脚本），把答案写进 skill，或者做成 skill 目录里的小脚本。
- 很少用到的整节挪进 `references/`。正文只留触发条件和一句指针，每次调用都能少读这些字。
- 让 skill 被反复整篇重读的指示（循环里每轮重读、slash 形式每轮重新注入），改成只在文件变了之后才重读。Claude Code 里用 Skill 调起的正文压缩后会自动带回来，不用为压缩重读；Codex 这类读文件进上下文的，压缩之后才重读。
- user 裁定后面附的事故经过、来历删掉，「user 日期」一律留。原话只留两种：正文比原话宽或严、是模型的解读的；原话管的范围比这一句规则大的。正文已经说全的删原话，一条规则挂几句的只留最说得清的一句（user 2026-12-22「看看有啥原话可以合并的删减一些老的.」，替掉 11-25 的「都留着」）。最近一周的先不动。
- fork 仓库里属于上游、trace 里一次没用到的段落，删掉或换成一句指针，以后合并上游的冲突照接（user 2026-11-25 选 A）。判法：`git blame` 出来的提交是上游分支的祖先（`git merge-base --is-ancestor <commit> upstream/main`）。
- 对所有项目都成立的写作规则，正本放 skill，项目 `CLAUDE.md` 里那条换成一句指针（user 2026-11-25「项目 paper 的 CLAUDE.md不应该写这些， 应该更新这两个skill」）。
- 要写代码的当轮就写（user 2026-11-25「要写代码的 你现在写」）：新脚本、改现有脚本和钩子逻辑都算。交回前实测，并跑仓库已有的测试。

**只列不改，交给 user：**
- user 裁定本身，没被触发也不删。
- 把握低的。
- 两条路各有代价的取舍。
- 对外的动作：给上游提 PR、强推、改写历史。

**当场问，不等收尾**（user 2026-12-12「应该一开始就问我啊不应该等最后， 这样可以async」）：一个审稿或改稿 agent 交回、核过，照证据能自己定的小事先定掉，剩下要 user 定的当场发给 user，不攒到收尾；清点做完也当场问。编号全轮连续。每题不读报告也看得懂：是哪个 skill 的哪句话（引原文；题里提到的页、表、图先用一句说它是什么、放在哪）、为什么要动（一句证据）、各选项（每个写出选了以后实际会变什么，别漏「删掉」和「不动」）、建议哪个；只在本轮报告里出现的简称不用。user 答了就照做，不等别的题；没答的不挡别的活。

**改法：**
- 写替换后的原文，不写「建议改进 X」。
- 公开仓库里不写主机名、本机路径、项目里的名字（提交钩子会查）。
- 别的会话正在调用的 shell 脚本，先写同目录的临时文件再 `mv` 过去，不原地覆盖（bash 边读边执行，原地改会让正在跑的那次调用出错）；Python 脚本可以直接改，claude-board 的除外：它的 `.py` 一变，各机的看板都会重启，先在拷贝里改完测完，再一次落下。
- 有镜像副本的一起改，比如给 Codex 用的 `skills-codex/`、fork 的 fork-local 清单。
- 按仓库分别提交，只带自己改的路径，提交信息里每条写上证据。
- 推送不问（user 2026-12-29）：全部改完以后，有派单员推的仓库留给派单员，skill 仓库在仓库里跑 `<本 skill>/../todo-dispatch/scripts/push-shared-main.sh --gate '<CI 跑的那几条检查>'`（humanize、ARIS 的都是 `bash tests/push-gate.sh`，跑 ARIS 的那条时 PATH 里要有 LaTeX），再看 CI；没推成的写进报告。

## 6. 归一遍 user 的答复（user 2027-01-02）

改稿都交回以后、写报告之前，照 `<本 skill>/../recurring-decisions/SKILL.md` 做它的第 1、2 步，第 2 步带 `--min-chunks 2`。写出了 chunk 就接着做完它的第 3 到 5 节（一次约 25–50 万 token，归类的 agent 也算在同时 6 个里）；没写出的（不满 2 个），这轮只报在等 user 的，新问答留给下一轮。它要 user 定的题和本轮共用一套编号，并进本轮的收尾消息。

## 7. 报告

写 `<run>/report.md`，每个 skill 一节：
- 正文字节，改前 → 改后；
- 改了的每一条：改了什么、证据、下一轮 trace 该看到什么；
- 没改的每一条：为什么没改（等 user、太新、核不过、别人在改）。

user 之后的答复，以及照答复做的改动，追加在报告后面，下一轮会读。

收尾消息：
- 每个 skill 一行：删了多少字节，最要紧的一处改动是什么。
- recurring-decisions 新写、改了的规则，每条一句。
- 还没答的题最后单起一行，以 `【等 user 定】` 开头，按编号各一句话重列；问过的不重写全文。
