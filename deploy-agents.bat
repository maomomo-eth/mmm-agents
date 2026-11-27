@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Save the current code page before switching to UTF-8 (keep this block ASCII-only).
set "OLD_CP="
for /f "tokens=2 delims=:." %%A in ('chcp') do set "OLD_CP=%%A"
if defined OLD_CP set "OLD_CP=%OLD_CP: =%"
chcp 65001 >nul

rem 将本仓库的 AGENTS-*.md 以 "@绝对路径" 方式引入到 Codex 与 Gemini/Antigravity 全局 AGENTS.md（Windows）。
rem 注意：本文件必须以 CRLF 换行保存（已由 .gitattributes 锁定）；结束时会恢复原代码页。

set "EXIT_CODE=0"
set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~-1%"=="\" if not "%SCRIPT_DIR:~-2%"==":\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"

if not defined AGENT_REPO_DIR set "AGENT_REPO_DIR=%SCRIPT_DIR%"
if not defined AGENTS_PROFILE set "AGENTS_PROFILE=AGENTS-WINDOWS.md"
if not defined DEV_ROOT set "DEV_ROOT=C:\dev"
if not defined CODEX_HOME set "CODEX_HOME=%USERPROFILE%\.codex"
if not defined GEMINI_CONFIG_DIR set "GEMINI_CONFIG_DIR=%USERPROFILE%\.gemini\config"

set "DEPLOY_CODEX=1"
set "DEPLOY_GEMINI=1"
set "RUN_GIT_PULL=1"
set "WRITE_ENV=1"

rem 参数解析不使用括号代码块，避免路径中的 ) 等字符破坏解析。
:parse_args
if "%~1"=="" goto after_parse
if /I "%~1"=="--profile" goto opt_profile
if /I "%~1"=="--repo-dir" goto opt_repo_dir
if /I "%~1"=="--codex-home" goto opt_codex_home
if /I "%~1"=="--gemini-config-dir" goto opt_gemini_config_dir
if /I "%~1"=="--dev-root" goto opt_dev_root
if /I "%~1"=="--no-codex" goto opt_no_codex
if /I "%~1"=="--no-gemini" goto opt_no_gemini
if /I "%~1"=="--only-codex" goto opt_only_codex
if /I "%~1"=="--only-gemini" goto opt_only_gemini
if /I "%~1"=="--no-git-pull" goto opt_no_git_pull
if /I "%~1"=="--no-env-write" goto opt_no_env_write
if /I "%~1"=="-h" goto show_help
if /I "%~1"=="--help" goto show_help
echo 未知参数："%~1"
goto help_error

:opt_profile
if "%~2"=="" goto missing_value
set "OPTION_VALUE=%~2"
if "%OPTION_VALUE:~0,1%"=="-" goto missing_value
set "AGENTS_PROFILE=%~2"
shift
shift
goto parse_args

:opt_repo_dir
if "%~2"=="" goto missing_value
set "OPTION_VALUE=%~2"
if "%OPTION_VALUE:~0,1%"=="-" goto missing_value
set "AGENT_REPO_DIR=%~2"
shift
shift
goto parse_args

:opt_codex_home
if "%~2"=="" goto missing_value
set "OPTION_VALUE=%~2"
if "%OPTION_VALUE:~0,1%"=="-" goto missing_value
set "CODEX_HOME=%~2"
shift
shift
goto parse_args

:opt_gemini_config_dir
if "%~2"=="" goto missing_value
set "OPTION_VALUE=%~2"
if "%OPTION_VALUE:~0,1%"=="-" goto missing_value
set "GEMINI_CONFIG_DIR=%~2"
shift
shift
goto parse_args

:opt_dev_root
if "%~2"=="" goto missing_value
set "OPTION_VALUE=%~2"
if "%OPTION_VALUE:~0,1%"=="-" goto missing_value
set "DEV_ROOT=%~2"
shift
shift
goto parse_args

:opt_no_codex
set "DEPLOY_CODEX=0"
shift
goto parse_args

:opt_no_gemini
set "DEPLOY_GEMINI=0"
shift
goto parse_args

