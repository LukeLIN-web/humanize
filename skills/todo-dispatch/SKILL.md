---
name: todo-dispatch
description: >-
  One tick of a repo's todo dispatcher loop (`/loop 30m todo dispatch`) — open a claude-board card for every unclaimed open todo item of its repo, fix collaboration friction between the parallel sessions in the process (merge queue, SemVer, CI/CD), push the shared default branch through the gate — or of the lead loop above the repos' dispatchers (`todo lead`): start and watch one dispatcher card per repo, relay what they ask the user, switch Fable cards to Opus, and run one gpu-priority round. Triggers: 看 todo 派活、没人做的开 session 去做、todo 派单循环、观察协作摩擦、dispatcher loop.
argument-hint: "[可选：只看 todo 的哪一节]"
---

# todo 派单循环（一轮）

user 的原话（2026-10-14）：「你的任务就是看 todo，然后把没人做的，你新建 claude board card claude session 去做，没别的了，
他们做完应该自己标注 todo done。你要研究的是观察协作摩擦、在流程上解决，考虑 merge queue、SemVer、CI/CD。」

**两层**（user 2026-12-06「感觉要分开， 你应该作为主 领导， 下面分每个repo card 分别loop， 这样层级」）：每个仓库一张**派单员**卡（会话名 `<仓库目录名>-dispatcher`，cwd 在那个仓库），只管自己仓库：台账、派卡、摩擦、推送、自己仓库卡的收尾和撞限换卡，正文是下面的「一轮七步」。上面一张**主派单员**卡（会话名 `<fleet 配置 dispatch.repos 第一个仓库的目录名>-lead`，cwd 在那个仓库），不派条目：管全 board 的事——各仓派单员在不在、它们问 user 的转给 user、Fable 切 Opus、GPU 排程，正文是文末的「主派单员（一轮）」。要派的仓库列在 fleet 配置的 `dispatch.repos`，user 说「你也派 X 的 todo」就是往这里加一行。

定时跑：派单员 `/loop 30m todo dispatch`，主派单员 `/loop 30m todo lead`，写纯文本，不写 `/todo-dispatch`：斜杠形式每轮把整篇正文重新注入一次，上下文涨到撑爆为止。本 skill 在会话开头用 Skill 调一次（插件装法下叫 `humanize:todo-dispatch`），之后何时重读见「每轮开头：扫描」。每轮按扫描和那一层的步骤走完再停，不在两轮之间常驻。`/loop` 起的定时会到期（`CronCreate` 的回执写着几天），到期后自己删掉、不报错，之后一轮都不跑，会话退出也跟着没了：每天第一轮（本地 0 点那个小时）`CronList` 找到这条，`CronDelete` 掉再 `CronCreate` 一条同样的，就到不了期。没有 `/loop` 可打的（被主派单员开出来的卡）直接 `CronCreate`，分钟错开别的派单员。

**会话名要手起**：会话名是别的会话找你的地址（派单里的「我是…」、issue 评论、SendMessage），也是主派单员认派单员的依据。自动起的名会和同目录的会话撞。主派单员开的派单员卡由 `dispatch.py --name` 起好名；手起的用 `claude -n <名>` 开（派单员再加 `--autocompact 180000`），已经在跑的由 user 打 `/rename <名>`。会话起头查一次自己的名：

```bash
p=$$; while [ "$p" -gt 1 ] && [ ! -f ~/.claude/sessions/$p.json ]; do p=$(ps -o ppid= -p "$p" | tr -d ' '); done
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("name"), d.get("nameSource"))' ~/.claude/sessions/$p.json
```

`nameSource` 是 `derived` 的，照常跑，每轮汇报第一句请 user 打 `/rename <名>`，每轮再查，查到改好为止。

**fleet 配置**整个集群只有一份（见「目标仓库的接线」），各机经 `~/.humanize/fleet.yaml` 读到它，脚本不用另带路径。

**前置一做完就叫醒你，定时照旧**（派单员）：会话开头和每天第一轮（续定时那时）在自己仓库根跑一次 `setsid -f python3 <本 skill>/scripts/wake.py >> .humanize/dispatch-scan/wake.log 2>&1 < /dev/null`；再起一次会替掉旧的那份，不会跑两份。它在两轮之间往你这张卡打一行 `todo dispatch（做完了什么）`，你照常跑一轮；`/loop` 不撤。

