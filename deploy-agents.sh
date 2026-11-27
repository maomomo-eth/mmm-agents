#!/usr/bin/env bash
# 将本仓库的 AGENTS-*.md 以 "@绝对路径" 方式引入到 Codex 与 Gemini/Antigravity 全局 AGENTS.md（Linux / macOS / OpenClaw）。
set -euo pipefail

if [ -z "${LC_ALL:-}" ]; then
  case "$(uname -s)" in
    Darwin) export LC_ALL="en_US.UTF-8" ;;
    *) export LC_ALL="C.UTF-8" ;;
  esac
fi
export LANG="${LANG:-$LC_ALL}"
export PYTHONUTF8="${PYTHONUTF8:-1}"
export PYTHONIOENCODING="${PYTHONIOENCODING:-utf-8}"

SCRIPT_SOURCE="${BASH_SOURCE[0]}"
case "$SCRIPT_SOURCE" in
  */*) SCRIPT_PARENT="${SCRIPT_SOURCE%/*}"; SCRIPT_PARENT="${SCRIPT_PARENT:-/}" ;;
  *) SCRIPT_PARENT=. ;;
esac
SCRIPT_DIR="$(CDPATH='' cd -P -- "$SCRIPT_PARENT" && printf '%sx' "$PWD")"
SCRIPT_DIR="${SCRIPT_DIR%x}"
REPO_DIR="${AGENT_REPO_DIR:-$SCRIPT_DIR}"
case "$(uname -s)" in
  Darwin) DEFAULT_PROFILE="AGENTS-MAC.md" ;;
  *) DEFAULT_PROFILE="AGENTS-LINUX.md" ;;
esac
AGENTS_PROFILE="${AGENTS_PROFILE:-$DEFAULT_PROFILE}"
CODEX_HOME="${CODEX_HOME:-$HOME/.codex}"
GEMINI_CONFIG_DIR="${GEMINI_CONFIG_DIR:-$HOME/.gemini/config}"
DEV_ROOT="${DEV_ROOT:-$HOME/dev}"
DEPLOY_CODEX=1
DEPLOY_GEMINI=1
RUN_GIT_PULL=1
LINK_DEV_DIR=1
WRITE_ENV_FILE=1
DRY_RUN=0
UNINSTALL=0

usage() {
  cat <<'EOF'
用法：
  bash deploy-agents.sh [选项]

选项：
  --profile <文件名>           指定 AGENTS 版本，默认按系统选择 Linux 或 macOS 配置
  --repo-dir <目录>            指定仓库目录，默认使用脚本所在目录
  --codex-home <目录>          指定 Codex 配置目录，默认 ~/.codex
  --gemini-config-dir <目录>   指定 Gemini/Antigravity 配置目录，默认 ~/.gemini/config
  --dev-root <目录>            指定开发根目录，默认 ~/dev
  --no-codex                   跳过 Codex 部署（不修改 ~/.codex/AGENTS.md）
  --no-gemini                  跳过 Gemini/Antigravity 部署（不修改 ~/.gemini/config/AGENTS.md）
  --only-codex                 仅部署 Codex
  --only-gemini                仅部署 Gemini/Antigravity
  --no-git-pull                不执行 git pull --ff-only
  --no-dev-link                不创建 ~/dev 软链接
  --no-env-file                不写入 ~/.codex/agent-env.sh
  --dry-run                    不修改部署目标文件与环境变量文件（仍使用系统临时目录做校验/渲染）
  --uninstall                  只从 AGENTS.md 移除指向当前仓库的 @ 引入行，其他内容保持不变
  -h, --help                   显示帮助

也可以通过环境变量配置：
  AGENTS_PROFILE=AGENTS-MAC.md DEV_ROOT="$HOME/dev" bash deploy-agents.sh
EOF
}

log() { printf '%s\n' "$*"; }
warn() { printf '警告：%s\n' "$*" >&2; }
die() { printf '错误：%s\n' "$*" >&2; exit 1; }
need_value() { [ "$#" -ge 2 ] && [ -n "$2" ] && [[ "$2" != -* ]] || die "参数 $1 缺少取值"; }

reject_newlines() {
  case "$2" in *$'\n'*|*$'\r'*) die "$1 不允许包含 CR 或 LF 换行符" ;; esac
}

# 哨兵保留结果中的所有尾部 LF；路径解析成功后在父 shell 中验证。
capture_path() {
  local output_name="$1" captured_path
  shift
  captured_path="$(${1+"$@"} && printf x)" || return
  captured_path="${captured_path%x}"
  reject_newlines "$output_name（解析后）" "$captured_path"
  printf -v "$output_name" '%s' "$captured_path"
}
physical_dir() { (CDPATH='' cd -P -- "$1" && printf '%s' "$PWD"); }
logical_dir() { (CDPATH='' cd -L -- "$1" && printf '%s' "$PWD"); }
read_link() {
  local result
  result="$(readlink "$1" && printf x)" || return
  result="${result%x}"
  # readlink 自带一个输出换行，只移除这一个，不丢弃链接目标的尾部 LF。
  printf '%s' "${result%$'\n'}"
}

# 优先用 macOS 自带 Perl 做 NFD + Unicode casefold；缺失或失败时才尝试 Python。
# 两者均不可用时拒绝部署，不能退化为只处理 ASCII 而放行冲突。
fold_case_path() {
  local folded
  if command -v perl >/dev/null 2>&1; then
    if folded="$(LC_ALL=C perl -e 'use Encode qw(decode encode FB_CROAK); use feature "fc"; use Unicode::Normalize qw(NFD); print encode("UTF-8", NFD(fc(NFD(decode("UTF-8", $ARGV[0], FB_CROAK))))) . "x"' "$1" 2>/dev/null)"; then
      case "$folded" in *x) printf '%s' "${folded%x}"; return ;; esac
    fi
  fi
  if command -v python3 >/dev/null 2>&1; then
    if folded="$(LC_ALL=C python3 -c 'import sys, unicodedata; sys.stdout.buffer.write((unicodedata.normalize("NFD", unicodedata.normalize("NFD", sys.argv[1]).casefold()) + "x").encode("utf-8"))' "$1" 2>/dev/null)"; then
      case "$folded" in *x) printf '%s' "${folded%x}"; return ;; esac
    fi
  fi
  warn "Unicode 路径大小写折叠失败，请检查 Perl 或 Python 3"
  return 1
}

# 仅用于 profile 边界校验的词法归一化。
lex_path() {
  local p="$1" part result=""
  local -a parts=()
  case "$p" in /*) ;; *) p="$PWD/$p" ;; esac
  IFS=/ read -r -a parts <<< "$p"
  for part in ${parts[@]+"${parts[@]}"}; do
    case "$part" in
      ''|.) ;;
      ..) result="${result%/*}" ;;
      *) result="$result/$part" ;;
    esac
  done
  printf '%s' "${result:-/}"
}

# 逐段物理解析已存在目录，剩余不存在部分再处理 . 与 ..。
# 必须先解析目录链接，再处理后续 ..，与文件系统访问语义一致。
abs_path() {
  local p="$1" part result="/" require_directory="${2:-0}"
  local -a parts=()
  case "$p" in /*) ;; *) p="$PWD/$p" ;; esac
  IFS=/ read -r -a parts <<< "$p"
  for part in ${parts[@]+"${parts[@]}"}; do
    case "$part" in
      ''|.) continue ;;
      ..) result="${result%/*}"; result="${result:-/}" ;;
      *) result="${result%/}/$part" ;;
    esac
    if [ -d "$result" ]; then
      capture_path result physical_dir "$result" || return 1
    elif [ "$require_directory" = 1 ] && { [ -e "$result" ] || [ -L "$result" ]; }; then
      die "目录路径或已有祖先不是目录：$result"
    fi
  done
  printf '%s' "$result"
}

# 环境文件只保留末级目录链接；中间目录与 .. 仍按物理路径解析。
env_directory_path() {
  local path="$1" leaf parent
  while [ "${#path}" -gt 1 ] && [[ "$path" == */ ]]; do path="${path%/}"; done
  case "$path" in /*) ;; *) path="$PWD/$path" ;; esac
  leaf="${path##*/}"
  if [ -n "$leaf" ] && [ "$leaf" != . ] && [ "$leaf" != .. ] && [ -L "$path" ] && [ -d "$path" ]; then
    parent="${path%/*}"
    capture_path parent physical_dir "${parent:-/}" || return 1
    printf '%s' "${parent%/}/$leaf"
  else
    abs_path "$path" 1
  fi
}

# 解析已存在目录的真实路径；不存在时输出空字符串。
real_dir() { physical_dir "$1" 2>/dev/null || true; }

