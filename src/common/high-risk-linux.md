<!-- markdownlint-disable-file MD041 -->
### 高风险命令

避免主动执行会破坏用户数据或回滚用户修改的命令，除非用户明确要求。高风险命令包括但不限于：

```bash
git reset --hard
git checkout -- .
git clean -fd
rm -rf
docker compose down -v
docker volume rm
```

如确实需要删除文件、清空数据、重置仓库或删除 Docker volume，必须先说明影响范围，再执行。
