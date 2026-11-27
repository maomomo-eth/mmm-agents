# mmm-agents 多平台 AGENTS.md 配置模板

用于统一维护 Linux、macOS、Windows 和 OpenClaw 的 Codex 及 Gemini / Antigravity / Antigravity-ACP 全局指令。规则按模块存放在 `src/`，由 [build.sh](build.sh) 拼接生成根目录的 4 份 `AGENTS-*.md`；部署脚本默认同时在 Codex（`~/.codex/AGENTS.md`）与 Gemini / Antigravity（`~/.gemini/config/AGENTS.md`）第一行写入对应文件的 `@绝对路径` 引入，并可通过 `--only-codex` / `--only-gemini` / `--no-codex` / `--no-gemini` 单独控制。

仓库地址：`https://github.com/maomomo-eth/mmm-agents.git`

## 一、快速开始（一键部署）

建议将仓库放在“配置目录”而非 `~/dev` 内部（例如 Linux / macOS 放在 `$HOME/mmm-agents`，Windows 放在 `C:\dev\mmm-agents`），避免开发盘未挂载或软链接调整影响全局指令；也可以按需放到其他路径（移动仓库后需重新运行部署脚本）。

### Linux

```bash
git clone https://github.com/maomomo-eth/mmm-agents.git "$HOME/mmm-agents"
cd "$HOME/mmm-agents"
bash deploy-agents.sh --profile AGENTS-LINUX.md
```

如果真实开发盘不在 `~/dev`（例如 `/mnt/data/dev`），可指定 `DEV_ROOT`；当 `~/dev` 不存在时，脚本会自动创建软链接 `~/dev -> /mnt/data/dev`：

```bash
DEV_ROOT="/mnt/data/dev" bash deploy-agents.sh --profile AGENTS-LINUX.md
```

### macOS

脚本会自动识别 macOS 并默认选用 `AGENTS-MAC.md`：

```bash
git clone https://github.com/maomomo-eth/mmm-agents.git "$HOME/mmm-agents"
cd "$HOME/mmm-agents"
bash deploy-agents.sh
```

### OpenClaw

```bash
git clone https://github.com/maomomo-eth/mmm-agents.git "$HOME/mmm-agents"
cd "$HOME/mmm-agents"
export OPENCLAW_STATE_DIR="$HOME/.openclaw"  # 请同步写入 ~/.bashrc 或 ~/.zshrc
bash deploy-agents.sh --profile AGENTS-OPENCLAW.md
```

### Windows

`deploy-agents.bat` 依赖同目录的 `deploy-agents.ps1` 完成安全写入和环境变量持久化，复制或移动脚本时请一并保留。

```bat
git clone https://github.com/maomomo-eth/mmm-agents.git C:\dev\mmm-agents
cd /d C:\dev\mmm-agents
deploy-agents.bat --profile AGENTS-WINDOWS.md --dev-root C:\dev
```

### 检查安装结果

```bash
# Linux / macOS / OpenClaw
head -n 10 "$HOME/.codex/AGENTS.md" "$HOME/.gemini/config/AGENTS.md"
```

```powershell
# Windows PowerShell
Get-Content -Encoding UTF8 -LiteralPath "$env:USERPROFILE\.codex\AGENTS.md" -TotalCount 10
Get-Content -Encoding UTF8 -LiteralPath "$env:USERPROFILE\.gemini\config\AGENTS.md" -TotalCount 10
```

## 二、日常使用（更新、切换与卸载）

1. **日常更新规则**：因为 `AGENTS.md` 引入的是仓库内文件的绝对路径，平时直接拉取即可生效，无需重跑部署脚本：

   ```bash
   cd "$HOME/mmm-agents" && git pull --ff-only
   ```

2. **切换版本或仅部署单端**（加 `--no-git-pull` 跳过拉取）：

   ```bash
   bash "$HOME/mmm-agents/deploy-agents.sh" --no-git-pull --profile AGENTS-OPENCLAW.md
   bash "$HOME/mmm-agents/deploy-agents.sh" --no-git-pull --only-gemini   # 仅更新 Gemini / Antigravity
   ```

3. **预览与卸载**（Unix）：

   ```bash
   bash "$HOME/mmm-agents/deploy-agents.sh" --dry-run    # 只预览变更，不改动目标文件
   bash "$HOME/mmm-agents/deploy-agents.sh" --uninstall  # 同时移除 Codex 与 Gemini 中指向当前仓库的 @ 引入行
   ```

4. **移动仓库位置**：先在旧目录执行 `--uninstall`（Windows 需手动删除旧 `@` 引入行），移动后再在新目录重新部署。

> **注意：`AGENTS.override.md` 优先级更高**
> 如果 `CODEX_HOME` 中存在 `AGENTS.override.md`，Codex 会优先读取它并忽略 `AGENTS.md`。部署脚本检测到该文件时会发出警告；遇到规则未生效时，请先检查是否误留了 `AGENTS.override.md`。

## 三、可用版本与目录结构