# 逐级解析文件链接，兼容 macOS 无 readlink -f 的环境。
resolve_file() {
  local p="$1" link count=0 parent
  while :; do
    parent="${p%/*}"
    capture_path parent real_dir "${parent:-/}" || return 1
    [ -n "$parent" ] || return 1
    p="${parent%/}/${p##*/}"
    if [ ! -L "$p" ]; then
      [ -f "$p" ] || return 1
      printf '%s' "$p"; return 0
    fi
    count=$((count + 1))
    [ "$count" -le 40 ] || return 1
    capture_path link read_link "$p" || return 1
    case "$link" in /*) p="$link" ;; *) p="$parent/$link" ;; esac
  done
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --profile) need_value ${1+"$@"}; AGENTS_PROFILE="$2"; shift 2 ;;
    --repo-dir) need_value ${1+"$@"}; REPO_DIR="$2"; shift 2 ;;
    --codex-home) need_value ${1+"$@"}; CODEX_HOME="$2"; shift 2 ;;
    --gemini-config-dir) need_value ${1+"$@"}; GEMINI_CONFIG_DIR="$2"; shift 2 ;;
    --dev-root) need_value ${1+"$@"}; DEV_ROOT="$2"; shift 2 ;;
    --no-codex) DEPLOY_CODEX=0; shift ;;
    --no-gemini) DEPLOY_GEMINI=0; shift ;;
    --only-codex) DEPLOY_CODEX=1; DEPLOY_GEMINI=0; shift ;;
    --only-gemini) DEPLOY_CODEX=0; DEPLOY_GEMINI=1; shift ;;
    --no-git-pull) RUN_GIT_PULL=0; shift ;;
    --no-dev-link) LINK_DEV_DIR=0; shift ;;
    --no-env-file) WRITE_ENV_FILE=0; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) printf '未知参数：%s\n' "$1" >&2; usage >&2; exit 1 ;;
  esac
done

[ "$DEPLOY_CODEX" = 1 ] || [ "$DEPLOY_GEMINI" = 1 ] || die "不能同时跳过 Codex 和 Gemini 部署"

# read 只读取一行；路径和 profile 在进入任何归一化前必须拒绝 CR/LF。
for name in REPO_DIR AGENTS_PROFILE CODEX_HOME GEMINI_CONFIG_DIR DEV_ROOT HOME SCRIPT_DIR SCRIPT_SOURCE PWD; do
  reject_newlines "$name" "${!name}"
done
reject_newlines TMPDIR "${TMPDIR:-}"

[ -d "$REPO_DIR" ] || die "仓库目录不存在：$REPO_DIR"
capture_path REPO_PATH physical_dir "$REPO_DIR"
# 逻辑路径用于兼容旧版本通过软链接路径写入的引入行。
capture_path REPO_LOGICAL logical_dir "$REPO_DIR"
# 安装先检查所有已有祖先，包含随后可能被 .. 折叠的普通文件。
DIRECTORY_CHECK=$((1 - UNINSTALL))
RAW_CODEX_HOME="$CODEX_HOME"
RAW_GEMINI_CONFIG_DIR="$GEMINI_CONFIG_DIR"
RAW_DEV_ROOT="$DEV_ROOT"
CODEX_TARGET=""
GEMINI_TARGET=""
OVERRIDE_FILE=""
ENV_FILE=""
refresh_target_paths() {
  local check_dirs="$1"
  if [ "$DEPLOY_CODEX" = 1 ]; then
    capture_path CODEX_HOME abs_path "$RAW_CODEX_HOME" "$check_dirs"
    CODEX_TARGET="${CODEX_HOME%/}/AGENTS.md"
    OVERRIDE_FILE="${CODEX_HOME%/}/AGENTS.override.md"
    ENV_FILE="${CODEX_HOME%/}/agent-env.sh"
  fi
  if [ "$DEPLOY_GEMINI" = 1 ]; then
    capture_path GEMINI_CONFIG_DIR abs_path "$RAW_GEMINI_CONFIG_DIR" "$check_dirs"
    GEMINI_TARGET="${GEMINI_CONFIG_DIR%/}/AGENTS.md"
  fi
  capture_path DEV_ROOT abs_path "$RAW_DEV_ROOT" "$check_dirs"
}
refresh_target_paths "$DIRECTORY_CHECK"
AGENTS_TARGET="${CODEX_TARGET:-$GEMINI_TARGET}"
AGENTS_STAGE_DIR="${AGENTS_TARGET%/*}"
capture_path HOME_DEV abs_path "$HOME"
HOME_DEV="${HOME_DEV%/}/dev"

# 全部部署副作用之前检查；卸载的链接由卸载分支统一保留并提示。
is_dir_case_insensitive() {
  local probe_dir="$1" item name flipped entry info fs attrs seen_same=0
  local -a entries=()
  # 目录尚未创建时，使用最长已存在的目录祖先。
  while [ ! -d "$probe_dir" ]; do
    [ "$probe_dir" != / ] || return 1
    probe_dir="${probe_dir%/*}"; probe_dir="${probe_dir:-/}"
  done
  for item in "$probe_dir"/* "$probe_dir"/.[!.]* "$probe_dir"/..?*; do
    [ -e "$item" ] || [ -L "$item" ] || continue
    entries+=("${item##*/}")
  done
  for name in ${entries[@]+"${entries[@]}"}; do
    item="${probe_dir%/}/$name"
    flipped="$(printf '%s' "$name" | LC_ALL=C tr 'a-zA-Z' 'A-Za-z' && printf x)" || continue
    flipped="${flipped%x}"
    [ "$flipped" != "$name" ] || continue
    for entry in ${entries[@]+"${entries[@]}"}; do
      [ "$entry" != "$flipped" ] || return 1
    done
    flipped="${probe_dir%/}/$flipped"
    if [ ! -e "$flipped" ] && [ ! -L "$flipped" ]; then return 1; fi
    # 失效链接无法用 -ef 比较目标 inode，不把它误当作大小写敏感证据。
    [ -e "$item" ] && [ -e "$flipped" ] || continue
    [ "$item" -ef "$flipped" ] || return 1
    [ -L "$item" ] || seen_same=1
  done
  [ "$seen_same" = 0 ] || return 0
  if [ "$(uname -s)" = Darwin ]; then
    if command -v diskutil >/dev/null 2>&1 && info="$(diskutil info "$probe_dir" 2>/dev/null)"; then
      case "$info" in *Case-sensitive*|*Case-Sensitive*) return 1 ;; esac
    fi
    # Darwin 无法判定时保守检查折叠冲突，不自动写入探测文件。
    return 0
  fi
  fs="$(stat -f -c '%T' "$probe_dir" 2>/dev/null)" || fs=""
  case "$fs" in vfat|msdos|exfat|ntfs|ntfs3|cifs|smb|smb2|smb3|fuseblk|drvfs|9p|vboxsf|hgfs) return 0 ;; esac
  if command -v lsattr >/dev/null 2>&1 && attrs="$(lsattr -d "$probe_dir" 2>/dev/null)"; then
    attrs="${attrs%%[[:space:]]*}"
    case "$attrs" in *F*) return 0 ;; esac
  fi
  return 1
}

check_target_types() {
  local path
  local -a paths=()
  [ "$DEPLOY_CODEX" != 1 ] || paths+=("$CODEX_TARGET")
  [ "$DEPLOY_GEMINI" != 1 ] || paths+=("$GEMINI_TARGET")
  if [ "$UNINSTALL" = 0 ] && [ "$DEPLOY_CODEX" = 1 ] && [ "$WRITE_ENV_FILE" = 1 ]; then paths+=("$ENV_FILE"); fi
  for path in ${paths[@]+"${paths[@]}"}; do
    if [ -e "$path" ] && [ ! -L "$path" ] && [ ! -f "$path" ]; then
      die "目标必须为普通文件，禁止目录或特殊文件：$path"
    fi
  done
}
check_agents_symlink_target() {
  if [ -L "$AGENTS_TARGET" ]; then
    local resolved
    capture_path resolved resolve_file "$AGENTS_TARGET" || resolved=""
    case "$resolved" in
      "$REPO_PATH/"*) ;;
      *) die "$AGENTS_TARGET -> $(readlink "$AGENTS_TARGET")：外部或失效软链接，未改动。请在源配置中手动加入 @$REPO_PATH/$AGENTS_PROFILE" ;;
    esac
  fi
}
check_all_agents_symlink_targets() {
  local saved_target="$AGENTS_TARGET"
  if [ "$DEPLOY_CODEX" = 1 ]; then
    AGENTS_TARGET="$CODEX_TARGET"
    check_agents_symlink_target
  fi
  if [ "$DEPLOY_GEMINI" = 1 ]; then
    AGENTS_TARGET="$GEMINI_TARGET"
    check_agents_symlink_target
  fi
  AGENTS_TARGET="$saved_target"
}
check_env_symlink_target() {
  if [ "$DEPLOY_CODEX" = 1 ] && [ "$WRITE_ENV_FILE" = 1 ] && [ -L "$ENV_FILE" ]; then
    die "$ENV_FILE -> $(readlink "$ENV_FILE") 是软链接，未改动；请手动处理或使用 --no-env-file"
  fi
}
check_install_targets() {
  check_target_types
  # mkdir 或开发目录链接都不得占用配置文件路径及其子路径。
  local directory reserved directory_key reserved_key
  local -a directories=("$DEV_ROOT") reserved_files=()
  [ "$LINK_DEV_DIR" != 1 ] || directories+=("$HOME_DEV")
  [ "$DEPLOY_CODEX" != 1 ] || { directories+=("$CODEX_HOME"); reserved_files+=("$CODEX_TARGET"); }
  [ "$DEPLOY_GEMINI" != 1 ] || { directories+=("$GEMINI_CONFIG_DIR"); reserved_files+=("$GEMINI_TARGET"); }
  [ "$DEPLOY_CODEX" != 1 ] || [ "$WRITE_ENV_FILE" != 1 ] || reserved_files+=("$ENV_FILE")
  for directory in ${directories[@]+"${directories[@]}"}; do
    capture_path directory abs_path "$directory"
    for reserved in ${reserved_files[@]+"${reserved_files[@]}"}; do
      case "$directory/" in
        "$reserved/"*) die "目录与部署文件路径冲突：$directory（保留文件：$reserved）" ;;
      esac
      directory_key="$directory"
      reserved_key="$reserved"
      if is_dir_case_insensitive "${reserved%/*}"; then
        capture_path directory_key fold_case_path "$directory" || return 1
        capture_path reserved_key fold_case_path "$reserved" || return 1
      fi
      case "$directory_key/" in
        "$reserved_key/"*) die "目录与部署文件路径冲突：$directory（保留文件：$reserved）" ;;
      esac
    done
  done
  # 默认开发目录可能是目录链接；也须在 git/mkdir 等操作前验证其真实路径。
  if [ "$LINK_DEV_DIR" = 1 ] && { [ -e "$HOME_DEV" ] || [ -L "$HOME_DEV" ]; }; then
    capture_path HOME_DEV_REAL real_dir "$HOME_DEV"
  fi
  check_all_agents_symlink_targets
  check_env_symlink_target
}
# 按队列逐跳展开链接，链接目标里的 .. 和中间链接也不能先越界再绕回。
resolve_repo_dir_bounded() {
  local cur="$REPO_PATH" pending="$1" part link jumps=0
  while [ -n "$pending" ]; do
    part="${pending%%/*}"
    case "$pending" in */*) pending="${pending#*/}" ;; *) pending="" ;; esac
    case "$part" in
      ''|.) continue ;;
      ..) cur="${cur%/*}"; cur="${cur:-/}" ;;
      *) cur="${cur%/}/$part" ;;
    esac
    case "$cur" in "$REPO_PATH"|"$REPO_PATH/"*) ;; *) die "profile 祖先目录位于仓库外：$cur" ;; esac
    if [ -L "$cur" ]; then
      jumps=$((jumps + 1))
      [ "$jumps" -le 40 ] || die "profile 链接循环或超过 40 跳：$cur"
      if [ -n "$pending" ]; then
        [ -d "$cur" ] || die "profile 祖先不是目录或链接失效：$cur"
      else
        [ -e "$cur" ] || die "profile 文件链接失效：$cur"
      fi
      capture_path link read_link "$cur" || return 1
      case "$link" in
        /*)
          case "$link" in
            "$REPO_PATH") link="" ;;
            "$REPO_PATH/"*) link="${link#"$REPO_PATH"/}" ;;
            *) die "profile 链接跳转位于仓库外：$cur -> $link" ;;
          esac
          cur="$REPO_PATH"
          ;;
        *) cur="${cur%/*}" ;;
      esac
      pending="$link${pending:+/$pending}"
    elif [ -n "$pending" ] && [ ! -d "$cur" ] && [ -e "$cur" ]; then
      die "profile 祖先不是目录：$cur"
    fi
  done
  printf '%s' "$cur"
}
validate_profile() {
  local required="$1" candidate selected parent planned resolved
  candidate="$(lex_path "$REPO_PATH/$AGENTS_PROFILE")"
  case "$candidate" in "$REPO_PATH/"*) ;; *) die "profile 必须位于仓库内部：$candidate" ;; esac
  capture_path resolved resolve_repo_dir_bounded "$AGENTS_PROFILE" || die "无法解析 profile 祖先"
  if [ "$required" = 1 ] || [ -e "$REPO_PATH/$AGENTS_PROFILE" ] || [ -L "$REPO_PATH/$AGENTS_PROFILE" ] || [ -e "$candidate" ] || [ -L "$candidate" ]; then
    PROFILE_PATH="$resolved"
    [ -f "$PROFILE_PATH" ] || die "找不到有效普通 AGENTS 配置文件：$AGENTS_PROFILE"
    case "$PROFILE_PATH" in "$REPO_PATH/"*) ;; *) die "profile 真实路径位于仓库外：$PROFILE_PATH" ;; esac
    # 安全校验解引用目标，但引入行保留选中的文件链接名，跟随后续版本切换。
    selected="$REPO_PATH/$AGENTS_PROFILE"
    parent="${AGENTS_PROFILE%/*}"
    [ "$parent" != "$AGENTS_PROFILE" ] || parent=.
    capture_path parent resolve_repo_dir_bounded "$parent" || die "无法解析 profile 父目录"
    [ -d "$parent" ] || die "profile 父目录不是目录：$parent"
    case "$parent" in "$REPO_PATH"|"$REPO_PATH/"*) ;; *) die "profile 父目录位于仓库外：$parent" ;; esac
    PROFILE_WRITE_PATH="${parent%/}/${selected##*/}"
    reject_newlines PROFILE_WRITE_PATH "$PROFILE_WRITE_PATH"
  else
    # 尚未拉回的文件也必须有安全的已有目录祖先，不能借外部目录链接触发拉取。
    planned="$resolved"
    case "$planned" in "$REPO_PATH/"*) ;; *) die "profile 规划路径位于仓库外：$planned" ;; esac
  fi
}
if [ "$UNINSTALL" = 0 ]; then
  check_install_targets
  # 拉取前允许尚未存在的 profile；预览不拉取，必须使用有效本地文件。
  validate_profile "$DRY_RUN"
