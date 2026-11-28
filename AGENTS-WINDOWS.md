# Windows 代理工作规范

<!-- 本文件由 build.sh 根据 src/ 生成，请修改 src/ 后重新运行 bash build.sh，不要直接编辑。 -->

## 通用沟通与输出规则

任何时候与用户沟通、分析问题、解释方案时，都使用中文。

文档、代码、注释中尽量使用中文。除非以下情况，否则不要主动切换为英文：

1. 用户明确要求使用英文或其他语言。
2. 第三方 API、命令、配置项、错误信息、库名、函数名、变量名必须保留英文。
3. 技术术语使用英文更准确时，可以保留英文，但解释应使用中文。

### 命名、提示与注释约定

1. 函数名使用英文，便于维护，也便于 Codex 和其他工具理解代码意图。
2. 错误提示可以使用中文，优先让最终用户容易理解。
3. 用户帮助说明使用中文，包括命令说明、界面提示、README 中面向用户的使用说明等。
4. 代码注释使用中文，除非注释中必须引用第三方 API、配置项、错误码、函数名、变量名或英文技术术语。

## 文件编码与读写规则

执行任何文件处理、脚本运行、批量替换、生成文件、读取配置、读取 markdown、读取 CSV/JSON/YAML/TXT/HTML/代码文件时，
必须优先使用 UTF-8，避免系统默认编码导致乱码。

### 强制要求

1. 默认假设文本文件编码为 UTF-8。
2. 读取文件时必须显式指定 UTF-8，不要依赖系统默认编码。
3. 写入文件时必须显式指定 UTF-8。
4. 只有在 UTF-8 读取失败时，才允许尝试其他编码或做编码检测。
5. 如果文件已有 BOM，读取 CSV 或文本时优先兼容 UTF-8 BOM。
6. 修改已有文件时，尽量保持原有换行风格；无法判断时使用 LF。
7. 执行命令前，如涉及中文、日文、emoji 或非 ASCII 字符，必须确保终端环境使用 UTF-8。
8. 不要先用默认编码尝试再失败重试；第一次就使用 UTF-8。

### 工作方式

如果任务涉及读写文件，先检查将要使用的脚本或命令是否显式指定 UTF-8。若没有，先修正为 UTF-8 后再执行。
优先避免乱码，而不是等乱码报错后再修复。

### Python 约定

执行 Python 脚本、临时片段、工具脚本或需要依赖隔离的命令时，优先使用 `uv run`，不要直接使用系统 `python`：

```powershell
uv run python .\script.py
uv run python -m module_name
uv run --with pandas python .\script.py
```

普通文本读写（兼容已有 BOM）：

```python
from pathlib import Path

text_path = Path("notes.txt")
text = text_path.read_text(encoding="utf-8-sig")
text_path.write_text(text, encoding="utf-8", newline="\n")
```

JSON 读取：

```python
import json

with open("config.json", "r", encoding="utf-8-sig") as f:
    data = json.load(f)
```

CSV 读取（pandas）：

```python
import pandas as pd

df = pd.read_csv("data.csv", encoding="utf-8-sig")
```

### Node.js 约定

```js
const fs = require("fs");

const text = fs.readFileSync(path, "utf8");
fs.writeFileSync(path, text, "utf8");
```

### Shell / 终端约定

PowerShell 中执行涉及中文或非 ASCII 文本的命令前，先设置 UTF-8：

```powershell
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$OutputEncoding = [System.Text.UTF8Encoding]::new()
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
```

`cmd` / `bat` 中使用 `chcp 65001 >nul` 和 `set "PYTHONUTF8=1"`，脚本结束前恢复原代码页。Windows PowerShell 5.1 的 `Set-Content`、`Out-File` 默认不是无 BOM 的 UTF-8，写文件优先使用 `[System.IO.File]::WriteAllText($path, $text, [System.Text.UTF8Encoding]::new($false))`。

## 开发环境约定

