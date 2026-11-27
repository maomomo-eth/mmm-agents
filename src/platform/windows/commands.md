<!-- markdownlint-disable-file MD041 -->
## 命令执行约定

### 搜索与查看文件

搜索文件名和文件内容时，优先使用 `rg "keyword"`、`rg --files`；当前环境没有安装 `rg` 时，再使用 `Get-ChildItem`、`Select-String` 等替代命令。

读取文本文件、配置文件、Markdown、CSV、JSON、YAML、HTML、代码文件时，必须显式使用 UTF-8，例如 `Get-Content -Encoding UTF8 -LiteralPath .\file.md`；命令会输出中文时，先按上方 `Shell / 终端约定` 设置控制台编码。

### 高风险命令

避免主动执行会破坏用户数据或回滚用户修改的命令，除非用户明确要求。高风险命令包括但不限于：

```text
git reset --hard
git checkout -- .
git clean -fd
Remove-Item -Recurse -Force
del /s /q
rmdir /s /q
```

如确实需要删除文件、清空数据或重置仓库，必须先说明影响范围，再执行。
