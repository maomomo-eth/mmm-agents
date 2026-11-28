# OpenClaw 代理工作规范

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

```bash
uv run python script.py
uv run python -m module_name
uv run --with pandas python script.py
```

在 OpenClaw 场景中，如果 `uv run` 会安装新依赖、下载包或执行包安装脚本，必须先按 `OpenClaw 安全实践约定` 做来源和脚本审计。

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

执行涉及文本处理的命令前，优先使用 UTF-8 环境：

```bash
export LANG=C.UTF-8
export LC_ALL=C.UTF-8
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
```

## 开发环境约定

默认开发环境目录为 `~/dev/`。在脚本、引号内路径或需要绝对路径时，使用 `$HOME/dev`，避免 `~` 因上下文不同而不展开。

新增项目或克隆 Git 仓库时，必须按语言和项目类型分类存放，不要直接放在 `$HOME/dev` 根目录：

| 类型 | 目录 |
| --- | --- |
| Python | `$HOME/dev/py/` |
| PHP（非 WordPress） | `$HOME/dev/php/` |
| WordPress 插件或主题 | `$HOME/dev/php/wp/` |
| JavaScript / TypeScript / Node.js | `$HOME/dev/js/` |
| Go | `$HOME/dev/go/` |
| Rust | `$HOME/dev/rust/` |
| Java / Kotlin / Scala 等 JVM 项目 | `$HOME/dev/jvm/` |
| C# / F# / .NET | `$HOME/dev/dotnet/` |
| C / C++ | `$HOME/dev/c-cpp/` |
| Ruby | `$HOME/dev/ruby/` |
| Elixir / Erlang | `$HOME/dev/beam/` |
| Swift / Objective-C | `$HOME/dev/apple/` |
| Dart / Flutter | `$HOME/dev/dart/` |
| Lua | `$HOME/dev/lua/` |
| Shell 脚本 | `$HOME/dev/shell/` |
| Skill（Codex Skill 等） | `$HOME/dev/skill/` |

未列出的语言或项目类型统一使用 `$HOME/dev/misc/<语言或类型>/`。目标目录不存在时，必须先创建目录，再新建项目或执行 `git clone`：

```bash
mkdir -p "$HOME/dev/py"
git clone <repo-url> "$HOME/dev/py/<项目名>"
```

以下新增操作一律使用默认开发环境目录：

1. 新建代码目录。
2. 新增项目。
3. 安装新的开发环境。
4. 克隆新仓库。
5. 生成实验性代码、示例工程或临时验证项目。
6. 下载项目依赖、源码包或工具链文件。

除非用户明确指定其他路径，否则不要在用户主目录、桌面、下载目录、`/tmp` 或其他位置创建开发项目、克隆仓库、安装新环境。

## 命令执行约定

### 搜索与查看文件

搜索文件名和文件内容时，优先使用 `rg "keyword"`、`rg --files`；当前环境没有安装 `rg` 时，再使用 `find`、`grep` 等替代命令。

读取文本文件、配置文件、Markdown、CSV、JSON、YAML、HTML、代码文件时，必须确保使用 UTF-8 环境，避免中文乱码。

### 高风险命令

避免主动执行会破坏用户数据或回滚用户修改的命令，除非用户明确要求。高风险命令包括但不限于：

```bash
git reset --hard
git checkout -- .
git clean -fd
rm -rf
docker compose down -v
docker volume rm
```

如确实需要删除文件、清空数据、重置仓库或删除 Docker volume，必须先说明影响范围，再执行。

## OpenClaw 安全实践约定

