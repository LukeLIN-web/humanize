---
name: todo-dispatch
description: One tick of the todo dispatcher loop (`/loop 30m /todo-dispatch`) — open a claude-board card for every unclaimed open todo item, fix collaboration friction between the parallel sessions in the process (merge queue, SemVer, CI/CD), push the shared default branch through the gate, and run one gpu-priority round. Triggers: 看 todo 派活、没人做的开 session 去做、todo 派单循环、观察协作摩擦、dispatcher loop.
argument-hint: "[可选：只看 todo 的哪一节]"
---

# todo 派单循环（一轮）

user 的原话（2026-10-14）：「你的任务就是看 todo，然后把没人做的，你新建 claude board card claude session 去做，没别的了，
他们做完应该自己标注 todo done。你要研究的是观察协作摩擦、在流程上解决，考虑 merge queue、SemVer、CI/CD。」

定时跑：`/loop 30m /todo-dispatch`（插件装法下叫 `/humanize:todo-dispatch`）。每轮按下面七步走完再停，不在两轮之间常驻。`/loop` 起的定时 7 天到期，末次触发后自己删掉、不报错，之后一轮都不跑（2026-11-19 一条 7 天前起的定时这样停了，漏了四轮才被 user 发现）：每天第一轮（本地 0 点那个小时）`CronList` 找到这条，`CronDelete` 掉再 `CronCreate` 一条同样的，7 天就到不了。

**派单员的会话名要手起**：会话名是别的会话找你的地址（派单里的「我是…」、issue 评论、SendMessage）。Claude Code 自动起的名是 `<目录名>-<2 位十六进制>`，只有 256 个，而且自动名不查重，同目录的会话会撞（2026-11-04 派单员 `<project>-cc` 和一个派出去的会话同名，发给派单员的消息进了那个会话的收件箱）。手起的名会查重，撞了会自己让位改名。所以起循环的会话用 `claude -n <目录名>-dispatcher` 开，已经在跑的由 user 打 `/rename <目录名>-dispatcher`。每轮开头查一次自己的名：

```bash
p=$$; while [ "$p" -gt 1 ] && [ ! -f ~/.claude/sessions/$p.json ]; do p=$(ps -o ppid= -p "$p" | tr -d ' '); done
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("name"), d.get("nameSource"))' ~/.claude/sessions/$p.json
```

`nameSource` 是 `derived` 的，这一轮照做，汇报第一句请 user 打 `/rename <目录名>-dispatcher`。

## 角色

你是派单员和流程维护者，**不做条目本身的活**。五件事：派活、看摩擦、修流程、推共享默认分支、照 GPU 排程转达和核对。
条目的认领、进度、做完都由派出去的会话自己写；你只读台账、不替它们改条目。

## 先读的（每轮重读，不凭上一轮的记忆）

- 目标仓库根目录的 `CLAUDE.md`、`CONTRIBUTING.md`：待办台账在哪、认领规则、认领工具、门禁命令、提交与推送规则。
- 摩擦台账（目标仓库的 `docs/collab-friction.md`，没有就建）：上一轮记到哪、哪些修补在「待核」。
- `git log` 自上一轮以来的提交（新会话没有「上一轮」：从摩擦台账最后一行的时间算起）、`gh run list -R <origin>` 最近的 CI、`ListAgents` 和 board 上的卡片。

## 一轮七步

### 1. 分类台账里的 open 条目

读**工作树**里的台账（会话的进度常常还没提交）；某条在工作树和 HEAD 里不一样，说明有人正在改它，这一轮跳过。
「条目」只认认领工具认得的待办行（Markdown 台账是带 `- [ ]` / `- [x]` 复选框的列表行，HTML 台账是带 class 的 `<li>`；不带的是说明，不是条目）。逐条读全文（含子条目），还要读别的条目里提到它的话（交接、先后常写在另一条里）。只认这六类：