else
  check_target_types
fi

MV_SUPPORTS_T=""
APPLY_SKIPPED=0
PREVIEW_FILE=""; PREVIEW_STAGE_STATE=""; PREVIEW_OWNER=""
SNAPSHOT_FILE=""; SNAPSHOT_STAGE_STATE=""; SNAPSHOT_OWNER=""; SNAPSHOT_FINAL_LF=1
SNAPSHOT_READY=0
APPLY_TMP=""; APPLY_STAGE_STATE=""; APPLY_STAGE_OWNER=""
BACKUP_TMP=""; BACKUP_STAGE_STATE=""; BACKUP_OWNER=""
discard_owned_file() {
  [ -n "$1" ] || return 0
  [ -n "$3" ] || { warn "未取得清理归属，未删除：$1"; return 1; }
  deployment_file discard "$1" "$2" "$3"
}
discard_temp() {
  local kind="$1" status=0
  case "$kind" in
    apply) discard_owned_file "$APPLY_TMP" "$APPLY_STAGE_STATE" "$APPLY_STAGE_OWNER" || status=$?; APPLY_TMP=""; APPLY_STAGE_STATE=""; APPLY_STAGE_OWNER="" ;;
    backup) discard_owned_file "$BACKUP_TMP" "$BACKUP_STAGE_STATE" "$BACKUP_OWNER" || status=$?; BACKUP_TMP=""; BACKUP_STAGE_STATE=""; BACKUP_OWNER="" ;;
    preview) discard_owned_file "$PREVIEW_FILE" "$PREVIEW_STAGE_STATE" "$PREVIEW_OWNER" || status=$?; PREVIEW_FILE=""; PREVIEW_STAGE_STATE=""; PREVIEW_OWNER="" ;;
    snapshot) discard_owned_file "$SNAPSHOT_FILE" "$SNAPSHOT_STAGE_STATE" "$SNAPSHOT_OWNER" || status=$?; SNAPSHOT_FILE=""; SNAPSHOT_STAGE_STATE=""; SNAPSHOT_OWNER="" ;;
  esac
  return "$status"
}
cleanup_deployment() {
  local status=$?
  trap - EXIT
  trap '' INT TERM
  discard_temp apply || status=1
  discard_temp backup || status=1
  discard_temp preview || status=1
  discard_temp snapshot || status=1
  exit "$status"
}
trap cleanup_deployment EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
adopt_temp() {
  local kind="$1" record="$2" candidate fields proof owner
  [ -n "$record" ] || return 1
  candidate="${record%%$'\n'*}"; fields="${record#*$'\n'}"
  proof="${fields%%$'\n'*}"; fields="${fields#*$'\n'}"; owner="${fields%%$'\n'*}"
  [ -n "$candidate" ] && [ -n "$proof" ] && [ -n "$owner" ] || return 1
  case "$kind" in
    apply) APPLY_TMP="$candidate"; APPLY_STAGE_STATE="$proof"; APPLY_STAGE_OWNER="$owner" ;;
    backup) BACKUP_TMP="$candidate"; BACKUP_STAGE_STATE="$proof"; BACKUP_OWNER="$owner" ;;
    preview) PREVIEW_FILE="$candidate"; PREVIEW_STAGE_STATE="$proof"; PREVIEW_OWNER="$owner" ;;
    snapshot) SNAPSHOT_FILE="$candidate"; SNAPSHOT_STAGE_STATE="$proof"; SNAPSHOT_OWNER="$owner" ;;
  esac
}

[ "$DRY_RUN" = 1 ] && log "[dry-run] 仅预览部署变化；使用系统临时目录渲染。"

# 生成新的 AGENTS.md 内容：删除指向当前仓库的 @ 引入行；传入引入行时插入到第一行。
render_agents() {
  local source="$1" first_line="$2" final_lf="$SNAPSHOT_FINAL_LF"
  deployment_file emit "$source" "$SNAPSHOT_STAGE_STATE" "$SNAPSHOT_OWNER" |
  FIRST_LINE="$first_line" FINAL_LF="$final_lf" P1="@$REPO_PATH/" P2="@$REPO_LOGICAL/" LC_ALL=C awk '
    BEGIN {
      if (ENVIRON["FIRST_LINE"] != "") { pending = ENVIRON["FIRST_LINE"]; has_pending = 1 }
    }
    {
      raw = $0
      line = raw
      if (NR == 1) sub(/^\357\273\277/, "", line)
      sub(/\r$/, "", line)
      if (index(line, ENVIRON["P1"]) == 1 || index(line, ENVIRON["P2"]) == 1) next
      # 安装模式移除首行 BOM；卸载保留原始行的全部字节。
      if (NR == 1 && ENVIRON["FIRST_LINE"] != "") sub(/^\357\273\277/, "", raw)
      if (has_pending) printf "%s\n", pending
      pending = raw; has_pending = 1; retained_nr = NR
    }
    END {
      if (has_pending) {
        printf "%s", pending
        if (ENVIRON["FINAL_LF"] == 1 || retained_nr != NR) printf "\n"
      }
    }
  '
}

atomic_create_file() {
  local create_mode=link create_status=0
  if command -v perl >/dev/null 2>&1; then
    perl -e '
      use Errno qw(EPERM ENOTSUP EXDEV ENOENT);
      use Fcntl qw(S_ISREG O_RDONLY O_NOFOLLOW O_NONBLOCK);
      use Time::HiRes ();
      use Digest::SHA ();
      my ($stage, $output, $expected_stage) = @ARGV;
      sub metadata {
        my @s = @_;
        return join(":", "file", @s[0, 1], sprintf("%04o", $s[2] & 07777), $s[7], sprintf("%.9f", $s[9]));
      }
      my @before = Time::HiRes::lstat($stage);
      die "暂存文件不是普通文件：$stage\n" unless @before && S_ISREG($before[2]);
      sysopen(my $in, $stage, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or die "无法安全读取暂存文件：$!\n";
      my @opened = Time::HiRes::stat($in);
      die "暂存文件已并发修改：$stage\n" unless S_ISREG($opened[2]) && metadata(@before) eq metadata(@opened);
      my $sha = Digest::SHA->new(256);
      while (1) {
        my $count = sysread($in, my $chunk, 65536);
        die "读取暂存失败：$!\n" unless defined($count);
        last unless $count; $sha->add($chunk);
      }
      my $actual = metadata(@opened) . ":" . $sha->hexdigest;
      my @after = Time::HiRes::lstat($stage);
      die "暂存文件已并发修改，未发布：$stage\n" unless @after && S_ISREG($after[2]) &&
        metadata(@after) eq metadata(@opened) && metadata(Time::HiRes::stat($in)) eq metadata(@opened) &&
        (!defined($expected_stage) || $expected_stage eq "" || $actual eq $expected_stage);
      close($in) or die "$!\n";
      if (!link($stage, $output)) {
        exit 42 if $! == EPERM || $! == ENOTSUP || $! == EXDEV;
        die "无法创建新产物：$output：$!\n";
      }
      my @linked_source = Time::HiRes::lstat($stage);
      if (!@linked_source && $! == ENOENT) { exit 0; }
      if (!@linked_source || !S_ISREG($linked_source[2]) || metadata(@linked_source) ne metadata(@opened)) {
        print STDERR "暂存名字在链接发布后已换主，未删除：$stage\n"; exit 44;
      }
      unlink($stage) or die "无法移除已发布的暂存名字：$stage：$!\n";
    ' "$1" "$2" "${3:-}" || create_status=$?
    [ "$create_status" = 42 ] || return "$create_status"
    create_mode=rename
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    if [ "$create_mode" = link ] && [ "${MV_SUPPORTS_T:-0}" = 1 ]; then
      local initial final digest limit proof
      initial="$(LC_ALL=C stat -c '%F:%d:%i:%04a:%s:%.9Y' -- "$1")" || return 1
      case "$initial" in 'regular file:'*|'regular empty file:'*) ;; *) return 1 ;; esac
      limit="${initial%:*}"; limit="${limit##*:}"
      if command -v sha256sum >/dev/null 2>&1; then digest="$(dd if="$1" iflag=nofollow,nonblock,count_bytes count="$limit" status=none | sha256sum)" || return 1
      else digest="$(dd if="$1" iflag=nofollow,nonblock,count_bytes count="$limit" status=none | cksum)" || return 1; fi
      proof="fallback-file:${initial#*:}:$digest"
      [ -z "${3:-}" ] || [ "$proof" = "$3" ] || return 1
      [ "$(LC_ALL=C stat -c '%F:%d:%i:%04a:%s:%.9Y' -- "$1")" = "$initial" ] || return 1
      ln -T -- "$1" "$2" || return 1
      final="$(LC_ALL=C stat -c '%F:%d:%i:%04a:%s:%.9Y' -- "$1" 2>/dev/null)" || {
        if [ ! -e "$1" ] && [ ! -L "$1" ]; then return 0; fi
        echo "暂存名字在链接发布后已换主，未删除：$1" >&2; return 44
      }
      if [ -L "$1" ] || [ "$final" != "$initial" ]; then echo "暂存名字在链接发布后已换主，未删除：$1" >&2; return 44; fi
      rm -f -- "$1"; return $?
    fi
    echo "无法安全创建新产物：需要 Python 3 提供原子排他 rename，禁止覆盖式降级：$2" >&2
    return 1
  fi
  python3 -c '
