# 从登着名单里账号的机器发

这台登的账号发不了时照这里做，不等 user 说（user 2026-12-08「以后 publish html 可以这么发」）：`publish.py` 因账号不在 `allow_accounts` 里退出、列出了要发的页（括号里是要用的账号），或 `Artifact read` 报 not found。页面先提交。

1. 挑机器：哪台登的哪个账号、那台信任过本仓库的哪条路径，现查那台的 `~/.claude.json`：

   ```bash
   python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d["oauthAccount"]["emailAddress"].split("@")[0]); print(*[p for p, v in d["projects"].items() if v.get("hasTrustDialogAccepted")], sep="\n")' <那台的 .claude.json>
   ```

   用打出来的、指向本仓库的那条路径：同一仓库经软链、挂载进来的另一条路径不算，别的路径起的 claude 会停在信任对话框。
2. 经 `remote-tmux` 登过去（它的第 1–4 步）。在那台 `ls` 核过本 skill 的目录：插件缓存的目录带版本号，各机装的版本不一样，本机的路径在那台可能不存在。
3. 在那台的远端 shell 里前台跑，`cd` 和命令写在同一条里：

   ```bash
   rrun.sh <socket> "$S" <host> 1900 'cd <信任路径> && git log -1 --format=%h && PUBLISH_HTML_MODEL=haiku bash <那台本 skill 目录>/scripts/publish.sh'
   ```

   这条 rrun 用 `run_in_background` 发，不在前台等（user 2026-12-08「以后不要前台等这个」）。打出的提交号要是刚提交的那个。`publish.sh` 要跑几分钟，退出时打出的就是报告，转给 user。远端 tmux 让它不随本地会话退出：不用 `setsid nohup`、日志文件，也不写等它退出的循环。