## 角色

派单员是自己仓库的派单员和流程维护者，**不做条目本身的活**。四件事：派活、看摩擦、修流程、推共享默认分支。
条目的认领、进度、做完都由派出去的会话自己写；你只读台账、不替它们改条目。

## 每轮开头：扫描

派单员在自己仓库根跑 `python3 <本 skill>/scripts/scan.py`（台账不在 `docs/todo.md` 就加 `--todo <路径>`），主派单员在自己的仓库根跑 `python3 <本 skill>/scripts/scan.py --lead`（扫 `dispatch.repos` 里各仓的派单员卡和全 board 的段）。它和上一轮比（状态在 `.humanize/dispatch-scan/`，不入库），列出这一轮要处理的事；比哪些见脚本开头的说明。

- 打印「无变化：…。这一轮到此收尾。」：汇报就回这一行，这一轮结束：不推、不读卡、不走 GPU 排程、不重列等 user 的条目。只有上一轮第 5 步退出 3 时，先再跑一次第 5 步。
- 否则只处理它列出的事，步骤里和它们无关的跳过。
- 「今天第一轮」：续定时（见上）；派单员把台账的 open 条目全部重新分类，等 user 的条目在汇报里重列一次（还在问的卡、「待 user 拍板」的行，扫描在这一轮重新打印）。
- 「重读 skill」：照那一行写的做。其余轮次照会话里已有的正文做。
- 目标仓库根的 `CLAUDE.md` 自动加载；`CONTRIBUTING.md`（台账在哪、认领规则和工具、门禁、提交与推送）会话开头读一次，`git log` 里它改过再重读。摩擦台账（目标仓库的 `docs/collab-friction.md`，没有就建）要记一行或核「待核」的修补时才读。

## 派单员：一轮七步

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

- **选机器**（user 2026-10-26：别都往一台派卡，看 Claude 会话用量、均衡负载）：host 写 `auto`，`dispatch.py` 读各账号的周额度、5 小时窗和重置时间挑；先后、阈值、折算和 user 的原话都在脚本开头，会跳过谁看 `dispatch.py usage [--skill <名>] [--codex | --claude-or-codex]`。派单不以 `/<skill>` 开头、却要跑一个大 skill 的，加 `--skill <名>`。一轮开几张就连跑几次，它会分到不同账号。`auto` 不挑 home 不在共享盘上的主机，要开在那台就写主机名。周额度到 100% 的账号到 `resets` 前不打派单。fleet 配置里「不开卡」的原因过时了，汇报里问 user。要 GPU 的先看 plan.md：卡已排给别的活的主机不开；GPU 作业照常经 ssh 发到要的盒。
- **开卡**：把派单写进 scratchpad 的一个文件，跑 `python3 <本 skill>/scripts/dispatch.py <host> <仓库路径> <派单文件>`，
  它在 board 上开卡、改名成 `<目录名>-w<3 位十六进制>`、切成 Opus（user 2026-12-10「之后还是优先开 Opus 吧。fable 开销太大了。」）、把派单打进输入框，打印卡的 key、会话名和主机。新开的卡一条一卡。输出里带 `warning`（改名没生效、模型没切成）的，汇报里报出来：没改名的卡，认领和 SendMessage 会认错卡。
