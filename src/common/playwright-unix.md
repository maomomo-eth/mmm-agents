<!-- markdownlint-disable-file MD041 -->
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