默认使用环境变量 `DEV_ROOT` 作为开发根目录（默认值为 `C:\dev`，可通过 `deploy-agents.bat --dev-root` 配置）。涉及开发目录、工具目录、脚本路径、浏览器缓存、项目示例路径时，优先基于 `DEV_ROOT` 拼接路径，不要反复写死 `C:\dev`；只有确认 `DEV_ROOT` 不存在或用户明确要求时，才回退到 `C:\dev`。

命令示例默认使用 PowerShell 写法 `$env:DEV_ROOT`；只有标注为 `bat` 的代码块才使用 `%DEV_ROOT%`。

新增项目或克隆 Git 仓库时，必须按语言和项目类型分类存放，不要直接放在 `$env:DEV_ROOT` 根目录：

| 类型 | 目录 |
| --- | --- |
| Python | `$env:DEV_ROOT\py\` |
| PHP（非 WordPress） | `$env:DEV_ROOT\php\` |
| WordPress 插件或主题 | `$env:DEV_ROOT\php\wp\` |
| JavaScript / TypeScript / Node.js | `$env:DEV_ROOT\js\` |
| Go | `$env:DEV_ROOT\go\` |
| Rust | `$env:DEV_ROOT\rust\` |
| Java / Kotlin / Scala 等 JVM 项目 | `$env:DEV_ROOT\jvm\` |
| C# / F# / .NET | `$env:DEV_ROOT\dotnet\` |
| C / C++ | `$env:DEV_ROOT\c-cpp\` |
| Ruby | `$env:DEV_ROOT\ruby\` |
| Elixir / Erlang | `$env:DEV_ROOT\beam\` |
| Swift / Objective-C | `$env:DEV_ROOT\apple\` |
| Dart / Flutter | `$env:DEV_ROOT\dart\` |
| Lua | `$env:DEV_ROOT\lua\` |
| Shell 脚本 | `$env:DEV_ROOT\shell\` |
| Skill（Codex Skill 等） | `$env:DEV_ROOT\skill\` |

未列出的语言或项目类型统一使用 `$env:DEV_ROOT\misc\<语言或类型>\`。目标目录不存在时，必须先创建目录，再新建项目或执行 `git clone`：

```powershell
$projectRoot = Join-Path $env:DEV_ROOT "py"
New-Item -ItemType Directory -Force -Path $projectRoot | Out-Null
git clone <repo-url> (Join-Path $projectRoot "<项目名>")
```

以下新增操作一律使用默认开发环境目录：

1. 新建代码目录。
2. 新增项目。
3. 安装新的开发环境。
4. 克隆新仓库。
5. 生成实验性代码、示例工程或临时验证项目。
6. 下载项目依赖、源码包或工具链文件。

除非用户明确指定其他路径，否则不要在用户主目录、桌面、下载目录、临时目录或其他位置创建开发项目、克隆仓库、安装新环境。切换到开发目录时，PowerShell 使用 `Set-Location -LiteralPath $env:DEV_ROOT`，`cmd` / `bat` 使用 `cd /d "%DEV_ROOT%"`。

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

## Git 使用约定

如果当前目录是 Git 仓库，修改前先执行 `git status --short` 查看状态，并遵守以下规则：

1. 不回滚用户已有改动。
2. 不修改与当前任务无关的文件。
3. 如果工作区已有未提交改动，必须保留并在其基础上继续处理。
4. 如果需要查看历史，优先使用非交互命令，例如 `git log --oneline`、`git show`、`git diff`。
5. 如果用户要求提交，提交信息优先使用中文，除非项目已有明确的英文提交规范。

## Windows 容器约定

Windows 不默认假设已经配置 Docker。除非用户明确要求安装或使用 Docker，否则先检查环境中是否已有可用容器运行时；未确认前，不要主动执行 Docker / Docker Compose 命令，也不要按 Docker 方案改造项目。

如果项目文档只提供 Docker 方案，优先寻找可直接运行的方式；确实无法绕开时，先说明依赖 Docker 的原因和影响，再等待用户确认。

## 依赖与环境安装约定

安装语言运行时、包管理器、数据库、服务端组件、CLI 工具等开发环境时，优先安装到 `DEV_ROOT` 相关目录，或使用项目内目录、虚拟环境隔离。

不要把临时验证用的依赖、测试项目、克隆仓库散落到用户主目录、桌面、下载目录或临时目录。

如需全局安装软件包，必须先说明原因和影响范围。

## Playwright 调用约定

HTML/SVG 渲染 PNG、网页或元素截图、用 Chromium 检查页面实际渲染效果时，优先复用全局或共享工具目录中的 Playwright 环境，或按需以临时命令（如 `npx`）运行；浏览器缓存统一使用 `$env:DEV_ROOT\tools\playwright-browsers`，npm 缓存优先使用 `$env:DEV_ROOT\.npm-cache`。

PowerShell 示例：

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = "${env:DEV_ROOT}\tools\playwright-browsers"
$env:npm_config_cache = "${env:DEV_ROOT}\.npm-cache"
npx --yes playwright screenshot "<URL>" "<PNG 路径>"
```