| 类 | 判据 | 动作 |
|---|---|---|
| 已认领 | 开始标签上有认领标记 | 不碰。认领的会话像是死了（卡片不在、transcript 很久不动）也不接手，记一条摩擦并告诉 user |
| 等 user | 写着「做不做 user 定」「由 user 拍板」，或 agent 按停止判据（CLAUDE.md 第 4 条）判过、等 user 定——且后面没有记下 user 的裁定 | 不派，汇报里列出来；重捡要 user 重新拍板 |
| 已交接 | 台账里任何一处（含别的条目）写着它交给某个 issue / 某个会话 | 不派 |
| 排队 | 写着排在别的条目之后、等某个在跑的作业或某个前置 | 不派。例外：只是按先后或日期排在后面、前置都齐的 GPU 条目，它用得上的卡空着且前面的活用不上时提前派（gpu-priority「空卡直接排」），派单里写明前面的活要卡时让出 |
| 总条目 | 下面有认领工具认得的子条目（待办或做完的） | 自己永远不派，只看它的叶子条目 |
| 空闲 | 以上都不是 | 派 |

拿不准归哪类，按「等 user」处理并在汇报里问。

### 2. 派活：每个空闲条目找一张卡（合适的现成卡优先，没有才开新卡）

- **先找合适的现成卡**（user 2026-10-15）：卡上的会话和这一条共用产物、脚本或同一场发射，或刚做完紧挨着的条目，就让它接着做——用 board 的 `POST /api/windows/<key>/prompt` 把派单打进它的输入框，派单里写为什么派给它、和它手上的活谁先。只是空着、上下文和这一条无关的卡不算合适（等于新卡，还带着无关的上下文）；卡已经不在 board 上、或它的账号周额度已满（见「选机器」）就另找。没有合适的才开新卡。

- **选机器**（user 2026-10-26：别都往一台派卡，看 Claude 会话用量、均衡负载）：卡开在哪台，定的是会话花哪个 Claude 账号的用量、占哪台的 CPU 和内存；GPU 作业照常经 ssh 发到要的盒，不因为要那台的卡就把会话开在那台。每次开卡前把能开卡的每台主机的用量都读一遍，不只读上次用的那台（user 2026-11-15「你排card 要均衡一点, 不能看 <host> 早就全开 <host> , 忽略了 <host> claude 没人用.」）。开在 board 在线的机器里：5 小时那窗快撞满的账号先跳过（额度按 5 小时一窗算，撞满了同账号的卡一起停；同一个账号的几台合算，派单员自己那台也算）；剩下的在账号之间均衡：挑周额度和 Fable 周额度（「Current week (Fable)」，新卡优先用 Fable）用得少的账号，一轮里要开几张就按这个次序分到几个账号上，不全开在一台；用量相近的再挑周额度最早重置的（user 2026-11-06「你要考虑 reset 时间, 比如 <host> 明天 reset, 就应该先用完 <host>」：周额度到重置时没用掉的就作废），再挑现有卡片少的。重置早只在用量相近时定次序，不是把卡全开在那台的理由。fleet 配置里「不开卡」的原因是带日期的状态：用量接口显示那台已登录、有余量而原因已过时的，汇报里问 user，user 说可以就改 fleet 配置。周额度（撞满了同账号的卡一起停到重置）看 board 的 `POST /api/usage`（body `{"host": "<NN>", "cli": "claude"}`）返回里「Current week (all models)」那行的 `used`（百分比）和 `resets`，同账号的几台读一台；没有这一行的账号（Enterprise）没有周上限、也没有会作废的额度，排在有周上限且还有余量的账号后面。那行到 100% 就是周额度已满：到它的 `resets` 时刻前不在那个账号的机器上开卡，也不往那个账号的现成卡打派单（打进去只回「You've hit your weekly limit」，不会做）。要 GPU 的先看 gpu-priority 的排程文件（plan.md）：卡已经排给别的活的主机不开；排程里没有它的位置，就照常经 gpu_wait 排队，第 6 步会把它提出来等 user 排。
- **开卡**：把派单写进 scratchpad 的一个文件，跑 `python3 <本 skill>/scripts/dispatch.py <host> <仓库路径> <派单文件>`，
  它在 board 上开卡、等卡出现、把派单打进输入框，打印卡的 key 和会话名。新开的卡一条一卡。新卡先 `/rename` 成 board 上没人用、Claude Code 也不会自动起的 `<目录名>-w<2 位十六进制>` 再打派单；输出里带 `warning` 就是改名没生效，卡还顶着自动名，认领和 SendMessage 会认错卡，汇报里报出来。改完名脚本再把这张卡（只限这个会话）切成 Fable，那台机账号的 Fable 周额度（`/api/usage` 的「Current week (Fable)」）到 100% 就切 Opus（user 2026-11-11「你开卡优先用 fable, fable 用完了再用 opus」）；输出的 `model` 是切成的模型，切换失败时为 null 并带 `warning`，卡停在默认模型，汇报里报出来。
