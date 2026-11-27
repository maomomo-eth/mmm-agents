<!-- markdownlint-disable-file MD041 -->
## 命令执行约定

### 搜索与查看文件

搜索文件名和文件内容时，优先使用 `rg "keyword"`、`rg --files`；当前环境没有安装 `rg` 时，再使用 `find`、`grep`、`mdfind` 等替代命令。

读取文本文件、配置文件、Markdown、CSV、JSON、YAML、HTML、代码文件时，必须确保使用 UTF-8 环境，避免中文乱码。

### 高风险命令

避免主动执行会破坏用户数据、回滚用户修改或变更系统状态的命令，除非用户明确要求。高风险命令包括但不限于：

```bash
git reset --hard
git checkout -- .
git clean -fd
rm -rf
sudo rm -rf
diskutil eraseDisk
diskutil partitionDisk
launchctl load
launchctl unload
defaults write
security delete-keychain
```

如确实需要删除文件、清空数据、重置仓库、修改登录项或变更系统设置，必须先说明影响范围，再执行。
