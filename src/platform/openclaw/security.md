<!-- markdownlint-disable-file MD041 -->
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