- **run 记录**：`dispatch.py` 打完派单后给这张卡开一条 run 记录（`scripts/runs.py`，输出的 `run` 是它的目录，在那张卡所在 checkout 的 `.humanize/runs/<UTC 时刻>-<会话名>/`，不入库），把派单原文、主机、卡和会话 ID 绑在一起，会话的 transcript 只做链接不拷贝；格式照 hmz 的 epic，回头用 `learn` skill 的 `digest.py <run 目录>` 读这张卡做了什么、哪里可以改。别的主机的 transcript 经 fleet 配置的 `dispatch.homes` 找（那台的 home 在本机的路径，`<NN>` 是主机标签），找不到就只记不链。**记录自己收尾**：卡的会话结束时，SessionEnd 钩子给它写上 `ended`（`closed`）、这张卡用掉的 token（按请求去重；花费按 hmz 在那台机器上的价目表算，缺这个模型的价时先让 hmz 重新拉一次，还缺就只记 token）和盯过它的旁观者会话，不用你做。只有要记下结局时才跑 `python3 scripts/runs.py close <会话名> <done|stopped|failed> [--pr <号>] [--note <一句原因>]`（条目做完、PR 合并、让它收尾关卡的那一轮顺手跑）。卡 `/clear` 后换的新会话由钩子自己接进同一条记录（按 tmux pane 认卡）。只有你另起的会话（复审这类）要手动补：`runs.py session <会话名> <角色> <claude|codex> <会话 ID>`。
- **开 hmz 卡**（条目要「做完再由另一个模型复审」时）：`dispatch.py <host> <仓库路径> <派单文件> --hmz @user/goal_reviewed actor=<cli>/<模型>:<effort> reviewer=<cli>/<模型>:<effort> budget.duration=<ISO 时长>`，卡里跑的是 hmz，派单原文作为那个 flow 的任务；不改名、不切模型，记录由 hmz 自己写（输出的 `run` 是它的 epic 目录，同样用 `digest.py` 读）。**角色用什么模型、预算给多少由你按这一条定**（user 2026-11-18「定角色用什么模型、预算给多少 让 dispatch 来定吧」），脚本把它们写进那台主机的 hmz 设置再开卡：actor 照开卡的规矩，那台账号的 Fable 周额度没满用 `claude/claude-fable-5-2:high`，满了用 `claude/claude-opus-5-5:high`；reviewer 用另一家的模型（如 `codex/gpt-6.2-sol:high`，以那台 `codex` 现有的模型为准）；`budget.duration` 按条目的预计墙钟留余量（`PT12H` 这种写法），到点 hmz 让它收尾。`budget.cost=<美元>` 只在两个角色的模型都在 hmz 价目表里时才能用，否则 hmz 拒绝起跑。不带角色和预算时照那台上次的设置跑，从没设过就停在配置菜单上、`run` 为空。home 不在共享盘上的主机写不了设置，脚本报错不开卡。
- **派单**（自包含、单段，不带换行；措辞照下面的骨架填，不另加「回我」：跨机的 SendMessage 送不到，做没做完你从台账、`git log` 和那张卡的 timeline 读）：
  「我是 <你的会话名>（<主机>），按 user 的 /loop 把 todo 上没人认领的条目派给新会话。派给你的是「<条目标题>」那一条（<在哪一节>）。
  ① 先按根目录 CLAUDE.md 的认领规则用 <认领工具> 认领；那条已经有认领就别做，直接停。
  ② 照条目写的做，按仓库 CLAUDE.md、CONTRIBUTING.md 和 memory 的规则跑。<条目特有的边界：不碰哪些在跑的作业、预算闸、和哪一条不叠加> 一次性读数缺包就用机器上已有 venv 的 Python，不新建；等作业用 Monitor 的 until 循环、到期就重挂，只吐失败、停更和一段跑完（不吐局数进度，重挂不重放旧行），不写 sleep 接命令，也不换成后台 Bash 的等待（会睡死）；rm 的路径写成字面量，不带 shell 变量。
  ③ 做完用 <认领工具> 把它标成做完；判成不做或撒手，把判断写进条目、放掉认领。要 user 拍板的直接问 user。」
