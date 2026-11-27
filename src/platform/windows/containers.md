<!-- markdownlint-disable-file MD041 -->
## Windows 容器约定

Windows 不默认假设已经配置 Docker。除非用户明确要求安装或使用 Docker，否则先检查环境中是否已有可用容器运行时；未确认前，不要主动执行 Docker / Docker Compose 命令，也不要按 Docker 方案改造项目。

如果项目文档只提供 Docker 方案，优先寻找可直接运行的方式；确实无法绕开时，先说明依赖 Docker 的原因和影响，再等待用户确认。
