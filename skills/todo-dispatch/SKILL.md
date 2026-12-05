---
name: todo-dispatch
description: One tick of the todo dispatcher loop (`/loop 30m todo dispatch`) — open a claude-board card for every unclaimed open todo item, fix collaboration friction between the parallel sessions in the process (merge queue, SemVer, CI/CD), push the shared default branch through the gate, and run one gpu-priority round. Triggers: 看 todo 派活、没人做的开 session 去做、todo 派单循环、观察协作摩擦、dispatcher loop.
argument-hint: "[可选：只看 todo 的哪一节]"
---

# todo 派单循环（一轮）

user 的原话（2026-10-14）：「你的任务就是看 todo，然后把没人做的，你新建 claude board card claude session 去做，没别的了，
他们做完应该自己标注 todo done。你要研究的是观察协作摩擦、在流程上解决，考虑 merge queue、SemVer、CI/CD。」

定时跑：`/loop 30m todo dispatch`，写纯文本，不写 `/todo-dispatch`：斜杠形式每轮把整篇正文重新注入一次，上下文涨到撑爆为止。本 skill 在会话开头用 Skill 调一次（插件装法下叫 `humanize:todo-dispatch`），之后何时重读见「每轮开头：扫描」。每轮按扫描和下面七步走完再停，不在两轮之间常驻。`/loop` 起的定时 7 天到期，末次触发后自己删掉、不报错，之后一轮都不跑：每天第一轮（本地 0 点那个小时）`CronList` 找到这条，`CronDelete` 掉再 `CronCreate` 一条同样的，7 天就到不了。

**派单员的会话名要手起**：会话名是别的会话找你的地址（派单里的「我是…」、issue 评论、SendMessage）。自动起的名会和同目录的会话撞。起循环的会话用 `claude -n <目录名>-dispatcher` 开，已经在跑的由 user 打 `/rename <目录名>-dispatcher`。会话起头查一次自己的名：

```bash
p=$$; while [ "$p" -gt 1 ] && [ ! -f ~/.claude/sessions/$p.json ]; do p=$(ps -o ppid= -p "$p" | tr -d ' '); done
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("name"), d.get("nameSource"))' ~/.claude/sessions/$p.json
```

`nameSource` 是 `derived` 的，照常跑，每轮汇报第一句请 user 打 `/rename <目录名>-dispatcher`，每轮再查，查到改好为止。

**前置一做完就叫醒你，定时照旧**：会话开头和每天第一轮（续定时那时）在 fleet 配置所在的仓库里跑一次 `setsid -f python3 <本 skill>/scripts/wake.py [<仓库>…] >> .humanize/dispatch-scan/wake.log 2>&1 < /dev/null`（仓库同扫描）。它不调模型，每两分钟看一次：台账里有条目刚做完、还有没认领的 open 条目，或者刚关掉的 issue 挡着还开着的 issue，就往你这张卡打一行 `todo dispatch（做完了什么）`，你照常跑一轮。你在忙它就等下一次再打；再起一次会替掉旧的那份，不会跑两份。`/loop` 不撤，它只在两轮之间多叫一轮。

## 角色

你是派单员和流程维护者，**不做条目本身的活**。五件事：派活、看摩擦、修流程、推共享默认分支、照 GPU 排程转达和核对。
条目的认领、进度、做完都由派出去的会话自己写；你只读台账、不替它们改条目。

## 每轮开头：扫描

在 fleet 配置所在的仓库里跑 `python3 <本 skill>/scripts/scan.py [<仓库>…]`：不带仓库只扫当前这个；要派活的仓库不止一个就都列上，各仓的行以 `[<目录名>]` 开头，全 board 的段只出一次（台账不在 `docs/todo.md` 就加 `--todo <路径>`）。它和上一轮比（状态在各仓的 `.humanize/dispatch-scan/`，不入库），列出这一轮要处理的事；比哪些见脚本开头的说明。