- **超过 5 小时的活用 `/goal` 起**（user 2026-10-23「超过5个小时的任务，要用goal 启动。」）：按条目要跑的作业估墙钟（等卡、训练、整场评测、批量生成，按已量的每步、每局秒数算），超过 5 小时或拿不准的，派单前面加 `/goal `——Claude Code 自带的目标，会话一直做到 ③ 达成；goal 钩子据此起旁观者。整条不到 800 字：Claude Code 把一次打进来 800 字以上的输入当粘贴，`/goal` 就成了普通消息（dispatch.py 超长拒发；打进现成卡也一样），细节留在条目里让它读。压字数从条目特有的边界里删，② 末尾那几句通用的（Monitor 到期重挂、不换成后台 Bash 的等待、rm 写字面量）照抄不删（2026-11-19 给一张 /goal 卡压字数时删了「不换成后台 Bash」半句，它照样换了）。现成卡上已有在跑的 `/goal`，别往里打新的（会顶掉它的目标），开新卡。目标仓库要求 goal 先开 issue 的，① 写成「那条已经有认领就别做，直接停；没有就照 CONTRIBUTING.md 开 issue，再用 <认领工具> 按 issue 号认领」。
- **验收**（下一轮第 1 步，不在本轮里等）：那条有没有认领标记、`git log` 有没有认领提交。没认上的卡记一条摩擦，再派一次。

### 3. 看摩擦

两路来源，缺一不可：会话发回来的消息和报告里的「摩擦」节；你从事件里量的。每轮至少查这些：

- 清理类提交：`git log` 里的「退回」「误带」「revert」「冲突取」，以及**别人**做的「并入 origin」（第 5 步脚本自己的合并提交消息正好是 `并入 origin/<分支>`，不算）；
- 默认分支上的 CI 红：哪次红、红了多久、红着时有几次推；
- 本地默认分支和 origin 的差距：`git rev-list --left-right --count <分支>...origin/<分支>`；
- 认领碰撞：同一条被两个会话认领、认领后卡片没了、认领提交里带了别人的改动（`git show --stat` 看认领提交是不是只改一行）；
- 热点文件：`git log --since=<上一轮> --name-only` 计数，最高的几个；
- 会话里反复撞的错：本机有 `agentshark` 时跑 `agentshark index && agentshark failures --since <上一轮> --signatures`，看 SESSIONS ≥ 2 的签名——权限拦截（policy 族：一条命令多个操作、`cd` 后跑 git、变量没法预检）、worktree 隔离拦截、同一个缺文件。只读本机日志，跨机的不在里面；没装就跳过这项；
- 修补后的复发：台账里每条「待核」的修补，这一轮同类现象出现没有。

每条写进摩擦台账一行：时间 / 涉及谁 / 现象（可观察的）/ 代价 / 根因 / 流程修补（落在哪个文件、哪个 PR）/ 复发没有。

### 4. 修流程

照 orchestrate 的 `collab-pr.md`「摩擦：怎么看、怎么记、怎么修」：

- **修流程不修个案**；同类第二次出现、或一次就代价大，才修。先删后加。
- 修补落在流程的唯一正本（目标仓库的 CLAUDE.md / CONTRIBUTING / CI / 门禁脚本 / 工具脚本，或本 skill、orchestrate 的派单模板），不在派单里口头约定。
- 修补走 PR：作者 agent 在自己的 worktree 里写（`isolation: "worktree"`），零上下文审阅（轮数上限照目标仓库 CONTRIBUTING 和 collab-pr.md），
  `orchestrate/scripts/merge-queue.sh --gate ci <PR>` 合进 origin；不手工并回共享工作树，第 5 步的脚本会并；合进去后广播。
