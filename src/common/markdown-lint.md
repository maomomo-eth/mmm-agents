<!-- markdownlint-disable-file MD041 -->
## Markdown 文档规范与校验

新增、修改或输出完整 Markdown 文档（`.md`、`.markdown`）后，必须使用 [markdownlint-cli2](https://github.com/DavidAnson/markdownlint-cli2) 检查结构与格式；中文文章、教程、博客、知识库等面向阅读的内容，还必须使用 [lint-md](https://github.com/lint-md/cli) 检查中英文空格、数字空格、中文标点等排版问题。全部检查通过后再交付；项目已规定校验工具、脚本和配置时，优先遵循项目约定。

### 校验要求

1. 文档使用 UTF-8 编码，标题层级连续，通常只保留一个一级标题；标题、段落、列表、代码块之间保留必要空行，代码块标明语言或内容类型。
2. 中文 Markdown 使用 `**加粗**` 时，若加粗内容的首尾字符是标点、符号或反引号（如 `“”`、`（）`、`` ` ``、`$`、`%`、`+`/`-`），禁止让 `**` 直接紧贴文字、数字或中文标点；优先将外围标点移到 `**` 外侧（如 `“**重点**”`），或给 `**...**` 外侧加空格（如 `是 **“重点”** 的`、`达到 **+30%** 收益`）。
3. 优先使用项目已有的 `.markdownlint-cli2.*`、`.markdownlint.*`、`.lintmdrc` 配置和校验脚本；配置缺失时按下方默认配置在项目根目录创建，已有配置缺少默认字段时合并并保留其他字段（规则写在 `.markdownlint-cli2.*` 的 `config` 对象中时合并到该对象），其余规则使用工具默认值。不要为关闭行长检查而禁用其他规则。
4. 校验必须覆盖本次新增或修改的全部 Markdown 文件；仅在对话中交付完整文档时，通过标准输入检查最终正文。
5. 退出码为 `0` 且错误数为 `0` 才算通过；未匹配到文件、文件被忽略或工具执行失败都不算通过。
6. 可用 `--fix` 自动修复，但必须检查修改结果，并在全部修复后重新运行所有适用检查；不得为通过校验随意关闭规则、忽略目标文件或修改项目配置。
7. 工具缺失时用 `npx --yes markdownlint-cli2`、`npx --yes @lint-md/cli` 临时运行，缓存遵循开发目录约定，不为校验文档全局安装或新增项目依赖。
8. 交付时简要说明各项校验的命令和结果；因环境或网络原因无法完成时，必须明确说明原因和未验证范围，不得声称已通过。

### 默认配置与命令

默认不限制行长，不为满足固定行宽强制拆分段落、链接或命令。`.markdownlint.json`：

```json
{ "MD013": false }
```

`.lintmdrc`：

```json
{ "rules": { "no-long-code": 0 } }
```

在项目根目录执行时工具会自动读取配置；在其他目录执行或使用标准输入时，用 `--config` 显式指定实际配置路径：

```text
markdownlint-cli2 --config ".markdownlint.json" "文档.md"
markdownlint-cli2 --config ".markdownlint.json" --fix "文档.md"
markdownlint-cli2 --config ".markdownlint.json" -
lint-md --config ".lintmdrc" "中文文章.md"
lint-md --config ".lintmdrc" "中文文章.md" --fix
lint-md --config ".lintmdrc" --stdin
```