| 产物文件 | 适用场景 | 核心差异 |
| --- | --- | --- |
| `AGENTS-LINUX.md` | Linux | 默认开发目录 `~/dev`，含 Docker、Playwright 与 GPT Image 约定 |
| `AGENTS-MAC.md` | macOS | 接近 Linux 版，增加 `mdfind`、Homebrew、`en_US.UTF-8` 与非默认容器提醒 |
| `AGENTS-OPENCLAW.md` | OpenClaw | 接近 Linux 版，增加 SlowMist 安全实践与外发/依赖审计 |
| `AGENTS-WINDOWS.md` | Windows | 使用 `DEV_ROOT=C:\dev`、PowerShell / `bat` 双写法与 Windows 容器/Playwright 约定 |

仓库结构如下：

```text
src/common/            # 各平台共用的规则模块
src/platform/<平台>/   # 平台专属模块与 manifest.txt（模块拼接顺序）
build.sh               # 按清单拼接生成根目录的 AGENTS-*.md
AGENTS-*.md            # 生成产物（供部署脚本直接引入，勿直接编辑）
```

## 四、常用参数与环境变量

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AGENTS_PROFILE` | Linux `AGENTS-LINUX.md`，macOS `AGENTS-MAC.md`，Windows `AGENTS-WINDOWS.md` | 要引入的配置文件名 |
| `AGENT_REPO_DIR` | 部署脚本所在目录 | 仓库根目录 |
| `CODEX_HOME` | Unix `~/.codex`，Windows `%USERPROFILE%\.codex` | Codex 配置目录 |
| `GEMINI_CONFIG_DIR` | Unix `~/.gemini/config`，Windows `%USERPROFILE%\.gemini\config` | Gemini / Antigravity / Antigravity-ACP 配置目录 |
| `DEV_ROOT` | Unix `~/dev`，Windows `C:\dev` | 默认开发根目录 |
| `OPENCLAW_STATE_DIR` | `~/.openclaw` | OpenClaw 运行时读取，需在 shell 配置中持久设置 |

部署脚本默认会记录环境变量（Unix 在启用 Codex 时写入 `~/.codex/agent-env.sh`，Windows 写入用户级环境变量），如不需要可分别传入 `--no-env-file` 或 `--no-env-write`。

### 脚本参数速查

`deploy-agents.sh`（Linux / macOS / OpenClaw）：

- `--profile <文件名>`：指定要安装的 `AGENTS-*.md`
- `--repo-dir <目录>`：指定仓库目录
- `--codex-home <目录>`：指定 Codex 配置目录
- `--gemini-config-dir <目录>`：指定 Gemini / Antigravity 配置目录
- `--dev-root <目录>`：指定开发根目录
- `--no-codex` / `--no-gemini`：分别跳过 Codex 或 Gemini 部署
- `--only-codex` / `--only-gemini`：仅部署 Codex 或仅部署 Gemini
- `--no-git-pull`：跳过 `git pull --ff-only`
- `--no-dev-link`：不自动创建 `~/dev` 软链接
- `--no-env-file`：不写入 `~/.codex/agent-env.sh`
- `--dry-run`：预览执行结果，不修改正式目标
- `--uninstall`：仅移除当前仓库的 `@` 引入行

`deploy-agents.bat`（Windows）：

- `--profile <文件名>`、`--repo-dir <目录>`、`--codex-home <目录>`、`--gemini-config-dir <目录>`、`--dev-root <目录>`
- `--no-codex` / `--no-gemini` / `--only-codex` / `--only-gemini`：控制部署目标
- `--no-git-pull`：跳过 `git pull --ff-only`
- `--no-env-write`：不写入 Windows 用户环境变量

## 五、修改规则、新增平台与校验

### 修改与构建

修改规则时，**只编辑 `src/` 下的模块，不要直接改根目录的 `AGENTS-*.md`**，改完后运行构建：

```bash
bash build.sh            # 构建全部平台并校验（失败自动回滚）
bash build.sh linux      # 仅构建指定平台
bash build.sh --check    # 仅检查产物是否与 src/ 同步及是否超限
```

说明：

- `manifest.txt` 每行写一个相对 `src/` 的模块路径（`#` 开头为注释）。
- 每个生成文件默认上限 `20480` 字节（可通过 `AGENTS_MAX_BYTES` 调整），以便给项目级 `AGENTS.md` 预留配额（Codex 总上限默认 32 KiB）。

### 新增设备配置

1. 新建 `src/platform/<设备名>/`，复制相近平台的 `manifest.txt` 和需要定制的模块。
2. 编写 `title.md`（一级标题，须排在最前）与专属模块；注意 `encoding-code.md` 应紧随对应 Python 编码约定之后。
3. 运行 `bash build.sh <设备名>` 生成 `AGENTS-<设备名大写>.md`。
4. 使用 `deploy-agents.sh --profile AGENTS-<设备名大写>.md` 部署。

### 本地校验与 CI

`.github/workflows/check.yml` 会在推送和 PR 时执行以下检查，提交前建议先在本地跑一遍：