:opt_only_codex
set "DEPLOY_CODEX=1"
set "DEPLOY_GEMINI=0"
shift
goto parse_args

:opt_only_gemini
set "DEPLOY_CODEX=0"
set "DEPLOY_GEMINI=1"
shift
goto parse_args

:opt_no_git_pull
set "RUN_GIT_PULL=0"
shift
goto parse_args

:opt_no_env_write
set "WRITE_ENV=0"
shift
goto parse_args

:missing_value
echo 参数 "%~1" 缺少取值。
goto help_error

:after_parse
if "%DEPLOY_CODEX%"=="0" if "%DEPLOY_GEMINI%"=="0" goto no_targets
if not exist "%AGENT_REPO_DIR%\" goto repo_missing

rem 规范化为绝对路径，并去掉末尾的反斜杠（保留 C:\ 这类根目录）。
for %%I in ("%AGENT_REPO_DIR%") do set "REPO_PATH=%%~fI"
if "%REPO_PATH:~-1%"=="\" if not "%REPO_PATH:~-2%"==":\" set "REPO_PATH=%REPO_PATH:~0,-1%"
for %%I in ("%DEV_ROOT%") do set "DEV_ROOT=%%~fI"
if "%DEV_ROOT:~-1%"=="\" if not "%DEV_ROOT:~-2%"==":\" set "DEV_ROOT=%DEV_ROOT:~0,-1%"
for %%I in ("%CODEX_HOME%") do set "CODEX_HOME=%%~fI"
if "%CODEX_HOME:~-1%"=="\" if not "%CODEX_HOME:~-2%"==":\" set "CODEX_HOME=%CODEX_HOME:~0,-1%"
set "AGENTS_TARGET=%CODEX_HOME%\AGENTS.md"
for %%I in ("%GEMINI_CONFIG_DIR%") do set "GEMINI_CONFIG_DIR=%%~fI"
if "%GEMINI_CONFIG_DIR:~-1%"=="\" if not "%GEMINI_CONFIG_DIR:~-2%"==":\" set "GEMINI_CONFIG_DIR=%GEMINI_CONFIG_DIR:~0,-1%"
set "GEMINI_TARGET=%GEMINI_CONFIG_DIR%\AGENTS.md"

rem 验证 profile 与重解析点，必须在 git pull / mkdir 等副作用之前完成。
set "DEPLOY_PS1=%SCRIPT_DIR%\deploy-agents.ps1"
PowerShell -NoProfile -ExecutionPolicy Bypass -File "%DEPLOY_PS1%" -Mode Check
if errorlevel 1 goto check_failed

if "%RUN_GIT_PULL%"=="1" call :git_pull
PowerShell -NoProfile -ExecutionPolicy Bypass -File "%DEPLOY_PS1%" -Mode Validate
if errorlevel 1 goto check_failed

if not exist "%DEV_ROOT%\" mkdir "%DEV_ROOT%"
if not exist "%DEV_ROOT%\" goto mkdir_failed
if "%DEPLOY_CODEX%"=="1" if not exist "%CODEX_HOME%\" mkdir "%CODEX_HOME%"
if "%DEPLOY_CODEX%"=="1" if not exist "%CODEX_HOME%\" goto mkdir_failed
if "%DEPLOY_GEMINI%"=="1" if not exist "%GEMINI_CONFIG_DIR%\" mkdir "%GEMINI_CONFIG_DIR%"
if "%DEPLOY_GEMINI%"=="1" if not exist "%GEMINI_CONFIG_DIR%\" goto mkdir_failed

rem 辅助脚本在读取目标之前再次检测 ReparsePoint；同目录临时文件原子替换。
PowerShell -NoProfile -ExecutionPolicy Bypass -File "%DEPLOY_PS1%" -Mode Apply
if errorlevel 1 goto write_failed
if "%WRITE_ENV%"=="1" call :write_env
if errorlevel 1 goto env_failed

if "%DEPLOY_CODEX%"=="1" if exist "%CODEX_HOME%\AGENTS.override.md" echo 警告：检测到 "%CODEX_HOME%\AGENTS.override.md"，Codex 会优先读取它并忽略 AGENTS.md；如需让本仓库配置生效，请合并或移除该文件。