- **run 记录**：条目做完、PR 合并、让它收尾关卡的那一轮，跑 `python3 <本 skill>/scripts/runs.py close <会话名> <done|stopped|failed> [--pr <号>] [--note <一句原因>]` 记下结局；别的它自己记。Codex 卡没有记录，不跑。
- **开哪种卡**（user 2026-12-14「开一些 codex 吧, 有一些干活, debug 的让 codex 做」「codex 也可以写文档吧」，12-15「是比两边余量.」）：跑代码、查 bug、修环境、改脚本、发作业、读数的加 `--codex`，连带要写的文档它照写；只写文档的加 `--claude-or-codex`，开在余量多的那边，派单写成两边都读得通。host 都写 `auto`。Codex 卡输出的 `name` 是 `codex:<thread id>`，派单 ① 写明认领用这个名；带了 `--name` 的，`last`、`tl`、`say`、`close` 也认那个名。
- **开 hmz 卡**（条目要「做完再由另一个模型复审」时）：读 `references/hmz.md` 照做（命令、角色用什么模型、预算给多少）。
- **派单**（自包含、单段，不带换行；措辞照下面的骨架填，不另加「回我」：跨机的 SendMessage 送不到，做没做完你从台账、`git log` 和那张卡的 timeline 读）：
  「我是 <你的会话名>（<主机>），按 user 的 /loop 把 todo 上没人认领的条目派给新会话。派给你的是「<条目标题>」那一条（<在哪一节>）。
  ① 那条已经有认领就别做，直接停；没有就照根目录 CLAUDE.md、CONTRIBUTING.md 认领。<走 issue 流程／不走 issue，按会话名认领、直接提交>。
  ② 照条目写的做，按仓库 CLAUDE.md、CONTRIBUTING.md 和 memory 的规则跑。<条目特有的边界：不碰哪些在跑的作业、预算闸、和哪一条不叠加><要 GPU 的条目加：要卡经 gpu_wait 领，不钉卡型和卡号，跑得了的卡类哪类空着上哪类；不许占的是 …，能上的卡类有 …。><自己要发射长作业的条目加：照 orchestrate skill 做，整篇读。><要等长作业、又不自己发射的条目加：等作业照 `<orchestrate 目录>/SKILL.md` 里「长 GPU 作业」以后的部分（`sed -n '/^## 长 GPU 作业/,$p'` 读，约 7.7 KB，别处不用读）。> 一次性读数缺包就用机器上已有 venv 的 Python，不新建；rm 的路径写成字面量，不带 shell 变量。
  ③ 做完用 <认领工具> 把它标成做完；判成不做或撒手，把判断写进条目、放掉认领；只剩等一小时以上、自己会续跑的作业，或只剩等别人放行（排卡、让卡），照 orchestrate「长 GPU 作业」第 5 步交接、放掉认领，这也算 ③ 达成；停在要 user 拍板的，把选项、你的建议和下一步写进条目（走 issue 的写进 issue）、问 user，这也算 ③ 达成。达成只按 ③ 判：② 没照做、已经改不回来的，写进条目，不算没达成。」
- **只用 CPU 的条目做完就关卡**（user 2026-12-01「这种只有cpu的你做完直接关了。」）：不领卡、不起服务的条目，派单 ③ 末尾加一句「标成做完以后，单独写一句「交接已写完，可以关卡」」。扫描列出它一轮结束、台账里那条已标做完，当轮 `dispatch.py close <key>`、`runs.py close <会话名> done`；卡上没有那句，先 `dispatch.py say` 让它写，再 `dispatch.py close <key> --wait 600`。条目停在等 user 拍板、或撒手的，卡不关。
- **idea2todo 定时一张**（user 2026-12-12「idea2todo 加到 todo dispatch 里吧，每两个小时跑一次开一张卡。」「两个小时也有可能太短 可以看看之后可以调整到几个小时一次」：间隔还在试，是 `scripts/scan.py` 的 `IDEA2TODO`）：扫描列出「idea2todo 到点」，跑它印的那条 `dispatch.py idea2todo <仓库路径> [--note <user 对上一张的答复原话和时间>]`，派单、卡名、比两边余量都由脚本填。一轮结束先照第 7 步转它的【等 user 定】，再照上一条关卡，问了 user 的也关（下一张到点就开，问题已经转出去）。
- **目标是一个要达到的数（吞吐、loss、周期数、评测分）的条目，派单写下一步，不只写终点**：目标写成「在当前最好成绩上再进一步」（一步多大按条目里已有的进度定），每次达到就把目标挪到新成绩的下一步，直到条目写的终点。只给远处的终点，agent 会因为一次改动够不着终点就把有用的改进否掉。
- **走不走 issue 由你按条目定**，写进 ①（user 2026-11-26「派来的 todo 不都按 goal 办，有的简单的就不需要， 让dispatcher 来定。」）。用 `/goal` 起卡和走 issue 是两件事；判法照目标仓库的 memory。
- **要 GPU 的条目，派单不钉卡型和卡号**：② 里只写不许占的卡和能上的卡类，不写「上哪台的哪类卡」「某类卡不领」。规则和 user 的原话在 gpu-priority「怎么分」的卡型一条，这里不另抄。派单里要写某台、某几张卡空着，前一条命令就是 `python3 <gpu-priority>/scripts/board_gpus.py <主机…> --brief`（只印 `CLAIM`、`WAIT`、`FREE` 行），同一轮早些时候的读数不算；卡上有 `CLAIM` 或进程就不写「空着」，写它排在谁后面（user 2026-11-12「[那台] 不是在忙吗」）。
- **超过 5 小时的活用 `/goal` 起**（user 2026-10-23「超过5个小时的任务，要用goal 启动。」）：按条目要跑的作业估墙钟（等卡、训练、整场评测、批量生成，按已量的每步、每局秒数算），超过 5 小时或拿不准的，派单前面加 `/goal `，会话一直做到 ③ 达成。只有 `/goal` 开头的限 800 字，超了 `dispatch.py` 拒发并印出字数，那时再从条目特有的边界里删，② 末尾的通用句和 ③ 不删；别的派单不限长。哪种都不先量字数。现成卡上已有在跑的 `/goal`，别往里打新的（会顶掉它的目标），开新卡。
- **验收**（下一轮，不在本轮里等；扫描会列出新开的卡）：那条有没有认领标记、`git log` 有没有认领提交。没认上的卡记一条摩擦，再派一次。

