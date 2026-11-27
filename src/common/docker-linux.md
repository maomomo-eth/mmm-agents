<!-- markdownlint-disable-file MD041 -->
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