if "%DEPLOY_CODEX%"=="1" echo 安装完成："%AGENTS_TARGET%"
if "%DEPLOY_GEMINI%"=="1" echo 安装完成："%GEMINI_TARGET%"
echo 当前配置：
echo   AGENT_REPO_DIR="%REPO_PATH%"
echo   AGENTS_PROFILE="%AGENTS_PROFILE%"
echo   DEV_ROOT="%DEV_ROOT%"
if "%DEPLOY_CODEX%"=="1" echo   CODEX_HOME="%CODEX_HOME%"
if "%DEPLOY_GEMINI%"=="1" echo   GEMINI_CONFIG_DIR="%GEMINI_CONFIG_DIR%"
if "%WRITE_ENV%"=="1" echo 注意：写入的用户环境变量会在新打开的终端中生效。
goto finish

:git_pull
if not exist "%REPO_PATH%\.git" exit /b 0
where git >nul 2>nul
if errorlevel 1 goto git_missing
echo 更新仓库："%REPO_PATH%"
set "GIT_REPO_PATH=%REPO_PATH%"
if "%REPO_PATH:~-1%"=="\" set "GIT_REPO_PATH=%REPO_PATH%."
git -C "%GIT_REPO_PATH%" pull --ff-only
if errorlevel 1 echo 警告：git pull 失败，继续使用本地文件。
exit /b 0

:git_missing
echo 警告：未找到 git 命令，跳过更新。
exit /b 0

:write_env
rem 使用 [Environment]::SetEnvironmentVariable，保留 D:\ 等原始规范路径并检查错误。
PowerShell -NoProfile -ExecutionPolicy Bypass -File "%DEPLOY_PS1%" -Mode Environment
exit /b %errorlevel%

:no_targets
echo 错误：不能同时跳过 Codex 和 Gemini 部署。
set "EXIT_CODE=1"
goto finish

:repo_missing
echo 仓库目录不存在："%AGENT_REPO_DIR%"
set "EXIT_CODE=1"
goto finish

:check_failed
echo 部署前检查失败，请查看上方路径或链接原因；尚未写入 AGENTS.md。
set "EXIT_CODE=1"
goto finish

:mkdir_failed
echo 创建目录失败："%DEV_ROOT%"、"%CODEX_HOME%" 或 "%GEMINI_CONFIG_DIR%"
set "EXIT_CODE=1"
goto finish

:env_failed
echo AGENTS.md 已更新，但用户环境变量持久化失败；请查看上方变量及原因。
set "EXIT_CODE=1"
goto finish

:write_failed
echo 写入 AGENTS 引入文件失败
set "EXIT_CODE=1"
goto finish

:show_help
call :print_help
goto finish

:help_error
call :print_help
set "EXIT_CODE=1"
goto finish

:print_help
echo 用法：
echo   deploy-agents.bat [选项]
echo.
echo 选项：
echo   --profile ^<文件名^>           指定 AGENTS 版本，默认 AGENTS-WINDOWS.md
echo   --repo-dir ^<目录^>            指定仓库目录，默认脚本所在目录
echo   --codex-home ^<目录^>          指定 Codex 配置目录，默认 %%USERPROFILE%%\.codex
echo   --gemini-config-dir ^<目录^>   指定 Gemini/Antigravity 配置目录，默认 %%USERPROFILE%%\.gemini\config
echo   --dev-root ^<目录^>            指定开发根目录，默认 C:\dev
echo   --no-codex                   跳过 Codex 部署
echo   --no-gemini                  跳过 Gemini/Antigravity 部署
echo   --only-codex                 仅部署 Codex
echo   --only-gemini                仅部署 Gemini/Antigravity
echo   --no-git-pull                不执行 git pull --ff-only
echo   --no-env-write               不写入用户环境变量
echo   -h, --help                   显示帮助
echo.
echo 示例：
echo   deploy-agents.bat --profile AGENTS-WINDOWS.md --dev-root C:\dev
exit /b 0

:finish
if defined OLD_CP chcp %OLD_CP% >nul 2>nul
endlocal & exit /b %EXIT_CODE%