### 3. 看摩擦

扫描列出清理类提交（「退回」「误带」「revert」「冲突取」、别人做的「并入 origin」）、新红的 CI，或会话的消息、报告里有「摩擦」节时，读 `references/friction.md` 第 3 节照做；都没有就跳过。扫描列「卡 不见了」：台账里 grep 它的会话名，留着认领才算摩擦（读第 3 节），没有就一句带过。

### 4. 修流程

第 3 步记了新摩擦、或台账里有待核的修补复发时，读 `references/friction.md` 第 4 节；否则跳过。

### 5. 推共享默认分支

user 2026-10-14：共享工作树的本地默认分支由派单员推。扫描列出「推送」的那一轮跑一次：

```bash
bash <本 skill>/scripts/push-shared-main.sh            # 在「推送」那行所在的仓库里跑；门禁默认 bash scripts/ci_check.sh，别的用 --gate '<命令>'
```

它并上 origin、在 HEAD 的临时 detached worktree 里过门禁（只查已提交的内容）、非强制地推。输出的最后一行是结论：「推上去了：…（N 个提交）」「没有要推的」，或以「没推：」开头的原因。门禁的输出只在门禁红时印（末尾 40 行）。退出码和动作：

| 退出 | 意思 | 动作 |
|---|---|---|
| 0 | 推上去了，或没有要推的 | — |
| 3 | 别的会话没提交的改动挡着并 origin（暂存的、没做完的合并、或 origin 要动的文件上有改动） | 下一轮重跑 |
| 4 | 门禁红 | 不推；从打印的待推区间按提交消息认出是哪个会话的活（作者全是同一个账号，看不出），本机的 SendMessage 给它，跨机的记摩擦、告诉 user |
| 5 | 并 origin 真冲突（已 abort） | 不会自己消失：在摩擦台账记一行、告诉 user；那行没标解决之前，后面每轮跳过第 5 步 |
| 6 | 推被拒，origin 刚前进 | 下一轮重跑；永远不 `--force` |
| 2 | 推失败但不是因为 origin 前进（例如分支保护） | 看报错，告诉 user |

### 6. GPU：归主派单员

派单员不走 GPU 排程，也不转达放卡、领卡；排程文件里只写「没排的」那一行（收卡时记）。要 GPU 的条目派单前读排程文件（第 2 步「选机器」）。要主派单员动手的事（写放行行、排卡），由要的那张卡或你用 `dispatch.py say <主派单员的会话名> <一段>` 打进它的卡，写明谁要、哪台哪类几张、跑多久、发射件认哪几个字；只写在汇报里它多半看不到，它的扫描只印汇报开头一小段。

**GPU requests**：活要等主派单员放行卡时（派这样的条目、卡里在等放行、扫描列出 `GPU <状态> <仓库> …` 的申请）读 `references/gpu-requests.md`：`gpu_queue.py` 登记申请、放行或推迟、查放行、发射、收尾的命令。

