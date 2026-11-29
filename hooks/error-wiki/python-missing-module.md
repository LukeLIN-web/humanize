---
match: No module named '(numpy|scipy|pandas|PIL|pyarrow|h5py|yaml|matplotlib|sklearn|torch)
---
这个 python 没装这个包。项目自己的代码用项目自己的 venv；一次性读数不装包、不新建 venv，借一个已经装了它的：`ls -d .venv*/lib/python3*/site-packages/<包> {..,../..}/*/.venv*/lib/python3*/site-packages/<包> 2>/dev/null | head -3`，用列出的那个 venv 的 `bin/python` 重跑。