import ctypes, errno, os, sys
import hashlib, stat
mode, stage, output, *values = sys.argv[1:]
expected_stage = values[0] if values else ""
def metadata(info):
    return f"file:{info.st_dev}:{info.st_ino}:{stat.S_IMODE(info.st_mode):04o}:{info.st_size}:{info.st_mtime:.9f}"
def verify_stage():
    before = os.lstat(stage)
    if not stat.S_ISREG(before.st_mode): raise RuntimeError(f"暂存文件不是普通文件：{stage}")
    with os.fdopen(os.open(stage, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or metadata(opened) != metadata(before): raise RuntimeError(f"暂存文件已并发修改：{stage}")
        digest = hashlib.sha256()
        while True:
            chunk = stream.read(65536)
            if not chunk: break
            digest.update(chunk)
        after = os.lstat(stage)
        actual = metadata(opened) + ":" + digest.hexdigest()
        if (not stat.S_ISREG(after.st_mode) or metadata(after) != metadata(opened) or
                metadata(os.fstat(stream.fileno())) != metadata(opened) or (expected_stage and actual != expected_stage)):
            raise RuntimeError(f"暂存文件已并发修改，未发布：{stage}")
    return metadata(opened)
expected_metadata = verify_stage()
if mode == "link":
    try:
        os.link(stage, output)
    except OSError as error:
        if error.errno not in (errno.EPERM, errno.ENOTSUP, errno.EXDEV):
            raise
    else:
        try: linked_source = os.lstat(stage)
        except FileNotFoundError: sys.exit(0)
        if not stat.S_ISREG(linked_source.st_mode) or metadata(linked_source) != expected_metadata:
            print(f"暂存名字在链接发布后已换主，未删除：{stage}", file=sys.stderr); sys.exit(44)
        os.unlink(stage)
        sys.exit(0)
try:
    libc = ctypes.CDLL(None, use_errno=True)
except OSError:
    if sys.platform != "darwin":
        raise RuntimeError("无法加载原子排他 rename 接口，禁止覆盖式降级")
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
if sys.platform.startswith("linux"):
    exclusive = getattr(libc, "renameat2", None)
    args = (-100, os.fsencode(stage), -100, os.fsencode(output), 1)
    types = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
elif sys.platform == "darwin":
    exclusive = getattr(libc, "renamex_np", None)
    if exclusive is None:
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        exclusive = getattr(libc, "renamex_np", None)
    args = (os.fsencode(stage), os.fsencode(output), 4)
    types = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
else:
    raise RuntimeError("系统不支持原子排他 rename，禁止覆盖式降级")
if exclusive is None:
    raise RuntimeError("libc 缺少原子排他 rename 接口，禁止覆盖式降级")
exclusive.argtypes = types
exclusive.restype = ctypes.c_int
verify_stage()
ctypes.set_errno(0)
if exclusive(*args) != 0:
    number = ctypes.get_errno()
    if number in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
        raise RuntimeError(f"系统不支持原子排他 rename：{os.strerror(number)}；禁止覆盖式降级")
    raise OSError(number, os.strerror(number), output)
  ' "$create_mode" "$1" "$2" "${3:-}"
  return $?
}

# 使用不把源文件移入目标目录的 rename 语义，不能依赖检查与 mv 之间的时序。
probe_mv_t() {
  [ -z "${MV_SUPPORTS_T:-}" ] || return 0
  local help
  help="$(mv --help 2>&1)" || true
  case "$help" in *-T*) MV_SUPPORTS_T=1 ;; *) MV_SUPPORTS_T=0 ;; esac
}
atomic_replace_file() {
  [ -n "${MV_SUPPORTS_T:-}" ] || probe_mv_t
  if [ "$MV_SUPPORTS_T" = 1 ]; then mv -fT -- "$1" "$2"; return $?; fi
  if command -v perl >/dev/null 2>&1; then
    perl -e 'rename($ARGV[0], $ARGV[1]) or die "$!\n"' "$1" "$2"
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$1" "$2"
  else
    warn "无法安全原子替换：需要 mv -T、Perl 或 Python 3，目标未改动：$2"
    return 1
  fi
  return $?
}

# 无解释器时只使用 GNU 的不跟随链接、非阻塞读取及排他创建接口。
fallback_target_state() {
  local path="$1" before after raw digest limit
  before="$(LC_ALL=C stat -c '%F:%d:%i:%04a:%s:%.9Y' -- "$path" 2>/dev/null)" || {
    if [ ! -e "$path" ] && [ ! -L "$path" ]; then printf missing; return 0; fi
    warn "无解释器兜底需要支持 stat -c 的 GNU 工具：$path"; return 1
  }
  case "$before" in
    'symbolic link:'*)
      raw="$(readlink "$path" && printf x)" || return 1
      raw="${raw%x}"; raw="${raw%$'\n'}"
      digest="$(printf '%s' "$raw" | od -An -v -tx1 | tr -d '[:space:]')" || return 1
      ;;
    'regular file:'*|'regular empty file:'*)
      limit="${before%:*}"; limit="${limit##*:}"
      if command -v sha256sum >/dev/null 2>&1; then
        digest="$(dd if="$path" iflag=nofollow,nonblock,count_bytes count="$limit" status=none | sha256sum)" || { warn "无法安全读取目标（GNU dd）：$path"; return 1; }
      else
        digest="$(dd if="$path" iflag=nofollow,nonblock,count_bytes count="$limit" status=none | cksum)" || { warn "无法安全读取目标（GNU dd）：$path"; return 1; }
      fi
      ;;
    *) warn "目标必须为普通文件，禁止目录或特殊文件：$path"; return 1 ;;
  esac
  after="$(LC_ALL=C stat -c '%F:%d:%i:%04a:%s:%.9Y' -- "$path")" || return 1
  [ "$before" = "$after" ] || { warn "快照期间目标已并发修改，未改动：$path"; return 1; }
  case "$before" in 'symbolic link:'*) printf 'symlink:%s' "$digest" ;; *) printf 'fallback-file:%s:%s' "${before#*:}" "$digest" ;; esac
}
gnu_discard_owned() {
  local path="$1" proof="$2" expected_owner="$3" before after fields actual_owner current
  [ -n "$path" ] || return 0
  before="$(LC_ALL=C stat -c '%F:%d:%i:%04a:%s:%.9Y' -- "$path" 2>/dev/null)" || {
    if [ ! -e "$path" ] && [ ! -L "$path" ]; then return 0; fi
    warn "无法核验清理归属，未删除：$path"; return 1
  }
  fields="${before#*:}"; actual_owner="${fields#*:}"; actual_owner="${fields%%:*}:${actual_owner%%:*}"
  [ "$actual_owner" = "$expected_owner" ] || { warn "清理对象已换主，未删除：$path"; return 10; }
  if [ -n "$proof" ]; then
    current="$(fallback_target_state "$path")" || return 10
    [ "$current" = "$proof" ] || { warn "清理对象已被修改，未删除：$path"; return 10; }
  else
    case "$before" in 'regular file:'*|'regular empty file:'*) ;; *) warn "清理类型已改变，未删除：$path"; return 10 ;; esac
  fi
  after="$(LC_ALL=C stat -c '%F:%d:%i:%04a:%s:%.9Y' -- "$path")" || return 10
  [ "$before" = "$after" ] || { warn "清理对象已换主，未删除：$path"; return 10; }
  rm -f -- "$path"
}
gnu_owned_io() {
  (
  local op="$1" prefix="$2" mode="$3" source="$4" wanted="${5:-}"
  local candidate="" owner="" proof="" before="" after fields fdinfo digest source_state="" last_lf=1 byte limit allocated=0
  local parent="${prefix%/*}"
  { exec 7< "${parent:-.}"; } 2>/dev/null || return 1
  if ! LC_ALL=C stat -L -c '%F:%d:%i' /dev/fd/7 >/dev/null 2>&1; then
    exec 7<&-; warn "GNU 兜底需要 stat -c 与可用的 /dev/fd"; return 1
  fi
  exec 7<&-
  dd if=/dev/null iflag=nofollow,nonblock,count_bytes count=0 status=none >/dev/null 2>&1 || {
    warn "GNU 兜底需要支持 iflag=nofollow,nonblock 的 dd"; return 1;
  }
  # FD 7 只由 set -C 的排他重定向取得；/dev/fd/7 是固定描述符，不是用户路径。
  trap 'if [ -n "${owner:-}" ]; then gnu_discard_owned "$candidate" "${proof:-}" "$owner" || true; fi' EXIT
  trap '' INT TERM
  for ((attempt=0; attempt<100; attempt++)); do
    candidate="$prefix.$$.$RANDOM$RANDOM"
    if { set -C; exec 7> "$candidate"; } 2>/dev/null; then set +C; allocated=1; break; fi
    set +C
    [ -e "$candidate" ] || [ -L "$candidate" ] || return 1
  done
  [ "$allocated" = 1 ] || return 1
  fdinfo="$(LC_ALL=C stat -L -c '%F:%d:%i:%04a:%s:%.9Y' /dev/fd/7)" || return 1
  fields="${fdinfo#*:}"; owner="${fields#*:}"; owner="${fields%%:*}:${owner%%:*}"
  if [ "$source" = - ]; then cat >&7 || return 1
  else
    before="$(LC_ALL=C stat -c '%F:%d:%i:%04a:%s:%.9Y' -- "$source" 2>/dev/null)" || {
      if [ ! -e "$source" ] && [ ! -L "$source" ] && [ "$op" = snapshot ]; then source_state=missing
      else warn "无法安全读取准备输入：$source"; return 1; fi
    }
    case "$before" in
      'regular file:'*|'regular empty file:'*)
        limit="${before%:*}"; limit="${limit##*:}"
        dd if="$source" iflag=nofollow,nonblock,count_bytes count="$limit" status=none >&7 || return 1
        ;;
      'symbolic link:'*) [ "$op" = snapshot ] || return 1; source_state="$(fallback_target_state "$source")" || return 1 ;;
      '') [ "$source_state" = missing ] || return 1 ;;
      *) warn "准备输入必须为普通文件：$source"; return 1 ;;
    esac
  fi
  chmod "$mode" /dev/fd/7 || return 1
  fdinfo="$(LC_ALL=C stat -L -c '%F:%d:%i:%04a:%s:%.9Y' /dev/fd/7)" || return 1
  if command -v sha256sum >/dev/null 2>&1; then digest="$(sha256sum < /dev/fd/7)" || return 1
  else digest="$(cksum < /dev/fd/7)" || return 1; fi
  proof="fallback-file:${fdinfo#*:}:$digest"
  byte="$(tail -c 1 /dev/fd/7 | od -An -v -tu1 | tr -d '[:space:]')" || return 1
  if [ -n "$byte" ] && [ "$byte" != 10 ]; then last_lf=0; fi
  if [ "$source" != - ]; then
    after="$(LC_ALL=C stat -c '%F:%d:%i:%04a:%s:%.9Y' -- "$source" 2>/dev/null)" || after=""
    [ "$before" = "$after" ] || { warn "准备输入已并发修改：$source"; return 1; }
    [ -n "$source_state" ] || source_state="fallback-file:${before#*:}:$digest"
    [ -z "$wanted" ] || [ "$source_state" = "$wanted" ] || { warn "私有输入已换主或被修改：$source"; return 1; }
  fi
  if [ "$op" = emit ]; then
    cat /dev/fd/7 || return 1
    gnu_discard_owned "$candidate" "$proof" "$owner" || return 1
    candidate=""; owner=""; proof=""; exec 7>&-
    trap - EXIT
    return 0
  fi
  exec 7>&-
  [ "$(fallback_target_state "$candidate")" = "$proof" ] || { warn "私有文件已换主或被修改：$candidate"; return 1; }
  trap - EXIT
  printf '%s\n%s\n%s' "$candidate" "$proof" "$owner"
  [ "$op" != snapshot ] || printf '\n%s\n%s' "$source_state" "$last_lf"
  return 0
  )
}
fallback_deployment_file() {
  [ "${MV_SUPPORTS_T:-0}" = 1 ] || { warn "无法安全原子替换或核验版本：需要 Perl 或 Python 3 或 GNU mv -T"; return 1; }
  local op="$1" path="$2" current stage_current
  case "$op" in
    state) fallback_target_state "$path"; return $? ;;
    discard) gnu_discard_owned "$path" "$3" "$4"; return $? ;;
    prepare) gnu_owned_io prepare "$path" "$4" "$3" "${5:-}"; return $? ;;
    snapshot) gnu_owned_io snapshot "$3" 0600 "$path"; return $? ;;
    emit) gnu_owned_io emit "${TMPDIR:-/tmp}/agents-read" 0600 "$path" "$3"; return $? ;;
  esac
  current="$(fallback_target_state "$path")" || return 1
  if [ "$5" = uninstall ]; then case "$current" in symlink:*) return 11 ;; esac; fi
  [ "$current" = "$4" ] || { warn "目标已并发修改，未改动：$path"; return 1; }
  case "$current:$5" in symlink:*:link|fallback-file:*) ;; *) warn "提交拒绝目标类型：$path"; return 1 ;; esac
  stage_current="$(fallback_target_state "$3")" || return 1
  [ "$stage_current" = "$6" ] && [ ! -L "$3" ] || { warn "暂存文件已换主或被修改：$3"; return 1; }
  # GNU mv 没有条件 rename；兜底只能在最后核验后紧邻执行 mv -T。
  atomic_replace_file "$3" "$path"
}

