<!-- markdownlint-disable-file MD041 -->
## Codex/API 配置读取规则

OpenClaw 高权限场景须先遵守安全实践中的红线授权要求；授权后按下列规则读取凭证，其他场景保持以下流程。

当任务需要调用 OpenAI、兼容 OpenAI 的接口、LLM API、图片生成 API 或其他需要 API Key 的脚本时：

1. 不要询问用户 baseURL 或 API Key。
2. 默认从 `~/.codex/config.toml` 读取 baseURL，从 `~/.codex/auth.json` 读取 API Key，读取时使用 UTF-8。
3. 用 `jq` 或脚本只提取所需字段并直接写入环境变量，不要用 `cat` 等命令把整个文件打印到终端或上下文。
4. 不要在终端输出、日志、回答或生成文件中暴露完整 API Key；需要确认时只说明是否已读取到。
5. 只有在配置文件不存在、格式错误、缺少字段或用户明确要求改用其他配置时，才询问用户。

```bash
export OPENAI_API_KEY="$(jq -r '.OPENAI_API_KEY // empty' "$HOME/.codex/auth.json")"
```