- 打印「无变化：…。这一轮到此收尾。」：汇报就回这一行，这一轮结束：不推、不读卡、不走 GPU 排程、不重列等 user 的条目。只有上一轮第 5 步退出 3 时，先再跑一次第 5 步。
- 否则只处理它列出的事，七步里和它们无关的跳过。
- 「今天第一轮」：续定时（见上），台账的 open 条目全部重新分类，等 user 的条目在汇报里重列一次（还在问的卡、「待 user 拍板」的行，扫描在这一轮重新打印）。
- 「重读 skill」：用 Skill 工具把那一行点名的 skill 重新调一次、整篇读完再往下走。不是读 `git diff`：压缩上下文后带回来的是上一次 Skill 调用读到的那一版，只看 diff 的话旧正文会回来。其余轮次照会话里已有的正文做。
- 目标仓库根的 `CLAUDE.md` 自动加载；`CONTRIBUTING.md`（台账在哪、认领规则和工具、门禁、提交与推送）会话开头读一次，`git log` 里它改过再重读。摩擦台账（目标仓库的 `docs/collab-friction.md`，没有就建）要记一行或核「待核」的修补时才读。

## 一轮七步

### 1. 分类台账里的 open 条目

分类扫描列出的条目（今天第一轮是全部）。扫描读的是**工作树**里的台账（会话的进度常常还没提交）；某条在工作树和 HEAD 里不一样，说明有人正在改它，扫描等它提交了才列。
「条目」只认认领工具认得的待办行（Markdown 台账是带 `- [ ]` / `- [x]` 复选框的列表行，HTML 台账是带 class 的 `<li>`；不带的是说明，不是条目）。逐条读全文（含子条目），还要读别的条目里提到它的话（交接、先后常写在另一条里）。只认这六类：

| 类 | 判据 | 动作 |
|---|---|---|
| 已认领 | 开始标签上有认领标记 | 不碰。认领的会话像是死了（卡片不在、transcript 很久不动）也不接手，记一条摩擦并告诉 user |
| 等 user | 写着「做不做 user 定」「由 user 拍板」，或 agent 按停止判据（CLAUDE.md 第 4 条）判过、等 user 定——且后面没有记下 user 的裁定 | 不派，汇报里列出来；重捡要 user 重新拍板 |
| 已交接 | 台账里任何一处（含别的条目）写着它交给某个 issue / 某个会话。条目只是带着自己的 issue 号、那个 issue 下还没有开工评论的不算：`gh issue view` 看它的 blocked-by，有没关的归排队，没有就是无人认领、照已有的 issue 派 | 不派 |
| 排队 | 写着排在别的条目之后、等某个在跑的作业或某个前置，或它的 issue 上有没关的 blocked-by | 不派。例外：只是按先后或日期排在后面、前置都齐的 GPU 条目，它用得上的卡空着且前面的活用不上时提前派（gpu-priority「空卡直接排」），派单里写明前面的活要卡时让出 |
| 总条目 | 下面有认领工具认得的子条目（待办或做完的） | 自己永远不派，只看它的叶子条目 |
| 空闲 | 以上都不是 | 派 |

拿不准归哪类，按「等 user」处理并在汇报里问。

### 2. 派活：每个空闲条目找一张卡（合适的现成卡优先，没有才开新卡）

- **先找合适的现成卡**（user 2026-10-15）：卡上的会话和这一条共用产物、脚本或同一场发射，或刚做完紧挨着的条目，就让它接着做——用 `python3 <本 skill>/scripts/dispatch.py say <key 或会话名> <派单>` 把派单打进它的输入框，派单里写为什么派给它、和它手上的活谁先。只是空着、上下文和这一条无关的卡不算合适（等于新卡，还带着无关的上下文）；卡已经不在 board 上、或它的账号周额度已满、5 小时窗到 80%（见「选机器」，`dispatch.py usage` 看读数）就另找。没有合适的才开新卡。

