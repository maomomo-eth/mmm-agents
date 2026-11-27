<!-- markdownlint-disable-file MD041 -->
### Shell / 终端约定

执行涉及文本处理的命令前，优先使用 UTF-8 环境。macOS 不保证提供 `C.UTF-8` 区域设置，使用 `en_US.UTF-8`：

```bash
export LANG=en_US.UTF-8
export LC_ALL=en_US.UTF-8
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
```
