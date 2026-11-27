<!-- markdownlint-disable-file MD041 -->
### Python 约定

执行 Python 脚本、临时片段、工具脚本或需要依赖隔离的命令时，优先使用 `uv run`，不要直接使用系统 `python`：

```powershell
uv run python .\script.py
uv run python -m module_name
uv run --with pandas python .\script.py
```