# POSIX 没有按目标版本执行条件 rename 的接口；终检与 rename 保持在同一解释器中。
deployment_file() {
  if command -v perl >/dev/null 2>&1; then
    perl -e '
      use Fcntl qw(S_ISREG S_ISLNK O_RDONLY O_WRONLY O_CREAT O_EXCL O_NOFOLLOW O_NONBLOCK);
      use Digest::SHA ();
      use Errno qw(ENOENT EEXIST);
      use Time::HiRes ();
      my ($op, $path, $src, $expected, $policy, $stage_expected, $stage_owner) = @ARGV;
      my $last_lf = 1;
      sub owner { my @s = @_; return @s ? "$s[0]:$s[1]" : ""; }
      sub metadata {
        my @s = @_;
        return join(":", "file", @s[0, 1], sprintf("%04o", $s[2] & 07777), $s[7], sprintf("%.9f", $s[9]));
      }
      sub put_bytes {
        my ($out, $bytes) = @_; my $offset = 0;
        while ($offset < length($bytes)) {
          my $n = syswrite($out, $bytes, length($bytes) - $offset, $offset);
          die "安全写入失败：$!\n" unless defined($n) && $n > 0; $offset += $n;
        }
      }
      sub copy_bytes {
        my ($in, $out, $emit) = @_; my $sha = Digest::SHA->new(256); $last_lf = 1;
        while (1) {
          my $n = sysread($in, my $chunk, 65536);
          die "安全读取失败：$!\n" unless defined($n); last unless $n;
          $sha->add($chunk); $last_lf = substr($chunk, -1) eq "\n" ? 1 : 0;
          put_bytes($out, $chunk) if defined($out);
          put_bytes(\*STDOUT, $chunk) if $emit;
        }
        return $sha->hexdigest;
      }
      sub state {
        my ($check, $wanted, $copy, $emit) = @_; $last_lf = 1;
        my @s = Time::HiRes::lstat($check);
        if (!@s) { return "missing" if $! == ENOENT; die "无法读取目标状态：$check：$!\n"; }
        if (S_ISLNK($s[2])) {
          my $target = readlink($check); die "无法读取链接：$!\n" unless defined($target);
          die "私有输入变为软链接：$check\n" if defined($wanted) && length($wanted);
          return "symlink:" . unpack("H*", $target);
        }
        die "目标必须为普通文件，禁止目录或特殊文件：$check\n" unless S_ISREG($s[2]);
        sysopen(my $in, $check, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or die "目标不可读或无法安全读取：$check：$!\n";
        my @opened = Time::HiRes::stat($in);
        die "目标已并发修改，未改动：$check\n" unless S_ISREG($opened[2]) && metadata(@s) eq metadata(@opened);
        die "私有输入已换主或被修改：$check\n" if defined($wanted) && length($wanted) &&
          metadata(@opened) ne substr($wanted, 0, rindex($wanted, ":"));
        my $digest = copy_bytes($in, $copy, $emit);
        my $actual = metadata(@opened) . ":" . $digest;
        die "目标已并发修改，未改动：$check\n" unless metadata(Time::HiRes::stat($in)) eq metadata(@opened);
        close($in) or die "$!\n";
        my @after = Time::HiRes::lstat($check);
        die "目标已并发修改，未改动：$check\n" unless @after && S_ISREG($after[2]) && metadata(@after) eq metadata(@opened);
        die "私有输入内容已改变：$check\n" if defined($wanted) && length($wanted) && $actual ne $wanted;
        return $actual;
      }
      if ($op eq "discard") {
        my @now = Time::HiRes::lstat($path); exit 0 if !@now && $! == ENOENT;
        my $valid = eval { @now && owner(@now) eq $expected && (S_ISREG($now[2]) || S_ISLNK($now[2])) &&
          (length($src) ? state($path) eq $src : S_ISREG($now[2])); };
        if (!$valid || owner(Time::HiRes::lstat($path)) ne $expected) { print STDERR "清理对象已换主或被修改，未删除：$path\n"; exit 10; }
        unlink($path) or die "安全清理失败：$path：$!\n"; exit 0;
      }
      if ($op eq "prepare" || $op eq "snapshot") {
        my $prefix = $op eq "snapshot" ? $src : $path;
        my ($candidate, $out, $created_owner, $proof, $target_state, @finished);
        my $ok = eval {
          my $allocated = 0;
          for (1..100) {
            $candidate = $prefix . "." . $$ . "." . int(rand(1000000000));
            if (sysopen($out, $candidate, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_NONBLOCK, 0600)) {
              $created_owner = owner(Time::HiRes::stat($out)); $allocated = 1; last;
            }
            next if $! == EEXIST; die "排他创建私有文件失败：$!\n";
          }
          die "无法分配私有文件\n" unless $allocated;
          my $digest;
          if ($op eq "snapshot") {
            $target_state = state($path, undef, $out, 0);
            $digest = $target_state =~ /^file:/ ? (split(/:/, $target_state))[6] : Digest::SHA->new(256)->hexdigest;
          } elsif ($src eq "-") { $digest = copy_bytes(\*STDIN, $out, 0); }
          else {
            my $input_state = state($src, $policy, $out, 0);
            die "准备输入不是普通文件\n" unless $input_state =~ /^file:/;
            $digest = (split(/:/, $input_state))[6];
          }
          my $final_lf = $last_lf;
          chmod($op eq "snapshot" ? 0600 : oct($expected), $out) or die "描述符权限设置失败：$!\n";
          @finished = Time::HiRes::stat($out); $proof = metadata(@finished) . ":" . $digest;
          close($out) or die "$!\n"; undef($out);
          die "私有文件已换主或被修改：$candidate\n" unless state($candidate) eq $proof && owner(Time::HiRes::lstat($candidate)) eq $created_owner;
          print "$candidate\n$proof\n$created_owner";
          print "\n$target_state\n$final_lf" if $op eq "snapshot";
          1;
        };
        if (!$ok) {
          my $failure = $@;
          eval {
            my @now = Time::HiRes::lstat($candidate);
            if (defined($created_owner) && @now && S_ISREG($now[2]) && owner(@now) eq $created_owner &&
                (defined($out) || (defined($proof) && state($candidate) eq $proof))) { unlink($candidate); }
          };
          close($out) if defined($created_owner) && defined($out);
          die "私有文件安全准备失败：$failure";
        }
        exit 0;
      }
      if ($op eq "emit") {
        binmode(STDOUT);
        my @s = Time::HiRes::lstat($path);
        die "私有输入已换主：$path\n" unless @s && owner(@s) eq $expected;
        state($path, $src, undef, 1); exit 0;
      }
      my $current = state($path);
      if ($op eq "state") { print $current; exit 0; }
      die "未知部署文件操作\n" unless $op eq "commit";
      if ($policy eq "uninstall" && $current =~ /^symlink:/) { exit 11; }
      die "目标已并发修改，未改动：$path\n" unless $current eq $expected;
      die "提交拒绝软链接：$path\n" if $current =~ /^symlink:/ && $policy ne "link";
      die "提交目标不是已有普通文件或授权链接：$path\n" unless $current =~ /^(file|symlink):/;
      die "暂存文件已换主：$src\n" unless owner(Time::HiRes::lstat($src)) eq $stage_owner;
      my $actual_stage = state($src, $stage_expected, undef, 0);
      die "暂存文件校验失败：$src\n" unless $actual_stage eq $stage_expected;
      die "目标已并发修改，未改动：$path\n" unless state($path) eq $expected;
      my @last = Time::HiRes::lstat($src);
      die "暂存文件已换主：$src\n" unless @last && S_ISREG($last[2]) && metadata(@last) eq substr($stage_expected, 0, rindex($stage_expected, ":"));
      rename($src, $path) or die "原子提交失败：$path：$!\n";
    ' ${1+"$@"}
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c '
import hashlib, os, secrets, stat, sys
op, path, *args = sys.argv[1:]
last_lf = 1
def owner(item): return f"{item.st_dev}:{item.st_ino}"
def metadata(item): return f"file:{item.st_dev}:{item.st_ino}:{stat.S_IMODE(item.st_mode):04o}:{item.st_size}:{item.st_mtime:.9f}"
def copy_bytes(stream, out=None, emit=False):
    global last_lf
    digest = hashlib.sha256(); last_lf = 1
    while True:
        chunk = stream.read(65536)
        if not chunk: break
        digest.update(chunk); last_lf = int(chunk.endswith(b"\n"))
        if out is not None: out.write(chunk)
        if emit: sys.stdout.buffer.write(chunk)
    if out is not None: out.flush()
    if emit: sys.stdout.buffer.flush()
    return digest.hexdigest()
def state(check, wanted=None, out=None, emit=False):
    global last_lf
    last_lf = 1
    try: item = os.lstat(check)
    except FileNotFoundError: return "missing"
    if stat.S_ISLNK(item.st_mode):
        if wanted: raise RuntimeError(f"私有输入变为软链接：{check}")
        return "symlink:" + os.fsencode(os.readlink(check)).hex()
    if not stat.S_ISREG(item.st_mode): raise RuntimeError(f"目标必须为普通文件，禁止目录或特殊文件：{check}")
    with os.fdopen(os.open(check, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or metadata(opened) != metadata(item): raise RuntimeError(f"目标已并发修改，未改动：{check}")
        if wanted and metadata(opened) != wanted.rsplit(":", 1)[0]: raise RuntimeError(f"私有输入已换主或被修改：{check}")
        digest = copy_bytes(stream, out, emit)
        if metadata(os.fstat(stream.fileno())) != metadata(opened): raise RuntimeError(f"目标已并发修改，未改动：{check}")
    after = os.lstat(check)
    if not stat.S_ISREG(after.st_mode) or metadata(after) != metadata(opened): raise RuntimeError(f"目标已并发修改，未改动：{check}")
    actual = metadata(opened) + ":" + digest
    if wanted and actual != wanted: raise RuntimeError(f"私有输入内容已改变：{check}")
    return actual
if op == "discard":
    proof, expected_owner = args
    try:
        item = os.lstat(path)
        valid = owner(item) == expected_owner and (stat.S_ISREG(item.st_mode) or stat.S_ISLNK(item.st_mode)) and (state(path) == proof if proof else stat.S_ISREG(item.st_mode))
        valid = valid and owner(os.lstat(path)) == expected_owner
    except FileNotFoundError: sys.exit(0)
    except (OSError, RuntimeError): valid = False
    if not valid: print(f"清理对象已换主或被修改，未删除：{path}", file=sys.stderr); sys.exit(10)
    os.unlink(path); sys.exit(0)
if op in ("prepare", "snapshot"):
    prefix = args[0] if op == "snapshot" else path
    created_owner, candidate, out, proof = None, prefix, None, None
    try:
        for attempt in range(100):
            candidate = prefix + "." + str(os.getpid()) + "." + secrets.token_hex(8)
            try: out = os.fdopen(os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "wb")
            except FileExistsError: continue
            created_owner = owner(os.fstat(out.fileno())); break
        else: raise RuntimeError("无法分配私有文件")
        if op == "snapshot":
            target_state = state(path, out=out)
            digest = target_state.split(":")[-1] if target_state.startswith("file:") else hashlib.sha256().hexdigest()
            mode = "0600"
        else:
            src, mode, *wanted = args
            if src == "-": digest = copy_bytes(sys.stdin.buffer, out)
            else:
                input_state = state(src, wanted[0] if wanted else None, out)
                if not input_state.startswith("file:"): raise RuntimeError("准备输入不是普通文件")
                digest = input_state.split(":")[-1]
        final_lf = last_lf
        out.flush(); os.chmod(out.fileno(), int(mode, 8))
        finished = os.fstat(out.fileno()); proof = metadata(finished) + ":" + digest
        out.close(); out = None
        if state(candidate) != proof or owner(os.lstat(candidate)) != created_owner: raise RuntimeError(f"私有文件已换主或被修改：{candidate}")
        sys.stdout.write(candidate + "\n" + proof + "\n" + created_owner)
        if op == "snapshot": sys.stdout.write("\n" + target_state + "\n" + str(final_lf))
    except BaseException as error:
        try:
            item = os.lstat(candidate)
            if created_owner is not None and stat.S_ISREG(item.st_mode) and owner(item) == created_owner and (out is not None or (proof is not None and state(candidate) == proof)): os.unlink(candidate)
        except (OSError, RuntimeError): pass
        if out is not None: out.close()
        raise RuntimeError(f"私有文件安全准备失败：{error}") from error
    sys.exit(0)
if op == "emit":
    proof, expected_owner = args
    if owner(os.lstat(path)) != expected_owner: raise RuntimeError(f"私有输入已换主：{path}")
    state(path, proof, emit=True); sys.exit(0)
current = state(path)
if op == "state": sys.stdout.write(current); sys.exit(0)
if op != "commit": raise RuntimeError("未知部署文件操作")
src, expected, policy, expected_stage, expected_owner = args
if policy == "uninstall" and current.startswith("symlink:"): sys.exit(11)
if current != expected: raise RuntimeError(f"目标已并发修改，未改动：{path}")
if current.startswith("symlink:") and policy != "link": raise RuntimeError(f"提交拒绝软链接：{path}")
if not current.startswith(("file:", "symlink:")): raise RuntimeError(f"提交目标不是已有普通文件或授权链接：{path}")
if owner(os.lstat(src)) != expected_owner: raise RuntimeError(f"暂存文件已换主：{src}")
if state(src, expected_stage) != expected_stage: raise RuntimeError(f"暂存文件校验失败：{src}")
if state(path) != expected: raise RuntimeError(f"目标已并发修改，未改动：{path}")
item = os.lstat(src)
if not stat.S_ISREG(item.st_mode) or metadata(item) != expected_stage.rsplit(":", 1)[0]: raise RuntimeError(f"暂存文件已换主：{src}")
os.replace(src, path)
    ' ${1+"$@"}
  else
    fallback_deployment_file ${1+"$@"}
  fi
  return $?
}

target_state() { deployment_file state "$1"; }
commit_file() {
  if [ "$3" = missing ] && [ "${4:-}" != uninstall ]; then
    atomic_create_file "$1" "$2" "$5" "$6"
  elif [ "$3" = missing ]; then
    warn "卸载目标已消失，禁止新建：$2"
    return 1
  else
    deployment_file commit "$2" "$1" "$3" "$4" "$5" "$6"
  fi
}
capture_snapshot() {
  local record fields status=0 pending_signal=""
  trap 'pending_signal=130' INT; trap 'pending_signal=143' TERM
  record="$(trap '' INT TERM; umask 077; deployment_file snapshot "$AGENTS_TARGET" "${TMPDIR:-/tmp}/agents-snapshot")" || status=$?
  if [ -n "$record" ]; then adopt_temp snapshot "$record" || status=1; fi
  fields="${record#*$'\n'}"; fields="${fields#*$'\n'}"; fields="${fields#*$'\n'}"
  RENDERED_STATE="${fields%%$'\n'*}"; SNAPSHOT_FINAL_LF="${fields#*$'\n'}"
  trap 'exit 130' INT; trap 'exit 143' TERM
  [ -z "$pending_signal" ] || exit "$pending_signal"
  [ "$status" = 0 ] || die "无法读取安全快照"
  SNAPSHOT_READY=1
}
render_checked() {
  local first_line="$1" record status=0 pending_signal=""
  APPLY_SKIPPED=0
  [ "$SNAPSHOT_READY" = 1 ] || capture_snapshot
  if [ "$RENDERED_STATE" = missing ] && [ "$UNINSTALL" = 1 ]; then
    APPLY_SKIPPED=1; assert_rendered_state; log "未找到 $AGENTS_TARGET，无需卸载。"; return 0
  fi
  if skip_uninstall_symlink; then return 0; fi
  discard_temp preview || die "无法清理旧预览"
  trap 'pending_signal=130' INT; trap 'pending_signal=143' TERM
  record="$(
    trap '' INT TERM; umask 077
    render_agents "$SNAPSHOT_FILE" "$first_line" | deployment_file prepare "${TMPDIR:-/tmp}/agents-preview" - 0600
  )" || status=$?
  if [ -n "$record" ]; then adopt_temp preview "$record" || status=1; fi
  trap 'exit 130' INT; trap 'exit 143' TERM
  [ -z "$pending_signal" ] || exit "$pending_signal"
  [ "$status" = 0 ] || die "安全渲染预览失败"
}

assert_rendered_state() {
  local current
  current="$(target_state "$AGENTS_TARGET")" || die "无法核验渲染基准"
  [ "$current" = "$RENDERED_STATE" ] || die "渲染后目标已并发修改，未改动：$AGENTS_TARGET"
}

# 卸载遇到中途切换的链接也只提示，清理尚未提交的临时对象。
skip_uninstall_symlink() {
  if [ "$UNINSTALL" = 1 ] && [ -L "$AGENTS_TARGET" ]; then
    discard_temp apply || die "无法安全清理卸载暂存文件"
    discard_temp backup || die "无法安全清理卸载备份"
    APPLY_TMP=""; BACKUP_TMP=""; APPLY_SKIPPED=1
    warn "$AGENTS_TARGET 是软链接（$(readlink "$AGENTS_TARGET")），卸载未改动链接；请在链接源配置中手动移除当前仓库的 @ 引入。"
    return 0
  fi
  return 1
}

# 用预览文件更新 AGENTS.md；已有文件保留原权限，并通过同目录临时文件原子替换。
# 取得排他创建的链接备份所有权后才登记；子进程忽略短信号直至交付路径。
backup_agents_symlink() {
  local expected="${1:-}"
  case "$expected" in symlink:*) ;; *) die "缺少链接渲染基准，未改动：$AGENTS_TARGET" ;; esac
  pending_signal=""
  trap 'pending_signal=130' INT
  trap 'pending_signal=143' TERM
  backup="$(
    trap '' INT TERM
    if command -v perl >/dev/null 2>&1; then
      perl -e '
        use Errno qw(EEXIST);
        use Fcntl qw(S_ISLNK);
        my ($path, $pid, $expected) = @ARGV;
        die "无效链接渲染基准\n" unless $expected =~ /^symlink:((?:[0-9a-f]{2})+)$/;
        my $link = pack("H*", $1);
        my $actual = readlink($path); die "链接已偏离渲染基准，未改动：$path\n" unless defined($actual) && $actual eq $link;
        for (1..100) {
          my $candidate = $path . ".bak-" . time() . ".$pid." . int(rand(1000000000));
          if (symlink($link, $candidate)) {
            my @created = lstat($candidate);
            die "链接备份创建后已换主，未改动\n" unless @created && S_ISLNK($created[2]) && $created[4] == $> && readlink($candidate) eq $link;
            print "$candidate\n$expected\n$created[0]:$created[1]"; exit 0;
          }
          next if $! == EEXIST;
          die "无法排他备份链接：$!\n";
        }
        die "无法分配唯一链接备份路径\n";
      ' "$AGENTS_TARGET" "$$" "$expected"
    elif command -v python3 >/dev/null 2>&1; then
      python3 -c '
import os, secrets, stat, sys, time
path, pid, expected = sys.argv[1:]
link = bytes.fromhex(expected[len("symlink:"):])
actual = os.fsencode(os.readlink(path))
if not link or actual != link:
    raise RuntimeError(f"链接已偏离渲染基准，未改动：{path}")
link = os.fsdecode(link)
for attempt in range(100):
    candidate = f"{path}.bak-{int(time.time())}.{pid}.{secrets.token_hex(8)}"
    try:
        os.symlink(link, candidate)
    except FileExistsError:
        continue
    created = os.lstat(candidate)
    if not stat.S_ISLNK(created.st_mode) or created.st_uid != os.geteuid() or os.readlink(candidate) != link:
        raise RuntimeError("链接备份创建后已换主，未改动")
    sys.stdout.write(candidate + "\n" + expected + "\n" + f"{created.st_dev}:{created.st_ino}")
    break
else:
    raise RuntimeError("无法分配唯一链接备份路径")
      ' "$AGENTS_TARGET" "$$" "$expected"
    else
      hex="${expected#symlink:}"
      [ -n "$hex" ] && [[ "$hex" != *[!0-9a-f]* ]] || exit 1
      [ "$((${#hex} % 2))" = 0 ] || exit 1
      link=""
      while [ -n "$hex" ]; do
        byte="${hex%"${hex#??}"}"; hex="${hex#??}"
        printf -v byte '%b' "\\x$byte"
        link="$link$byte"
      done
      raw_actual="$(readlink "$AGENTS_TARGET" && printf x)" || exit 1
      raw_actual="${raw_actual%x}"
      actual="${raw_actual%$'\n'}"
      actual_hex="$(printf '%s' "$actual" | od -An -v -tx1 | tr -d '[:space:]')"
      [ "symlink:$actual_hex" = "$expected" ] || { warn "链接已偏离渲染基准，未改动：$AGENTS_TARGET"; exit 1; }
      stamp="$(date +%s)" || exit 1
      for ((attempt=0; attempt<100; attempt++)); do
        candidate="$AGENTS_TARGET.bak-$stamp.$$.$RANDOM$RANDOM"
        if ln -sT -- "$link" "$candidate" 2>/dev/null; then
          created="$(LC_ALL=C stat -c '%F:%d:%i:%u' -- "$candidate")" || exit 1
          [ "${created%%:*}" = 'symbolic link' ] && [ "${created##*:}" = "$EUID" ] || exit 1
          [ "$(fallback_target_state "$candidate")" = "$expected" ] || exit 1
          fields="${created#*:}"; candidate_owner="${fields#*:}"; candidate_owner="${fields%%:*}:${candidate_owner%%:*}"
          printf '%s\n%s\n%s' "$candidate" "$expected" "$candidate_owner"; exit 0
        fi
        [ -e "$candidate" ] || [ -L "$candidate" ] || exit 1
      done
      exit 1
    fi
  )" || die "无法排他备份旧软链接：$AGENTS_TARGET"
  adopt_temp backup "$backup" || die "无法登记备份归属"
  backup="$BACKUP_TMP"
  trap 'exit 130' INT
  trap 'exit 143' TERM
  [ -z "$pending_signal" ] || exit "$pending_signal"
  log "已将旧软链接备份为：$backup"
}