- **选机器**（user 2026-10-26：别都往一台派卡，看 Claude 会话用量、均衡负载；user 2026-11-15「你排card 要均衡一点, 不能看 <host> 早就全开 <host> , 忽略了 <host> claude 没人用.」；user 2026-11-06「你要考虑 reset 时间, 比如 <host> 明天 reset, 就应该先用完 <host>」）：host 写 `auto`，`dispatch.py` 按「周额度到 95% 或 5 小时窗到 80% 的跳过（user 2026-12-05「为啥还在<host> 发」：按「每小时可用」排，重置前一小时剩 2% 的账号排第一，98% 时开的两张卡一小时内连同那个账号上的卡全停） → 5 小时窗过半的账号往后（user 2026-11-30「也要考虑5小时用量」：窗一满，那个账号上的卡全停）→ 刚开过卡的账号往后 → 周额度剩余 ÷ 离重置的小时数最大（重置时没用掉的作废，先花快作废的；Fable 用量不参与排）→ 卡片少」挑，打印各账号读数；5 小时窗按套餐档位折成 Max 20x 的读数再比（user 2026-11-30「改.」：Max 5x 的窗只有 20x 的四分之一，读数 62% 实际剩的只抵 20x 的一成，那次再开一张卡 47 分钟就撞满），本节和上一条说的「5 小时窗到 80%」都是折算后的数；一轮开几张就连跑几次，它会分到不同账号。Fable 周额度到 90% 的账号照样开卡、切 Opus（user 2026-11-18「删掉  Fable 满的账号不开新卡」）。`auto` 不挑 home 不在共享盘上的主机，要开在那台就写主机名。周额度到 100% 的账号到 `resets` 前不开卡、不打派单。fleet 配置里「不开卡」的原因过时了，汇报里问 user。要 GPU 的先看 plan.md：卡已排给别的活的主机不开；GPU 作业照常经 ssh 发到要的盒。
- **开卡**：把派单写进 scratchpad 的一个文件，跑 `python3 <本 skill>/scripts/dispatch.py <host> <仓库路径> <派单文件>`，
  它在 board 上开卡、等卡出现、把派单打进输入框，打印卡的 key、会话名和主机。新开的卡一条一卡。新卡先 `/rename` 成 board 上没人用、Claude Code 也不会自动起的 `<目录名>-w<2 位十六进制>` 再打派单；输出里带 `warning` 就是改名没生效，卡还顶着自动名，认领和 SendMessage 会认错卡，汇报里报出来。改完名脚本再把这张卡（只限这个会话）切成 Fable，那台机账号的 Fable 周额度（`/api/usage` 的「Current week (Fable)」）到 90% 就切 Opus（user 2026-11-11「你开卡优先用 fable, fable 用完了再用 opus」；2026-11-30 从 100% 改成 90%：98% 时开的 Fable 卡一开就把余量用完）；输出的 `model` 是切成的模型，切换失败时为 null 并带 `warning`，卡停在默认模型，汇报里报出来。
