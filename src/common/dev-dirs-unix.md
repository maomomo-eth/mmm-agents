<!-- markdownlint-disable-file MD041 -->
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
