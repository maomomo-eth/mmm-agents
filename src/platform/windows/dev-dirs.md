<!-- markdownlint-disable-file MD041 -->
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