- **run 记录**：`dispatch.py` 打完派单后给这张卡开一条 run 记录（`scripts/runs.py`，输出的 `run` 是它的目录，在那张卡所在 checkout 的 `.humanize/runs/<UTC 时刻>-<会话名>/`，不入库），把派单原文、主机、卡和会话 ID 绑在一起，会话的 transcript 只做链接不拷贝；回头用 `learn` skill 的 `digest.py <run 目录>` 读这张卡做了什么、哪里可以改。**记录自己收尾**（卡的会话结束时由 SessionEnd 钩子写），只有要记下结局时才跑 `python3 scripts/runs.py close <会话名> <done|stopped|failed> [--pr <号>] [--note <一句原因>]`（条目做完、PR 合并、让它收尾关卡的那一轮顺手跑）。
- **开 hmz 卡**（条目要「做完再由另一个模型复审」时）：`dispatch.py <host> <仓库路径> <派单文件> --hmz @user/goal_reviewed actor=<cli>/<模型>:<effort> reviewer=<cli>/<模型>:<effort> budget.duration=<ISO 时长>`，卡里跑的是 hmz，派单原文作为那个 flow 的任务；不改名、不切模型，记录由 hmz 自己写（输出的 `run` 是它的 epic 目录，同样用 `digest.py` 读）。**角色用什么模型、预算给多少由你按这一条定**（user 2026-11-18「定角色用什么模型、预算给多少 让 dispatch 来定吧」），脚本把它们写进那台主机的 hmz 设置再开卡：actor 照开卡的规矩，那台账号的 Fable 周额度不到 90% 用 `claude/claude-fable-5-2:high`，到了用 `claude/claude-opus-5-5:high`；reviewer 用另一家的模型（如 `codex/gpt-6.2-sol:high`，以那台 `codex` 现有的模型为准）；`budget.duration` 按条目的预计墙钟留余量（`PT12H` 这种写法），到点 hmz 让它收尾。`budget.cost=<美元>` 只在两个角色的模型都在 hmz 价目表里时才能用，否则 hmz 拒绝起跑。不带角色和预算时照那台上次的设置跑，从没设过就停在配置菜单上、`run` 为空。home 不在共享盘上的主机写不了设置，脚本报错不开卡。
- **派单**（自包含、单段，不带换行；措辞照下面的骨架填，不另加「回我」：跨机的 SendMessage 送不到，做没做完你从台账、`git log` 和那张卡的 timeline 读）：
  「我是 <你的会话名>（<主机>），按 user 的 /loop 把 todo 上没人认领的条目派给新会话。派给你的是「<条目标题>」那一条（<在哪一节>）。
  ① 那条已经有认领就别做，直接停；没有就照根目录 CLAUDE.md、CONTRIBUTING.md 认领。<走 issue 流程／不走 issue，按会话名认领、直接提交>。
  ② 照条目写的做，按仓库 CLAUDE.md、CONTRIBUTING.md 和 memory 的规则跑。<条目特有的边界：不碰哪些在跑的作业、预算闸、和哪一条不叠加><要 GPU 的条目加：要卡经 gpu_wait 领，不钉卡型和卡号，跑得了的卡类哪类空着上哪类；不许占的是 …，能上的卡类有 …。> 一次性读数缺包就用机器上已有 venv 的 Python，不新建；等作业照 orchestrate skill「长 GPU 作业」第 4 步和「等待不占前台」；rm 的路径写成字面量，不带 shell 变量。
  ③ 做完用 <认领工具> 把它标成做完；判成不做或撒手，把判断写进条目、放掉认领；停在要 user 拍板的，把选项、你的建议和下一步写进条目（走 issue 的写进 issue）、问 user，这也算 ③ 达成。达成只按 ③ 判：② 没照做、已经改不回来的，写进条目，不算没达成。」