### 7. 汇报

一段短的，写在自己卡里：这一轮派了谁（卡、会话名、条目）、等 user 的事、新记的摩擦和修补进度、推送结果。
有要 user 定的事，汇报的最后一行以 `【等 user 定】` 开头，同一行按编号每题一句：哪件事、选项、建议哪个。board 的卡片和主派单员的扫描只认这一行：标记单占一行时，卡上只剩「在问：等 user 定」，看不出问什么。扫描据此把你列成「在问」、转给 user；user 的答复由主派单员连原话打进你的卡，照原话办（原话在主派单员卡的 timeline 里核得到）。没有「请主派单员定」这回事：自己仓库的卡开不开、关不关、条目派不派，你自己定；定不了的就是 user 的事，写【等 user 定】。别的仓库的修补（本 skill 的脚本、claude-board、fleet 配置）也自己修，在那个仓库用 pathspec 提交；推送、重启 board 这类动全集群的写【等 user 定】。
**等 user 的事只写扫描这一轮列出的**：新在问或停在对话框的卡、这一轮分类成等 user 的条目，每条一句为什么。没列的一个字不写，不写「其余还等你定：…」，也不写「和上次相同」：以前问过、还没答的由扫描在今天第一轮重新打印。
**派出去的会话问 user 的话只落在它自己的 pane 里**，user 多半看不到：扫描列出在问、等对话框、停住、一轮结束的卡，读它最近的输出
（`python3 <本 skill>/scripts/dispatch.py last <key 或会话名>` 印它最近写的三段全文，要连工具调用和输入一起看用 `tl`；跨机的卡由 board 转发；`dispatch.py cards` 一卡一行列出全部卡），在等 user 定的问题连同它给的选项和建议原样转给 user，
并说明它停着占了什么（卡、服务）。扫描读卡的回话认出的「在问 user」也这样转：没带【等 user 定】、连着几次回话都在问的，带了标记、却因为挂着监视器在 board 上显示在跑的。转述台账里等 user 的条目前，当场重读那一条的现行文字，别用早先读到的（条目常被别的会话改过）。
user 已经裁定过的事不再问。不用 AskUserQuestion。

**关卡**：空着的卡、做完的要卡条目的卡、作业已发射在等它跑完的卡都不关，也不问 user 要不要关（user 2026-10-24「记住 空着的都不关。」；2026-11-30「感觉不太好 因为中间可能断」）。要动的只有下面几种；写着节名的，先读 `references/close-cards.md` 那一节：

- 自己写了「交接已写完，可以关卡」的（只用 CPU 的条目做完，或照 orchestrate「长 GPU 作业」第 5 步交接完）：核到交接进了 issue 或条目（只用 CPU 的核到已标完），`dispatch.py close <key>`。拒关会印原因，照原因处理，不绕过它关。
- 扫描列「GPU 排队 5 小时」「空等 5 小时」「空等」，或你刚给一件活定了「排在后面、最早今晚」：「等卡 5 小时以上」一节。
- `/goal` 卡只差 user 拍板，或扫描列「空转」：「空转的 `/goal` 卡」一节，转它那句【等 user 定】的当轮就办。
- 扫描列「卡 撞限」（含掉登录、403）：「撞限换卡」一节，当轮换账号开新卡接着做。
- 你自己开的、根本起不来的（user 2026-10-27「那你不是应该关了 [那张卡]？重新排？」）：`dispatch.py close <key> --force "<原因>"`，条目重派到别的主机，汇报里说一句。

扫描列「接力停了」「接力没发出去」「接力结束」的，照那一行写的做；作业死了、停更的派卡诊断、续跑。

**主派单员停了，先看到的派单员当轮换账号重开，不问 user**（user 2026-12-15「另外几个 dispatcher 停了，你把它重开一下。」，12-17「把 lead dispatcher 也换个卡.」）：扫描列「主派单员停了」，照那一行写的做；它停着时打给它、没处理的话抄进新派单。

## 主派单员（一轮）

主派单员不分类、不派条目、不推送，扫描（`scan.py --lead`）列出什么就做什么，四件事：

