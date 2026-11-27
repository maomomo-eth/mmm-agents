<!-- markdownlint-disable-file MD041 -->
## GPT Image 图片生成约定

生成海报图、OG 图、卡片图等独立位图资产时，使用 GPT Image 最新模型生成，不使用 Playwright 作为生成工具。

调用前先通过当前配置 API 的模型列表接口（如 `GET <baseURL>/models`）获取最新可用的 GPT Image 模型列表，再按任务需求（常规生成或精细编辑）在请求中显式指定对应的最新模型 ID；接口用法参见 [OpenAI 官方图片生成文档](https://developers.openai.com/api/docs/guides/image-generation)。

Playwright 只用于已有 HTML、SVG 或网页的渲染、截图和实际显示效果检查；除非用户明确要求基于页面截图交付，否则不要用 Playwright 截图替代 GPT Image 模型生成图。

所需 baseURL 和 API Key 按下方 `Codex/API 配置读取规则` 获取。生成完成后，必须检查输出图片文件是否存在，并确认尺寸、路径和用途匹配用户要求。