- **只用 CPU 的条目做完就关卡**（user 2026-12-01「这种只有cpu的你做完直接关了。」）：条目只用 CPU（不领卡、不起服务）的，派单 ③ 末尾加一句「标成做完以后，单独写一句「交接已写完，可以关卡」」。扫描列出这张卡一轮结束、台账里那条已标做完，当轮 `dispatch.py close <key>` 关掉、`runs.py close <会话名> done`；卡上没有这句（派单里没写），先 `dispatch.py say` 让它写，再 `dispatch.py close <key> --wait 600`。`close` 报它之后收到过 user 的输入或又动了手，就不关、照原因处理。条目停在等 user 拍板、或撒手的，卡不关。
- **目标是一个要达到的数（吞吐、loss、周期数、评测分）的条目，派单写下一步，不只写终点**：目标写成「在当前最好成绩上再进一步」（一步多大按条目里已有的进度定），每次达到就把目标挪到新成绩的下一步，直到条目写的终点。只给远处的终点，agent 会因为一次改动够不着终点就把有用的改进否掉。
- **走不走 issue 由你按条目定**，写进 ①（user 2026-11-26「派来的 todo 不都按 goal 办，有的简单的就不需要， 让dispatcher 来定。」）。用 `/goal` 起卡和走 issue 是两件事；判法照目标仓库的 memory。
- **要 GPU 的条目，派单不钉卡型和卡号**：② 里只写不许占的卡和能上的卡类，不写「上哪台的哪类卡」「某类卡不领」。规则和 user 的原话在 gpu-priority「怎么分」的卡型一条，这里不另抄。
- **超过 5 小时的活用 `/goal` 起**（user 2026-10-23「超过5个小时的任务，要用goal 启动。」）：按条目要跑的作业估墙钟（等卡、训练、整场评测、批量生成，按已量的每步、每局秒数算），超过 5 小时或拿不准的，派单前面加 `/goal `——Claude Code 自带的目标，会话一直做到 ③ 达成；goal 钩子据此起旁观者。整条不到 800 字：Claude Code 把一次打进来 800 字以上的输入当粘贴，`/goal` 就成了普通消息（dispatch.py 超长拒发；打进现成卡也一样），细节留在条目里让它读。压字数从条目特有的边界里删，② 末尾那几句通用的（一次性读数、等作业、rm 写字面量）和 ③ 照抄不删。现成卡上已有在跑的 `/goal`，别往里打新的（会顶掉它的目标），开新卡。
- **验收**（下一轮，不在本轮里等；扫描会列出新开的卡）：那条有没有认领标记、`git log` 有没有认领提交。没认上的卡记一条摩擦，再派一次。

### 3. 看摩擦

扫描列出清理类提交（「退回」「误带」「revert」「冲突取」、别人做的「并入 origin」）、新红的 CI、「卡 不见了」，或会话的消息、报告里有「摩擦」节时，读 `references/friction.md` 第 3 节照做；都没有就跳过。

### 4. 修流程

第 3 步记了新摩擦、或台账里有待核的修补复发时，读 `references/friction.md` 第 4 节；否则跳过。

### 5. 推共享默认分支

user 2026-10-14：共享工作树的本地默认分支由派单员推。扫描列出「推送」的那一轮跑一次：

```bash
bash <本 skill>/scripts/push-shared-main.sh            # 在「推送」那行所在的仓库里跑；门禁默认 bash scripts/ci_check.sh，别的用 --gate '<命令>'
```

它并上 origin、在 HEAD 的临时 detached worktree 里过门禁（只查已提交的内容）、非强制地推。输出的最后一行是结论：「推上去了：…（N 个提交）」「没有要推的」，或以「没推：」开头的原因。门禁的输出只在门禁红时印（末尾 40 行），不用接 `tail`。退出码和动作：

| 退出 | 意思 | 动作 |
|---|---|---|
| 0 | 推上去了，或没有要推的 | — |
| 3 | 别的会话没提交的改动挡着并 origin（暂存的、没做完的合并、或 origin 要动的文件上有改动） | 下一轮重跑 |
| 4 | 门禁红 | 不推；从打印的待推区间按提交消息认出是哪个会话的活（作者全是同一个账号，看不出），本机的 SendMessage 给它，跨机的记摩擦、告诉 user |
| 5 | 并 origin 真冲突（已 abort） | 不会自己消失：在摩擦台账记一行、告诉 user；那行没标解决之前，后面每轮跳过第 5 步 |
| 6 | 推被拒，origin 刚前进 | 下一轮重跑；永远不 `--force` |
| 2 | 推失败但不是因为 origin 前进（例如分支保护） | 看报错，告诉 user |

### 6. GPU 排程

扫描列出 GPU 行或「排程到点」时，照 gpu-priority 的「在 todo-dispatch 的循环里」一节走一轮（user 2026-10-23「让 todo dispatch 自动调用一下这个 skill.」）；没列就只写「GPU 照排程」。gpu-priority 的正文在会话开头用 Skill 读一次（插件装法下 `humanize:gpu-priority`），重读的时机同本 skill。它只提醒 user 拍过板、已经到点的那几步，核对放卡和领卡；要新拍板的写进排程文件的「待 user 拍板」，由第 7 步转给 user。不管条目是不是你派的，全集群的卡都看。