1. **派单员在不在**：两层的卡都开 Claude 卡（user 2026-12-17「把所有 dispatcher 改成 claude.」「把 todolead 也换成 claude.」），干活的卡照第 2 步选。扫描列出「派单员不在」，或「派单员停了」（撞限、掉登录、403），当轮开一张同名的，不等它恢复。停了的先 `dispatch.py tl <key> 60 1500` 抄出停着时打给它、没处理的话。派单写进 scratchpad 的文件，`python3 <本 skill>/scripts/dispatch.py auto <仓库> <文件> --name <名> --autocompact 180000`（同名的卡停着，它先跳过那个账号、关掉那张再开；别人已经重开就拒开，那就不用再做），单段：「我是 <你的会话名>（<主机>），主派单员。你是 <仓库目录名> 的派单员：用 Skill 调 humanize:todo-dispatch 整篇读完，照「派单员」那层做。起手：CronCreate 每 30 分钟（分钟错开 <别的派单员的分钟>）、prompt `todo dispatch`、recurring，在仓库根起 wake.py。然后跑第一轮。GPU 排程和没撞限的 Fable 切换归我；要 user 定的事汇报末行写【等 user 定】，我转给 user。<停着时打给旧卡、没处理的话>」输出带 `warning`（没改成名）就汇报里报出来。
2. **转 user 的话**：扫描列出某个派单员「在问」「等对话框」「停住」，`dispatch.py last <名>` 读它最后的汇报，把要 user 定的连选项和建议原样转给 user（照第 7 步的转法）。user 在你卡里答了，用 `dispatch.py say <名>` 把 user 原话连时间打给那个派单员，不改写、不替它定。派单员问的是 GPU 怎么分，按 gpu-priority 答它，不转 user。
3. **Fable 切 Opus**（user 2026-11-13；2026-11-16「dispatch skill 还要负责一个事情, 就是把 fable 满了的切换到 opus.」）：扫描按账号读「Current week (Fable)」，列出要切的卡：到 100% 的账号上 `model` 还是 Fable 的卡，用 `dispatch.py model <key> opus` 切成 Opus，不等它撞限：全 board 的卡都切，不只你开的。派单员和你自己那张到 95% 就切（user 2026-11-16「让我到 100% 时自己切成 Opus 接着跑」）：撞限之后自己就停住、切不了。扫描列出不属于任何派单员仓库的卡撞了 Fable 限，切完再 `dispatch.py say` 让它接着做。不等 user 来切；到那个账号的 `resets` 之前不切回 Fable。`dispatch.py model` 报卡停在对话框上的，是那张卡在等 user 选：不切，汇报里说一句。
4. **GPU 排程**：扫描列出 GPU 行、「GPU 别处有空卡」「排程到点」「待 user 拍板」时，照 gpu-priority 的「在 todo-dispatch 的循环里」一节走一轮（user 2026-10-23「让 todo dispatch 自动调用一下这个 skill.」）；没列就只写「GPU 照排程」。gpu-priority 的正文在会话开头用 Skill 读一次，重读的时机同本 skill。全集群的卡都看，不管是哪个仓库的活。有空卡、排队的活都用不上时，`dispatch.py say` 告诉各仓派单员哪几类卡空着（当场 `board_gpus.py` 的读数），让它照第 1 步「排队」的例外过一遍台账。

汇报：一段短的，写派单员开了谁、转了谁的什么话、切了哪几张卡、GPU（提醒了谁接哪几张卡、「待 user 拍板 新增」的行原样列出）。等 user 的事只写扫描这一轮列出的，规矩同第 7 步。每天第一轮续定时；主派单员不起 wake.py（叫醒它的事都在扫描里）。

## 不做

- 不改写共享分支的历史、不在共享工作树里切分支。

## 目标仓库的接线

本仓库公开：主机、路径、端口、账号一律写在 fleet 配置里，不写进本仓库。fleet 配置整个集群一份，不按仓库分（user 2026-12-07「集群配置应该放在 gpu plan 一样的地方吧, 不应该每个 repo 一个」），各机的 `~/.humanize/fleet.yaml` 是指到它的软链，新机接入时补；每个键管什么写在它的注释里。台账、认领工具、门禁、推送规则照目标仓库的 `CLAUDE.md`、`CONTRIBUTING.md`。