`cmd` / `bat` 示例：

```bat
set "PLAYWRIGHT_BROWSERS_PATH=%DEV_ROOT%\tools\playwright-browsers"
set "npm_config_cache=%DEV_ROOT%\.npm-cache"
npx --yes playwright screenshot "<URL>" "<PNG 路径>"
```

1. 除非用户明确要求，不要执行 `npm install playwright`、`npm install -g playwright`、`npm install @playwright/test`，不要把 Playwright 安装为当前项目依赖。
2. 如环境中已存在共享 Playwright 工具目录（例如 `$env:DEV_ROOT\tools\playwright-global`），直接通过其入口调用，不要复制、移动或软链接其中的 `node_modules`。
3. 直接用 Node.js 或命令行调用 Playwright 时，显式设置 `PLAYWRIGHT_BROWSERS_PATH` 与 `npm_config_cache`，避免浏览器和缓存散落到其他目录。
4. 完成渲染后，必须检查输出 PNG 文件是否存在，并确认输出路径正确。

运行时报 Chromium 不存在时，先在统一缓存路径下安装浏览器（`cmd` 中用 `set "变量=值"` 等价设置）：

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = "${env:DEV_ROOT}\tools\playwright-browsers"
$env:npm_config_cache = "${env:DEV_ROOT}\.npm-cache"
npx --yes playwright install chromium
```

## GPT Image 图片生成约定

生成海报图、OG 图、卡片图等独立位图资产时，使用 GPT Image 最新模型生成，不使用 Playwright 作为生成工具。

调用前先通过当前配置 API 的模型列表接口（如 `GET <baseURL>/models`）获取最新可用的 GPT Image 模型列表，再按任务需求（常规生成或精细编辑）在请求中显式指定对应的最新模型 ID；接口用法参见 [OpenAI 官方图片生成文档](https://developers.openai.com/api/docs/guides/image-generation)。

Playwright 只用于已有 HTML、SVG 或网页的渲染、截图和实际显示效果检查；除非用户明确要求基于页面截图交付，否则不要用 Playwright 截图替代 GPT Image 模型生成图。

所需 baseURL 和 API Key 按下方 `Codex/API 配置读取规则` 获取。生成完成后，必须检查输出图片文件是否存在，并确认尺寸、路径和用途匹配用户要求。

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

## 输出与沟通约定

回答用户时遵守以下顺序：

1. 先给出结论。
2. 再给出可直接执行的命令或已完成的修改。
3. 简要说明关键原因。
4. 如有风险、限制或未完成事项，明确指出。

输出应当简洁、具体、可执行，避免无关长篇解释。任务涉及代码修改时，完成后说明修改了哪些文件、解决了什么问题、是否已运行验证命令；未验证时说明原因。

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