apply_agents() {
  local new="$1" backup="" pending_signal="" replace_status=0
  local permission_fields="" commit_policy=""
  APPLY_SKIPPED=0
  if skip_uninstall_symlink; then return 0; fi
  [ "$UNINSTALL" = 1 ] || check_agents_symlink_target
  assert_rendered_state
  case "$RENDERED_STATE" in
    file:*|fallback-file:*)
      if [ "${PREVIEW_STAGE_STATE##*:}" = "${SNAPSHOT_STAGE_STATE##*:}" ]; then
        assert_rendered_state
        log "AGENTS.md 无需变更：$AGENTS_TARGET"
        return 0
      fi
      ;;
  esac
  if [ "$DRY_RUN" = 1 ]; then
    if [ -L "$AGENTS_TARGET" ]; then
      log "[dry-run] 将把旧软链接备份并替换为普通文件：$AGENTS_TARGET"
    fi
    log "[dry-run] AGENTS.md 将变更为（diff -u 旧 新）："
    if [ -e "$AGENTS_TARGET" ] && [ ! -L "$AGENTS_TARGET" ]; then
      diff -u "$SNAPSHOT_FILE" "$new" || true
    else
      diff -u /dev/null "$new" || true
    fi
    return 0
  fi
  local stage_mode=0600 record status=0
  case "$RENDERED_STATE" in
    file:*|fallback-file:*)
      permission_fields="${RENDERED_STATE#*:}"; permission_fields="${permission_fields#*:}"; permission_fields="${permission_fields#*:}"
      stage_mode="${permission_fields%%:*}"
      ;;
  esac
  trap 'pending_signal=130' INT; trap 'pending_signal=143' TERM
  record="$(trap '' INT TERM; umask 077; deployment_file prepare "$AGENTS_STAGE_DIR/.AGENTS.md" "$new" "$stage_mode" "$PREVIEW_STAGE_STATE")" || status=$?
  if [ -n "$record" ]; then adopt_temp apply "$record" || status=1; fi
  trap 'exit 130' INT; trap 'exit 143' TERM
  [ -z "$pending_signal" ] || exit "$pending_signal"
  [ "$status" = 0 ] || die "配置暂存安全准备失败"
  if skip_uninstall_symlink; then return 0; fi
  [ "$UNINSTALL" = 1 ] || check_agents_symlink_target
  assert_rendered_state
  if [ "$UNINSTALL" = 0 ] && [ -L "$AGENTS_TARGET" ]; then
    backup_agents_symlink "$RENDERED_STATE"
  fi
  [ ! -d "$AGENTS_TARGET" ] || die "AGENTS 目标不能是目录：$AGENTS_TARGET"
  check_target_types
  if skip_uninstall_symlink; then return 0; fi
  [ "$UNINSTALL" = 1 ] || check_agents_symlink_target
  if [ "$UNINSTALL" = 0 ] && [ -L "$AGENTS_TARGET" ] && [ -z "$backup" ]; then
    backup_agents_symlink "$RENDERED_STATE"
    check_target_types
    [ "$UNINSTALL" = 1 ] || check_agents_symlink_target
  fi
  if skip_uninstall_symlink; then return 0; fi
  # 信号只能在登记替换结果后退出，否则成功迁移的备份会被 EXIT trap 删除。
  trap 'pending_signal=130' INT
  trap 'pending_signal=143' TERM
  commit_policy="file"
  if [ "$UNINSTALL" = 1 ]; then commit_policy="uninstall"; elif [ -n "$backup" ]; then commit_policy="link"; fi
  commit_file "$APPLY_TMP" "$AGENTS_TARGET" "$RENDERED_STATE" "$commit_policy" "$APPLY_STAGE_STATE" "$APPLY_STAGE_OWNER" || replace_status=$?
  if [ "$replace_status" = 11 ] && [ "$UNINSTALL" = 1 ]; then
    if skip_uninstall_symlink; then
      trap 'exit 130' INT
      trap 'exit 143' TERM
      [ -z "$pending_signal" ] || exit "$pending_signal"
      return 0
    fi
  fi
  # 子进程可能在 rename 已完成后被信号终止；源临时文件消失也表示替换成功。
  if [ "$replace_status" = 0 ] || { [ ! -e "$APPLY_TMP" ] && [ ! -L "$APPLY_TMP" ]; }; then
    discard_temp apply || true
    BACKUP_TMP=""; BACKUP_STAGE_STATE=""; BACKUP_OWNER=""
    trap 'exit 130' INT
    trap 'exit 143' TERM
    log "已更新：$AGENTS_TARGET"
    if [ -n "$pending_signal" ] || [ "$replace_status" != 0 ]; then
      exit "${pending_signal:-$replace_status}"
    fi
  else
    discard_temp apply || true
    discard_temp backup || true
    APPLY_TMP=""
    BACKUP_TMP=""
    trap 'exit 130' INT
    trap 'exit 143' TERM
    [ -z "$pending_signal" ] || exit "$pending_signal"
    die "原子替换失败，旧配置已保留：$AGENTS_TARGET"
  fi
}

