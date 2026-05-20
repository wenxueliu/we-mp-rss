# gstack

Use the `/browse` skill from gstack for all web browsing. Never use `mcp__claude-in-chrome__*` tools.

## Available Skills

/office-hours, /plan-ceo-review, /plan-eng-review, /plan-design-review, /design-consultation, /design-shotgun, /design-html, /review, /ship, /land-and-deploy, /canary, /benchmark, /browse, /connect-chrome, /qa, /qa-only, /design-review, /setup-browser-cookies, /setup-deploy, /retro, /investigate, /document-release, /codex, /cso, /autoplan, /plan-devex-review, /devex-review, /careful, /freeze, /guard, /unfreeze, /gstack-upgrade, /learn

## 测试环境

### 构建镜像

```bash
bash test/build.sh
```

编译前端并构建 Docker 镜像 `we-mp-rss-backend:test`。

### 管理服务

```bash
bash test/deploy.sh up          # 启动测试环境
bash test/deploy.sh down        # 停止服务
bash test/deploy.sh restart     # 重启服务
bash test/deploy.sh build       # 构建镜像并启动
bash test/deploy.sh logs        # 查看日志
bash test/deploy.sh status      # 查看运行状态
bash test/deploy.sh clean       # 停止并清理数据
```

启动后访问 `http://0.0.0.0:25809`，账号 `admin / admin@123`。

- 监听 `0.0.0.0`，局域网内其他设备也可访问
- 测试环境使用 SQLite，数据文件在 `test/data/db_test.db`
- 源码通过 volume 挂载，修改代码自动热重载，无需重新构建镜像
- 端口映射：宿主机 `25809` → 容器 `8001`

## 生产环境

```
services/shiji/
└── pro/
    ├── build.sh              # 构建脚本（编译前端 + docker build，镜像 we-mp-rss:latest）
    ├── deploy.sh             # 部署管理脚本
    ├── docker-compose.yaml   # 生产环境 Docker Compose
    └── .env                  # 生产环境变量
```

### 构建镜像

```bash
bash pro/build.sh
```

编译前端并构建 Docker 镜像 `we-mp-rss:latest`，可通过 `IMAGE_NAME` 自定义标签。

### 管理服务

```bash
bash pro/deploy.sh up          # 启动生产环境
bash pro/deploy.sh down        # 停止服务
bash pro/deploy.sh restart     # 重启服务
bash pro/deploy.sh build       # 构建镜像并启动
bash pro/deploy.sh logs        # 查看日志
bash pro/deploy.sh status      # 查看运行状态
bash pro/deploy.sh clean       # 停止并清理数据卷
```

启动后访问 `http://0.0.0.0:25808`。

- 使用 SQLite，数据文件在 `pro/data/db.db`
- 端口映射：宿主机 `25808` → 容器 `8001`