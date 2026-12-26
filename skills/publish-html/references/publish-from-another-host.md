# 从登着名单里账号的机器发

这台登的账号不在 `allow_accounts` 里、`publish.py` 又列出了要发的页时照这里做，不等 user 说（user 2026-12-08「以后 publish html 可以这么发」）。页面先提交。

1. 用 `publish.py` 打出的主机和命令，打出几台就任选一台。它说没有机器登着名单里的账号时，这次不发，把它打出的各机账号报给 user。
2. 经 `remote-tmux` 登过去（它的第 1–3 步，再照它 `references/remote-agent.md` 开远端 tmux）。
3. 在那台的远端 shell 里前台跑打出的命令：

   ```bash
   rrun.sh <socket> "$S" <host> 1900 '<打出的命令>'
   ```

   这条 rrun 用 `run_in_background` 发，不在前台等（user 2026-12-08）。打出的提交号要是刚提交的那个。`publish.sh` 要跑几分钟，退出时打出的就是那边会话的回复，转给 user。远端 tmux 让它不随本地会话退出：不用 `setsid nohup`、日志文件，也不写等它退出的循环。