warn_override() {
  if [ "$DEPLOY_CODEX" = 1 ] && [ -e "$OVERRIDE_FILE" ]; then
    warn "检测到 $OVERRIDE_FILE，Codex 会优先读取它并忽略 AGENTS.md；如需让本仓库配置生效，请合并或移除该文件。"
  fi
}

uninstall_current_target() {
  SNAPSHOT_READY=0; RENDERED_STATE=""; SNAPSHOT_FINAL_LF=1; APPLY_SKIPPED=0
  discard_temp apply || die "无法安全清理卸载暂存文件"
  discard_temp preview || die "无法安全清理旧预览"
  discard_temp snapshot || die "无法安全清理旧快照"
  capture_snapshot
  if [ "$RENDERED_STATE" = missing ]; then
    assert_rendered_state
    log "未找到 $AGENTS_TARGET，无需卸载。"
  elif skip_uninstall_symlink; then
    :
  else
    # END 只输出扫描结果，保留 awk 自身的读错误退出码。
    if ! scan_result="$(deployment_file emit "$SNAPSHOT_FILE" "$SNAPSHOT_STAGE_STATE" "$SNAPSHOT_OWNER" |
      P1="@$REPO_PATH/" P2="@$REPO_LOGICAL/" LC_ALL=C awk '
      NR == 1 { sub(/^\357\273\277/, "") }
      index($0, ENVIRON["P1"]) == 1 || index($0, ENVIRON["P2"]) == 1 { found = 1 }
      END { print found ? 0 : 10 }
    ')"; then
      die "读取卸载目标失败：$AGENTS_TARGET"
    fi
    case "$scan_result" in
      0)
        render_checked ""
        if [ "$APPLY_SKIPPED" = 0 ]; then apply_agents "$PREVIEW_FILE"; fi
        if [ "$APPLY_SKIPPED" = 0 ]; then
          preview_nonempty="$(deployment_file emit "$PREVIEW_FILE" "$PREVIEW_STAGE_STATE" "$PREVIEW_OWNER" |
            LC_ALL=C awk '/[^[:space:]]/ { nonempty = 1 } END { print nonempty ? 1 : 0 }')" || die "无法安全核验卸载预览"
          if [ "$preview_nonempty" = 0 ]; then
            log "提示：$AGENTS_TARGET 卸载后没有其他内容，可按需手动删除。"
          fi
        fi
        ;;
      10) assert_rendered_state; log "未找到当前仓库的引入行，原文件保持不变：$AGENTS_TARGET" ;;
      *) die "卸载扫描返回无效结果：$AGENTS_TARGET" ;;
    esac
  fi
  discard_temp apply || true
  discard_temp preview || true
  discard_temp snapshot || true
}

probe_mv_t

if [ "$UNINSTALL" = 1 ]; then
  if [ "$DEPLOY_CODEX" = 1 ]; then
    AGENTS_TARGET="$CODEX_TARGET"
    AGENTS_STAGE_DIR="$CODEX_HOME"
    uninstall_current_target
  fi
  if [ "$DEPLOY_GEMINI" = 1 ] && { [ "$DEPLOY_CODEX" = 0 ] || [ "$CODEX_TARGET" != "$GEMINI_TARGET" ]; }; then
    AGENTS_TARGET="$GEMINI_TARGET"
    AGENTS_STAGE_DIR="$GEMINI_CONFIG_DIR"
    uninstall_current_target
  fi
  [ "$DEPLOY_CODEX" = 1 ] && [ -e "$ENV_FILE" ] && log "提示：$ENV_FILE 未删除，如不再需要可手动删除。"
  warn_override
  exit 0