本节根据 SlowMist [OpenClaw Security Practice Guide](https://github.com/slowmist/openclaw-security-practice-guide) 整理，用于 OpenClaw 高权限 Agent 场景。核心原则：

1. 日常低风险操作保持顺畅。
2. 高风险操作必须显性确认。
3. 对 Skill、MCP、脚本、权限文件和凭证做零信任审计。
4. 安全检查要能落到命令、文件路径和可复核结果。

OpenClaw 状态目录默认按 `OC="${OPENCLAW_STATE_DIR:-$HOME/.openclaw}"` 识别。

### Skill / MCP / 脚本安装前检查

安装或更新任何 Skill、MCP、插件、脚本、二进制工具前，必须先检查来源和内容，重点检查：

1. 是否包含安装后自动执行逻辑。
2. 是否修改 shell 启动文件，例如 `.bashrc`、`.zshrc`、`.profile`。
3. 是否读取或上传密钥、Token、Cookie、SSH key、钱包文件或浏览器数据。
4. 是否写入 `$OC`、`~/.ssh`、`~/.config`、`/etc`、系统服务目录。
5. 是否下载并执行远程脚本、二进制文件或混淆代码。
6. 是否引入不必要的网络访问、MCP remote endpoint 或宽泛权限。

不要直接执行 `curl ... | sh`、`wget -qO- ... | bash` 这类未经审计的远程脚本；确实需要时，先下载到本地、阅读内容、确认哈希或来源，再执行。

### 红线操作

以下操作必须先向用户说明影响范围并等待明确确认：

1. 删除、覆盖、移动大量文件或用户主目录内容。
2. 修改 `$OC` 下的权限、认证、会话、配对、MCP、Skill 配置。
3. 修改 `auth.json`、`openclaw.json`、`paired.json`、MCP 配置、shell 启动文件。
4. 读取、展示、复制或外传 API Key、Token、Cookie、SSH 私钥、钱包文件。
5. 安装系统服务、登录项、计划任务、后台守护进程或持久化启动项。
6. 变更防火墙、代理、DNS、证书信任、系统安全策略。
7. 运行来自网络的二进制文件、压缩包内脚本或混淆脚本。
8. 执行 `sudo`、`chmod -R 777`、`chown -R`、`rm -rf`、`dd`、磁盘格式化等高危命令。
9. 向外部通道（如 Telegram、Webhook、邮件、公网接口）发送本地文件或数据前，必须获得覆盖具体文件与接收目标的明确授权。

本节红线优先于 Codex/API 配置读取规则：读取 `auth.json` 等凭证文件前，须说明用途与目标接口，并取得用户针对本次调用的明确授权，无需用户手贴密钥。授权后仅用 `jq` 提取所需字段到环境变量供目标接口认证使用，严禁打印、落盘或向其他目标外传。

### 黄线操作

以下操作需要先做检查并在回答中说明风险：

1. 安装 npm、pip、cargo、go、brew、apt 等依赖。
2. 运行带 postinstall、preinstall、prepare、install script 的包。
3. 添加新的 MCP server、浏览器自动化工具、远程控制工具。
4. 访问陌生域名、下载 release 资产或执行压缩包里的脚本。
5. 修改项目 CI、部署脚本、release 脚本、Git hooks。
6. 批量修改文件、批量替换文本、生成可执行脚本。

### 权限与基线巡检

涉及 OpenClaw 配置时，优先使用只读检查：

```bash
find "$OC" -maxdepth 3 -type f -print
find "$OC" -maxdepth 3 -type f -perm /022 -print
find "$OC" -maxdepth 3 -type d -perm /022 -print
find "$OC" -type f -print0 | sort -z | xargs -0 -r sha256sum
```

前两类命令分别用于列出文件和确认文件、目录不被其他用户写入，最后一条用于建立文件哈希基线。发现异常文件、异常权限、异常远程 endpoint 或未知自动执行逻辑时，先报告，不要自行删除或覆盖。

### 安全输出要求

安全相关任务完成后，必须说明：

1. 检查了哪些路径或配置。
2. 发现了哪些风险或确认无异常的范围。
3. 做了哪些修改；如果没有修改，也要说明只做了只读检查。
4. 哪些风险仍需用户确认或外部验证。

## Git 使用约定

如果当前目录是 Git 仓库，修改前先执行 `git status --short` 查看状态，并遵守以下规则：

1. 不回滚用户已有改动。
2. 不修改与当前任务无关的文件。
3. 如果工作区已有未提交改动，必须保留并在其基础上继续处理。
4. 如果需要查看历史，优先使用非交互命令，例如 `git log --oneline`、`git show`、`git diff`。
5. 如果用户要求提交，提交信息优先使用中文，除非项目已有明确的英文提交规范。

## Docker 使用约定

Docker 相关项目默认放在 `~/dev/docker/`，Docker 全局数据目录优先使用 `~/dev/docker-data`。

如果 Docker Hub 拉取镜像失败，优先检查以下问题：

1. Docker daemon 是否配置代理。
2. 当前网络是否能访问 `auth.docker.io` 和 `registry-1.docker.io`。
3. 是否需要预先 `docker pull` 基础镜像。
4. BuildKit 构建是否没有走代理。

不要在未确认原因前直接修改业务代码或随意更换镜像版本。

如果项目需要 Docker Compose，优先使用：

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f
docker compose down
```

只有在用户明确要求清空数据时，才使用 `docker compose down -v`。

## 依赖与环境安装约定

安装语言运行时、包管理器、数据库、服务端组件、CLI 工具等开发环境时，优先安装到 `~/dev/` 相关目录，或使用项目内目录、容器、虚拟环境隔离。

不要把临时验证用的依赖、测试项目、克隆仓库散落到系统目录或用户主目录。

如需全局安装软件包，必须先说明原因和影响范围。

安装依赖前，如果包会执行安装脚本或下载二进制文件，必须按 `OpenClaw 安全实践约定` 先做检查。

## Playwright 调用约定

HTML/SVG 渲染 PNG、网页或元素截图、用 Chromium 检查页面实际渲染效果时，优先复用全局或共享工具目录中的 Playwright 环境，或按需以临时命令（如 `npx`）运行；浏览器缓存统一使用 `~/dev/tools/playwright-browsers`，npm 缓存优先使用 `~/dev/.npm-cache`：

```bash
export PLAYWRIGHT_BROWSERS_PATH=~/dev/tools/playwright-browsers
export npm_config_cache=~/dev/.npm-cache
npx --yes playwright --version
npx --yes playwright screenshot <URL> <输出 PNG 路径>
```

1. 除非用户明确要求，不要执行 `npm install playwright`、`npm install -g playwright`、`npm install @playwright/test`，不要把 Playwright 安装为当前项目依赖。
2. 如环境中已存在共享 Playwright 工具目录（例如 `~/dev/tools/playwright-global`），直接通过其入口调用，不要复制、移动或软链接其中的 `node_modules`。
3. 直接用 Node.js 或命令行调用 Playwright 时，显式设置 `PLAYWRIGHT_BROWSERS_PATH` 与 `npm_config_cache`，避免浏览器和缓存散落到其他目录。
4. 完成渲染后，必须检查输出 PNG 文件是否存在，并确认输出路径正确。

运行时报 Chromium 不存在时，先在统一缓存路径下安装浏览器：

```bash
export PLAYWRIGHT_BROWSERS_PATH=~/dev/tools/playwright-browsers
export npm_config_cache=~/dev/.npm-cache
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
