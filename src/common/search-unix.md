<!-- markdownlint-disable-file MD041 -->
## 命令执行约定

### 搜索与查看文件

搜索文件名和文件内容时，优先使用 `rg "keyword"`、`rg --files`；当前环境没有安装 `rg` 时，再使用 `find`、`grep` 等替代命令。

读取文本文件、配置文件、Markdown、CSV、JSON、YAML、HTML、代码文件时，必须确保使用 UTF-8 环境，避免中文乱码。
