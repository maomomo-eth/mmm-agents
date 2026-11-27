<!-- markdownlint-disable-file MD041 -->
### Shell / 终端约定

PowerShell 中执行涉及中文或非 ASCII 文本的命令前，先设置 UTF-8：

```powershell
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$OutputEncoding = [System.Text.UTF8Encoding]::new()
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
```

`cmd` / `bat` 中使用 `chcp 65001 >nul` 和 `set "PYTHONUTF8=1"`，脚本结束前恢复原代码页。Windows PowerShell 5.1 的 `Set-Content`、`Out-File` 默认不是无 BOM 的 UTF-8，写文件优先使用 `[System.IO.File]::WriteAllText($path, $text, [System.Text.UTF8Encoding]::new($false))`。
