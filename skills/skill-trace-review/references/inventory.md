# 清点（约每四轮一次）

在项目 checkout 里跑（它的 `.claude/skills` 和 `.claude/settings*.json` 也算进去）：

```bash
python3 <本 skill>/scripts/extract.py <run>/inventory --list --days 30
python3 <本 skill>/scripts/inventory.py installs <run>/inventory/skills.tsv > <run>/inventory/installs.tsv
```

`installs.tsv` 每个 skill 一行：状态（`unused`、`off`、`used`）、30 天调用和按路径读、description 字节（每个会话的 skill 清单都列它）、正文字节、哪几台的 `~/.claude/skills` 链了它、哪里关了它、项目链、插件、路径。

报告里单起「清点」一节，列三类，交 user 定，不自己关、不自己删链：

- `unused`：30 天没调用、也没被按路径读，又没在各处关掉。
- 功能重叠：description 讲同一件事的几个（读它们的 description 判），写建议留哪个。
- 装得不齐：30 天里用过，但有的出卡主机上既没链进 `~/.claude/skills`，也不走项目链或插件。

每条写建议（关掉、并进哪个、补链到哪几台）和不动的代价，清点做完就照 SKILL.md 第 5 节「当场问」发给 user，不等收尾。

user 定了关的：每台的 `~/.claude/settings.json` 先备份，用 python 合并，在 `skillOverrides` 里设 `"off"`，删掉那一项就恢复。插件里的 skill 不受 `skillOverrides` 管（官方 skills 文档：「Plugin skills are not affected by `skillOverrides`」），要从模型的清单里拿掉，只能在插件仓库里给它的 frontmatter 加 `disable-model-invocation: true`；这会改到每个装这个插件的人，先问 user。