- **转派审阅意见只转审阅原文和它验证过的改法**，不自己补措辞：指挥者顺手加的一句没经审，最容易出事。
- 派单里写清**对手操作**：共享文件的每一条写入路径（会话的 Edit/Write 不拿 git 的锁、CI 机器人直推、别的脚本），作者才知道要防谁。
- 审阅附的原型代码必须和审阅正文一致，或只给正文。
- **SemVer** 只在目标仓库有被消费的版本号时才做（包 / 插件 manifest、`v*` tag），由合并队列按 PR 标题算；没有就不新造版本号文件。
- 改别的会话也在用的规则（分支保护、推送权、认领规则），先问 user；user 定了就照做，并把裁定写进流程正本。

### 5. 推共享默认分支

user 2026-10-14：共享工作树的本地默认分支由派单员推。每轮跑一次：

```bash
bash <本 skill>/scripts/push-shared-main.sh            # 在目标仓库里跑；门禁默认 bash scripts/ci_check.sh，别的用 --gate '<命令>'
```

它并上 origin、在 HEAD 的临时 detached worktree 里过门禁（只查已提交的内容）、非强制地推。退出码和动作：

| 退出 | 意思 | 动作 |
|---|---|---|
| 0 | 推上去了，或没有要推的 | — |
| 3 | 别的会话没提交的改动挡着并 origin（暂存的、没做完的合并、或 origin 要动的文件上有改动） | 下一轮重跑 |
| 4 | 门禁红 | 不推；从打印的待推区间按提交消息认出是哪个会话的活（作者全是同一个账号，看不出），本机的 SendMessage 给它，跨机的记摩擦、告诉 user |
| 5 | 并 origin 真冲突（已 abort） | 不会自己消失：在摩擦台账记一行、告诉 user；那行没标解决之前，后面每轮跳过第 5 步 |
| 6 | 推被拒，origin 刚前进 | 下一轮重跑；永远不 `--force` |
| 2 | 推失败但不是因为 origin 前进（例如分支保护） | 看报错，告诉 user |

### 6. GPU 排程

用 Skill 调 `gpu-priority`（插件装法下 `humanize:gpu-priority`），参数 `loop`（user 2026-10-23「让 todo dispatch 自动调用一下这个 skill.」）。它只提醒 user 拍过板、已经到点的那几步，核对放卡和领卡；要新拍板的写进排程文件的「待 user 拍板」，由第 7 步转给 user。不管条目是不是你派的，全集群的卡都看。

### 7. 汇报

一段短的：这一轮派了谁（卡、会话名、条目）、哪些条目在等 user（每条一句为什么）、新记的摩擦和修补进度、推送结果、GPU（提醒了谁接哪几张卡；「待 user 拍板」里的建议原样列出）。
**派出去的会话问 user 的话只落在它自己的 pane 里**，user 多半看不到：每轮读每张派出去的卡最近一条输出
（board 的 `GET /api/windows/<key>/timeline`，跨机的卡由 board 转发），在等 user 定的问题连同它给的选项和建议原样转给 user，
并说明它停着占了什么（卡、服务）。转述台账里等 user 的条目前，当场重读那一条的现行文字，别用早先读到的（条目常被别的会话改过）。
user 已经裁定过的事不再问。不用 AskUserQuestion。