### 7. 汇报

一段短的：这一轮派了谁（卡、会话名、条目）、等 user 的事、新记的摩擦和修补进度、推送结果、GPU（提醒了谁接哪几张卡）。
**等 user 的事只写扫描这一轮列出的**：新在问或停在对话框的卡、「待 user 拍板 新增」的行（原样列出）、这一轮分类成等 user 的条目，每条一句为什么。扫描这一轮没列的一个字不写：不写「其余还等你定：…」这种带名字的清单，也不写「和上次相同」。以前列过、还没答的由扫描在今天第一轮重新打印一次，只在那一轮重列。
**派出去的会话问 user 的话只落在它自己的 pane 里**，user 多半看不到：扫描列出在问、等对话框、停住、一轮结束的卡，读它最近的输出
（`python3 <本 skill>/scripts/dispatch.py last <key 或会话名>` 印它最近写的三段全文，要连工具调用和输入一起看用 `tl`；跨机的卡由 board 转发；`dispatch.py cards` 一卡一行列出全部卡），在等 user 定的问题连同它给的选项和建议原样转给 user，
并说明它停着占了什么（卡、服务）。转述台账里等 user 的条目前，当场重读那一条的现行文字，别用早先读到的（条目常被别的会话改过）。
user 已经裁定过的事不再问。不用 AskUserQuestion。

**等卡 5 小时以上的卡收尾、关掉**（user 2026-11-03「以后如果一个 agent 要等 5 个小时以上卡, 你就让他 grace 结束, 把 card 关了, 到时候再开, 这样节省 token.」）：扫描列出「GPU 排队 5 小时」或 GPU 排队里多了某张卡时，看它是不是在等 GPU（最近几条输出是「等卡」「监视已重挂」这类、名下没有在跑的作业），是就按排程文件估它的领卡时刻：已经空等了 5 小时，或离领卡还有 5 小时以上，而且它手上没有不用卡的活，就用 `dispatch.py say` 让它收尾——在跑的作业和已登记的 gpu_wait 不停，做到哪、发射件、下一步写进 issue 或条目，会话内的 Monitor 和定时器撤掉，写一句「交接已写完，可以关卡」。下一轮核到交接写进了 issue 或条目，用 `python3 <本 skill>/scripts/dispatch.py close <key>` 关卡：它重读 timeline，没有这句、或这句之后它收到过 user 的输入（Stop hook、后台通知不算）或又动了手，就不关、印出原因（退出 5），照原因处理，不绕过它直接关——用 `/goal` 起的卡不能留到下一轮：目标没达成，goal 钩子不让它停，它写完交接后会每几秒被打回一次、回一句「还在等卡」，一直空转；这种卡发完收尾消息后在同一轮里跑 `dispatch.py close <key> --wait 900`，这句一落下就关（收尾消息让它先写交接、再写这句）。扫描列出「空转」的卡就是这种，核到交接写进了 issue 就关。关卡后在排程文件「没排的」记一行「等 <主机> <卡> 约 HH:MM → 重开卡续 <条目>」；领卡前约 30 分钟开新卡，派单里写「接着做 <条目>，先读 #N 最后的交接」。你自己给一件活定「排在后面、最早今晚」的那一刻就照这条判，不等它空转几轮。**只剩等 user 拍板的 `/goal` 卡清掉目标、卡留着**（user 2026-11-27「你能不能把stop hook关了」：名下没有在跑的作业、目标只差 user 的选择时，goal 钩子每几秒把它打回一次，它每次重答一遍同样的问题）：`dispatch.py say <key> '/goal clear'`，过一分钟重读 timeline，没有新的 `Stop hook feedback` 才算清掉；卡不关，user 在它卡里直接答。转它的【等 user 定】的那一轮就清，扫描列出「空转」的也当轮清，不等 user 来说。清不掉的才让它把选项、建议和下一步写进 issue，核到就关（user 2026-11-18「可以」），排程文件「没排的」记「等 user 定 <哪件> → 重开卡续 <条目>」，user 答了再开卡，派单里写 user 的答复原话和「先读 #N 最后的交接」。空着的卡、做完的要卡条目的卡照旧不关（只用 CPU 的条目做完就关，见第 2 步「只用 CPU 的条目」）；在跑作业、等批尾、盯长作业的卡也不收（user 2026-11-26「不收卡、维持现状」）。

