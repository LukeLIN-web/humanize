---
match: ^[\w./ -]*: error: (argument |unrecognized arguments|the following arguments are required|invalid choice)|^(error|Error): (unknown (command|option|flag) |unrecognized argument|unexpected argument)
---
参数写错了。别换个写法再猜：先跑 `<命令> --help`（子命令有自己的，`<命令> <子命令> --help`），照它的格式改。