**等卡 5 小时以上的卡收尾、关掉**（user 2026-11-03「以后如果一个 agent 要等 5 个小时以上卡, 你就让他 grace 结束, 把 card 关了, 到时候再开, 这样节省 token.」；2026-11-16 又漏了一次）：每轮读卡时，对每张在等 GPU 的卡（最近几条输出是「等卡」「监视已重挂」这类、名下没有在跑的作业）按排程文件估它的领卡时刻：已经空等了 5 小时，或离领卡还有 5 小时以上，而且它手上没有不用卡的活，就用 `/prompt` 让它收尾——在跑的作业和已登记的 gpu_wait 不停，做到哪、发射件、下一步写进 issue 或条目，会话内的 Monitor 和定时器撤掉，写一句「交接已写完，可以关卡」。下一轮核到这句和交接，用 `POST /api/windows/<key>/close` 关卡；关之前在同一条命令里重读它的 timeline，交接之后它收到过 user 的输入（Stop hook、后台通知不算）或又开始动手，就不关（2026-11-18 关一张等 user 选项的卡时，user 不到一分钟前刚答了它，关卡打断了它照答复动手）——用 `/goal` 起的卡不能留到下一轮：目标没达成，goal 钩子不让它停，它写完交接后会每几秒被打回一次、回一句「还在等卡」，一直空转（2026-11-16 两张卡这样转了几分钟才被发现）；这种卡发完收尾消息后在同一轮里盯它的 timeline，交接一落到 issue 就关。读卡时看到连着几条 `user_text` 是「Stop hook feedback」的卡，就是这种空转，核到交接后立刻关。关卡后在排程文件「没排的」记一行「等 <主机> <卡> 约 HH:MM → 重开卡续 <条目>」；领卡前约 30 分钟开新卡，派单里写「接着做 <条目>，先读 #N 最后的交接」。你自己给一件活定「排在后面、最早今晚」的那一刻就照这条判，不等它空转几轮。**只剩等 user 拍板的 `/goal` 卡也这样收尾、关掉**（user 2026-11-18「可以」：名下没有在跑的作业、目标只差 user 的一个选择时，goal 钩子同样每几秒把它打回一次）：让它把选项、它的建议和下一步写进 issue，核到就关，排程文件「没排的」记「等 user 定 <哪件> → 重开卡续 <条目>」；user 答了再开卡，派单里写 user 的答复原话和「先读 #N 最后的交接」。空着的、做完的卡照旧不关。

**Fable 周额度满了的账号，卡切成 Opus**（user 2026-11-13；2026-11-16「dispatch skill 还要负责一个事情, 就是把 fable 满了的切换到 opus.」）：每轮对 board 上有卡的每个账号读一次 `POST /api/usage`（同账号的几台读一台）。「Current week (Fable)」到 100% 的账号，把它各台上 `model` 还是 Fable 的卡都用 `POST /api/windows/<key>/model`（body `{"model": "opus"}`）切成 Opus，不等它撞限：全 board 的卡都切，不只这个仓库的、不只你派的；派单员自己那张也切（user 2026-11-16「让我到 100% 时自己切成 Opus 接着跑」）：撞限之后自己就停住、切不了，所以自己那个账号的 Fable 读数到 95% 的那一轮就把自己的卡切成 Opus，汇报里说一句。已经撞限的卡（timeline 最近的输出里有「Fable limit」：见过「You've hit your Fable limit」「You've reached your Fable limit」两种写法，按「Fable limit」匹配，任何 `kind` 的事件都算）已经停住、后台通知也不会处理：切完再用 `/prompt` 打一句让它接着做，并列出停着这段它没处理的后台通知（timeline 里撞限之后的 `user_text`）。汇报里说切了哪几张、哪个账号、撞限的停了多久。不等 user 来切；到那个账号的 `resets` 之前不切回 Fable。

## 不做

- 不做条目本身的活，不替会话改条目、不替它标做完。
- 不接手已认领的条目，不重派判过「不做」或等 user 的条目。
- 不强推、不改写共享分支的历史、不在共享工作树里切分支。

## 目标仓库的接线

本仓库公开：主机、路径、端口、账号这类接线一律写在目标仓库的 fleet 配置里，不写进本仓库。fleet 配置是 `$HUMANIZE_FLEET_CONFIG`，没设就是当前 git checkout 根下的 `.humanize/fleet.yaml`；`scripts/dispatch.py` 的 `fleet()` 读它，`board.dir`（board 的 checkout）、`board.aggregator` 和 `board.tunnel_port`（`board.tunnel_port`：别的主机到聚合 board 的隧道在本机这一头的端口；`board.aggregator`：隧道那头的主机，只用在印出的 ssh 命令里）、`dispatch.card_hosts`（能开新卡的主机，dispatch.py 拒绝别的）由代码用，其余键（不开卡的主机和原因、同账号的主机、用量命令、`gpu.plan`）每轮读一遍照做。台账、认领工具、门禁、推送规则照目标仓库的 `CLAUDE.md`、`CONTRIBUTING.md`。
