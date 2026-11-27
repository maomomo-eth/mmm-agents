<!-- markdownlint-disable-file MD041 -->
## macOS 容器约定

macOS 不默认假设已经安装 Docker Desktop、Colima 或 Podman。

如果项目需要 Docker，先检查本机是否已有可用容器环境；未确认前，不要直接执行 Docker / Docker Compose 命令，也不要主动把项目改造成 Docker 方案。

确认可用后，Docker 相关项目仍默认放在 `~/dev/docker/`；只有在用户明确要求清空数据时，才使用 `docker compose down -v`。