**Fable 周额度满了的账号，卡切成 Opus**（user 2026-11-13；2026-11-16「dispatch skill 还要负责一个事情, 就是把 fable 满了的切换到 opus.」）：扫描按账号读「Current week (Fable)」，列出要切的卡：到 100% 的账号上 `model` 还是 Fable 的卡，用 `dispatch.py model <key> opus` 切成 Opus，不等它撞限：全 board 的卡都切，不只这个仓库的、不只你派的；派单员自己那张也切（user 2026-11-16「让我到 100% 时自己切成 Opus 接着跑」）：撞限之后自己就停住、切不了，所以自己那个账号到 95% 扫描就列出它，那一轮切，汇报里说一句。扫描列出「撞限」的卡已经停住、后台通知也不会处理：切完再用 `dispatch.py say` 打一句让它接着做，并列出停着这段它没处理的后台通知（timeline 里撞限之后的 `user_text`）。汇报里说切了哪几张、哪个账号、撞限的停了多久。不等 user 来切；到那个账号的 `resets` 之前不切回 Fable。`dispatch.py model` 报卡停在对话框上的，是那张卡在等 user 选：不切，汇报里说一句。各账号的读数用 `dispatch.py usage` 看。

**撞限停住的卡，当轮换个账号开新卡接着做**（user 2026-11-30「一张卡撞限停了 你换个卡发啊.」）：扫描列出「撞限」、撞的是 5 小时窗或全模型周额度（切 Opus 没用）的卡，不等它重置，也不只报一句「停着」。先用 `dispatch.py last <key>` 和条目读出它做到哪、哪些产物已经落盘，当轮用 host `auto` 另开一张卡（`auto` 会跳过撞限的账号），派单里写明接的是哪张卡的活、已有的进度和产物在哪、从哪一步接着做，以及「原卡重置后要是又动起来，先读它的对话再动手」。原卡不关、不碰。

## 不做

- 不做条目本身的活，不替会话改条目、不替它标做完。
- 不接手已认领的条目，不重派判过「不做」或等 user 的条目。
- 不强推、不改写共享分支的历史、不在共享工作树里切分支。

## 目标仓库的接线

本仓库公开：主机、路径、端口、账号这类接线一律写在目标仓库的 fleet 配置里，不写进本仓库。fleet 配置是 `$HUMANIZE_FLEET_CONFIG`，没设就是当前 git checkout 根下的 `.humanize/fleet.yaml`；`scripts/dispatch.py` 的 `fleet()` 读它，`board.dir`（board 的 checkout）、`board.aggregator` 和 `board.tunnel_port`（`board.tunnel_port`：别的主机到聚合 board 的隧道在本机这一头的端口；`board.aggregator`：隧道那头的主机，只用在印出的 ssh 命令里）、`dispatch.card_hosts`（能开新卡的主机，dispatch.py 拒绝别的）、`dispatch.shared_accounts`（同账号的主机，scan.py 按它合算 Fable 用量）和 `gpu.plan`（排程文件，scan.py 读它「接下来」里到点的行）由代码用，其余键（不开卡的主机和原因、用量命令）开卡前读一遍照做。台账、认领工具、门禁、推送规则照目标仓库的 `CLAUDE.md`、`CONTRIBUTING.md`。