fi

# 先拉取更新，再检查 profile，避免新增的 profile 因尚未拉取而被误判为不存在。
if [ "$RUN_GIT_PULL" = 1 ] && [ -e "$REPO_PATH/.git" ]; then
  if ! command -v git >/dev/null 2>&1; then
    warn "未找到 git，跳过更新。"
  elif [ "$DRY_RUN" = 1 ]; then
    log "[dry-run] 将执行：git -C \"$REPO_PATH\" pull --ff-only"
  else
    log "更新仓库：$REPO_PATH"
    git -C "$REPO_PATH" pull --ff-only || warn "git pull 失败，继续使用本地文件。"
  fi
fi

# 拉取可能把原本不存在的祖先变成普通文件或链接；mkdir 前重新严格解析。
refresh_target_paths 1
AGENTS_TARGET="${CODEX_TARGET:-$GEMINI_TARGET}"
AGENTS_STAGE_DIR="${AGENTS_TARGET%/*}"
# 拉取后必须存在，且在 mkdir / ln / 写入前再次确认目标安全。
validate_profile 1
check_install_targets

if [ "$DRY_RUN" = 1 ]; then
  [ "$DEPLOY_CODEX" = 1 ] && { [ -d "$CODEX_HOME" ] || log "[dry-run] 将创建目录：$CODEX_HOME"; }
  [ "$DEPLOY_GEMINI" = 1 ] && { [ -d "$GEMINI_CONFIG_DIR" ] || log "[dry-run] 将创建目录：$GEMINI_CONFIG_DIR"; }
  [ -d "$DEV_ROOT" ] || log "[dry-run] 将创建目录：$DEV_ROOT"
else
  mkdir_targets=("$DEV_ROOT")
  [ "$DEPLOY_CODEX" != 1 ] || mkdir_targets+=("$CODEX_HOME")
  [ "$DEPLOY_GEMINI" != 1 ] || mkdir_targets+=("$GEMINI_CONFIG_DIR")
  (umask "$(printf '%03o' "$(( $(umask) & 0077 ))")"; exec mkdir -p "${mkdir_targets[@]}")
  capture_path DEV_ROOT physical_dir "$DEV_ROOT"
  if [ "$DEPLOY_CODEX" = 1 ]; then
    capture_path CODEX_HOME physical_dir "$CODEX_HOME"
    CODEX_TARGET="${CODEX_HOME%/}/AGENTS.md"
    OVERRIDE_FILE="${CODEX_HOME%/}/AGENTS.override.md"
    ENV_FILE="${CODEX_HOME%/}/agent-env.sh"
  fi
  if [ "$DEPLOY_GEMINI" = 1 ]; then
    capture_path GEMINI_CONFIG_DIR physical_dir "$GEMINI_CONFIG_DIR"
    GEMINI_TARGET="${GEMINI_CONFIG_DIR%/}/AGENTS.md"
  fi
  AGENTS_TARGET="${CODEX_TARGET:-$GEMINI_TARGET}"
  AGENTS_STAGE_DIR="${AGENTS_TARGET%/*}"
  check_target_types
  check_all_agents_symlink_targets
  check_env_symlink_target
fi

if [ "$LINK_DEV_DIR" = 1 ]; then
  capture_path DEV_LINK_TARGET env_directory_path "$RAW_DEV_ROOT"
fi
if [ "$LINK_DEV_DIR" = 1 ] && [ "$DEV_ROOT" != "$HOME_DEV" ] && [ "$DEV_LINK_TARGET" != "$HOME_DEV" ]; then
  capture_path DEV_REAL real_dir "$DEV_ROOT"
  [ -n "$DEV_REAL" ] || DEV_REAL="$DEV_ROOT"
  if [ -L "$HOME_DEV" ]; then
    capture_path HOME_DEV_REAL real_dir "$HOME_DEV"
    if [ -z "$HOME_DEV_REAL" ]; then
      warn "$HOME_DEV 是失效软链接（指向 $(readlink "$HOME_DEV")），未改动。"
    elif [ "$HOME_DEV_REAL" != "$DEV_REAL" ]; then
      warn "$HOME_DEV 已经指向 $(readlink "$HOME_DEV")，与 DEV_ROOT=$DEV_ROOT 不一致，未改动。"
    fi
  elif [ -e "$HOME_DEV" ]; then
    capture_path HOME_DEV_REAL real_dir "$HOME_DEV"
    if [ "$HOME_DEV_REAL" != "$DEV_REAL" ]; then
      warn "$HOME_DEV 已存在且不是软链接，未改动。"
    fi
  elif [ "$DRY_RUN" = 1 ]; then
    log "[dry-run] 将创建开发目录软链接：$HOME_DEV -> $DEV_LINK_TARGET"
  else
    if command -v perl >/dev/null 2>&1; then
      perl -e 'symlink($ARGV[0], $ARGV[1]) or die "$!\n"' "$DEV_LINK_TARGET" "$HOME_DEV"
    elif command -v python3 >/dev/null 2>&1; then
      python3 -c 'import os, sys; os.symlink(sys.argv[1], sys.argv[2])' "$DEV_LINK_TARGET" "$HOME_DEV"
    else
      ln -sT -- "$DEV_LINK_TARGET" "$HOME_DEV"
    fi
    log "已创建开发目录软链接：$HOME_DEV -> $DEV_LINK_TARGET"
  fi
fi

if [ "$DEPLOY_CODEX" = 1 ] && [ "$WRITE_ENV_FILE" = 1 ]; then
  capture_path ENV_CODEX_HOME env_directory_path "$RAW_CODEX_HOME"
  [ "$DEPLOY_GEMINI" != 1 ] || capture_path ENV_GEMINI_CONFIG_DIR env_directory_path "$RAW_GEMINI_CONFIG_DIR"
  capture_path ENV_DEV_ROOT env_directory_path "$RAW_DEV_ROOT"
  if [ "$DRY_RUN" = 1 ]; then
    log "[dry-run] 将写入环境变量文件：$ENV_FILE"
  else
    ENV_RENDERED_STATE="$(target_state "$ENV_FILE")" || die "无法读取环境文件渲染基准"
    pending_signal=""
    trap 'pending_signal=130' INT
    trap 'pending_signal=143' TERM
    quote_posix() {
      local escaped
      # 明确检查管道状态；哨兵防止命令替换吞掉 sed 输出的尾部换行。
      escaped="$(printf '%s\n' "$1" | sed "s/'/'\\\\''/g" && printf x)" || {
        warn "环境变量单引号转义失败"
        return 1
      }
      escaped="${escaped%x}"
      escaped="${escaped%$'\n'}"
      printf "'%s'" "$escaped"
    }
    env_prepare_status=0
    env_record="$(
      trap '' INT TERM; umask 077
    {
      write_export() {
        printf 'export %s=' "$1" || return 1
        quote_posix "$2" || return 1
        printf '\n'
      }
      write_export AGENT_REPO_DIR "$REPO_PATH" || exit 1
      write_export AGENTS_PROFILE "$AGENTS_PROFILE" || exit 1
      write_export DEV_ROOT "$ENV_DEV_ROOT" || exit 1
      write_export CODEX_HOME "$ENV_CODEX_HOME" || exit 1
      [ "$DEPLOY_GEMINI" != 1 ] || write_export GEMINI_CONFIG_DIR "$ENV_GEMINI_CONFIG_DIR" || exit 1
    } | deployment_file prepare "$CODEX_HOME/.agent-env.sh" - 0600
    )" || env_prepare_status=$?
    if [ -n "$env_record" ]; then adopt_temp apply "$env_record" || env_prepare_status=1; fi
    trap 'exit 130' INT; trap 'exit 143' TERM
    [ -z "$pending_signal" ] || exit "$pending_signal"
    [ "$env_prepare_status" = 0 ] || die "环境暂存安全准备失败"
    [ ! -d "$ENV_FILE" ] || die "环境文件目标不能是目录：$ENV_FILE"
    check_target_types
    check_env_symlink_target
    if ! commit_file "$APPLY_TMP" "$ENV_FILE" "$ENV_RENDERED_STATE" env "$APPLY_STAGE_STATE" "$APPLY_STAGE_OWNER"; then
      discard_temp apply || true
      APPLY_TMP=""
      die "环境变量文件原子替换失败：$ENV_FILE"
    fi
    discard_temp apply || true
    log "已写入环境变量文件：$ENV_FILE"
  fi
fi

if [ "$DEPLOY_CODEX" = 1 ]; then
  AGENTS_TARGET="$CODEX_TARGET"
  AGENTS_STAGE_DIR="$CODEX_HOME"
  SNAPSHOT_READY=0; RENDERED_STATE=""; SNAPSHOT_FINAL_LF=1; APPLY_SKIPPED=0
  render_checked "@$PROFILE_WRITE_PATH"
  # 保持以下两行顶格对齐以兼容回归测试注入点。
apply_agents "$PREVIEW_FILE"
warn_override
fi

if [ "$DEPLOY_GEMINI" = 1 ] && { [ "$DEPLOY_CODEX" = 0 ] || [ "$CODEX_TARGET" != "$GEMINI_TARGET" ]; }; then
  discard_temp apply || die "无法安全清理暂存文件"
  discard_temp preview || die "无法安全清理旧预览"
  discard_temp snapshot || die "无法安全清理旧快照"
  AGENTS_TARGET="$GEMINI_TARGET"
  AGENTS_STAGE_DIR="$GEMINI_CONFIG_DIR"
  SNAPSHOT_READY=0; RENDERED_STATE=""; SNAPSHOT_FINAL_LF=1; APPLY_SKIPPED=0
  render_checked "@$PROFILE_WRITE_PATH"
  apply_agents "$PREVIEW_FILE"
fi

if [ "$DRY_RUN" = 1 ]; then
  log "[dry-run] 将引入配置：@$PROFILE_WRITE_PATH"
else
  log "已引入配置：@$PROFILE_WRITE_PATH"
fi
log "当前配置："
log "  AGENT_REPO_DIR=$REPO_PATH"
log "  AGENTS_PROFILE=$AGENTS_PROFILE"
log "  DEV_ROOT=$DEV_ROOT"
[ "$DEPLOY_CODEX" != 1 ] || log "  CODEX_HOME=$CODEX_HOME"
[ "$DEPLOY_GEMINI" != 1 ] || log "  GEMINI_CONFIG_DIR=$GEMINI_CONFIG_DIR"

if [ "$DEPLOY_CODEX" = 1 ] && [ "$WRITE_ENV_FILE" = 1 ] && [ "$DRY_RUN" = 0 ]; then
  log "如需在当前 shell 加载环境变量，可执行：source \"$ENV_FILE\""
fi