```bash
bash build.sh --check
bash -n build.sh deploy-agents.sh
uv run python -B -W error -m unittest tests/test_scripts.py
git ls-files -z '*.md' '*.markdown' | xargs -0 -r npx --yes markdownlint-cli2@0.24.0 --config ".markdownlint.json"
git ls-files -z '*.md' '*.markdown' | xargs -0 -r npx --yes @lint-md/cli@2.5.1 --config ".lintmdrc"
```

换行与编码由 `.gitattributes` 和 `.editorconfig` 约束：`*.bat` 必须为 CRLF，`*.sh` 与 `*.md` 为 LF，`*.ps1` 为 LF 且带 UTF-8 BOM（兼容 Windows PowerShell 5.1）。

## 手动安装方式

> 正常使用请直接运行上面的部署脚本；本节仅作手工配置或故障排查参考。重复手工执行会追加重复引入行，操作前请确认目标不是外部软链接。

1. **Linux / macOS / OpenClaw（`AGENTS.md` 尚不存在时，排他创建）**：

```bash
(
  set -e
  set -C  # 排他创建：拒绝已有文件及悬空软链接
  cd "$HOME/mmm-agents"
  mkdir -p "$HOME/.codex"
  target="$HOME/.codex/AGENTS.md"
  [ ! -e "$target" ] && [ ! -L "$target" ] || {
    printf '%s\n' "目标已存在，请使用已有配置示例或部署脚本。" >&2
    exit 1
  }
  printf '@%s\n' "$PWD/AGENTS-LINUX.md" > "$target"
)
```

1. **Linux / macOS / OpenClaw（已有 `AGENTS.md` 时，安全插入到第一行；macOS / OpenClaw 替换文件名即可）**：

```bash
(
  set -e
  cd "$HOME/mmm-agents"
  target="$HOME/.codex/AGENTS.md"
  [ -f "$target" ] && [ ! -L "$target" ] || {
    printf '%s\n' "目标不是普通文件，请使用部署脚本处理。" >&2
    exit 1
  }
  # 完整描述符指纹、权限保留与多端防护请使用 deploy-agents.sh。
  tmp=""; snap=""
  trap 'rm -f "$tmp" "$snap"' EXIT
  tmp="$(umask 077; mktemp "$HOME/.codex/.AGENTS.md.XXXXXX")"
  snap="$(umask 077; mktemp "$HOME/.codex/.AGENTS.snapshot.XXXXXX")"
  mv_help="$(mv --help 2>&1 || true)"
  # 此示例需要 Perl；仅从禁止跟随链接、不会阻塞 FIFO 的普通文件描述符读取。
  safe_read() {
    perl -e '
      use Fcntl qw(O_RDONLY O_NOFOLLOW O_NONBLOCK S_ISREG);
      use File::Compare ();
      my ($op, $path, $snap) = @ARGV;
      sysopen(my $in, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or die "$!\n";
      die "目标不是普通文件\n" unless S_ISREG((stat($in))[2]);
      binmode($in);
      if ($op eq "check") { exit(File::Compare::compare($in, $snap) == 0 ? 0 : 1); }
      open(my $out, ">", $snap) or die "$!\n"; binmode($out);
      while (1) {
        my $count = sysread($in, my $chunk, 65536);
        die "$!\n" unless defined($count); last unless $count;
        print {$out} $chunk or die "$!\n";
      }
      close($out) or die "$!\n";
    ' "$1" "$target" "$snap"
  }
  safe_read snapshot
  { printf '@%s\n' "$PWD/AGENTS-LINUX.md" && cat "$snap"; } > "$tmp"
  safe_read check || {
    printf '%s\n' "目标已并发修改，未改动。" >&2
    exit 1
  }
  # 不将临时文件移入目录；此简例仍受 POSIX 终检到 rename 的最小间隙限制。
  case "$mv_help" in
    *-T*) mv -fT -- "$tmp" "$target" ;;
    *) perl -e 'rename($ARGV[0], $ARGV[1]) or die "$!\n"' "$tmp" "$target" ;;
  esac
)
```

1. **Windows PowerShell（仅排他创建新文件；已有配置或重解析点请直接运行 `deploy-agents.bat`）**：

```powershell
$ErrorActionPreference = 'Stop'
$profilePath = (Resolve-Path -LiteralPath ".\AGENTS-WINDOWS.md").Path
$codexHome = "$env:USERPROFILE\.codex"
New-Item -ItemType Directory -Force -Path $codexHome | Out-Null
$target = Join-Path $codexHome "AGENTS.md"
$item = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
if ($item -or (Test-Path -LiteralPath $target)) {
    throw "目标已存在或为重解析点，请运行 deploy-agents.bat。"
}
$stream = [System.IO.FileStream]::new($target, [System.IO.FileMode]::CreateNew)
try {
    $bytes = [System.Text.UTF8Encoding]::new($false).GetBytes("@$profilePath`r`n")
    $stream.Write($bytes, 0, $bytes.Length)
} finally { $stream.Dispose() }
```

## 许可证

本项目基于 [Apache License 2.0](LICENSE) 开源。
