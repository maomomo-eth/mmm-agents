<!-- markdownlint-disable-file MD041 -->
## Codex/API 配置读取规则

当任务需要调用 OpenAI、兼容 OpenAI 的接口、LLM API、图片生成 API 或其他需要 API Key 的脚本时：

1. 不要询问用户 baseURL 或 API Key。
2. 默认从 `$env:USERPROFILE\.codex\config.toml` 读取 baseURL，从 `$env:USERPROFILE\.codex\auth.json` 读取 API Key（`cmd` / `bat` 等价路径为 `%USERPROFILE%\.codex\`），读取时使用 UTF-8。
3. 用 `ConvertFrom-Json`、`jq` 或脚本只提取所需字段并直接写入环境变量，不要用 `type`、`cat`、`Get-Content` 等命令把整个文件打印到终端或上下文。
4. 不要在终端输出、日志、回答或生成文件中暴露完整 API Key；需要确认时只说明是否已读取到。
5. 只有在配置文件不存在、格式错误、缺少字段或用户明确要求改用其他配置时，才询问用户。

```powershell
$auth = Get-Content -Raw -Encoding UTF8 -LiteralPath "$env:USERPROFILE\.codex\auth.json" | ConvertFrom-Json
$env:OPENAI_API_KEY = $auth.OPENAI_API_KEY
```
