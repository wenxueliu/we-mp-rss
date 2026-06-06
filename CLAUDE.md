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

### 前端开发

修改前端代码后，重新编译并同步到测试环境：

```bash
cd services/shiji/web_ui && npm run build && cp -r dist/* ../static/ && cd .. && bash test/deploy.sh restart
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

## 采集器进程管理（宿主机）

采集框架（`collectors/framework/`）在宿主机直接运行，不打包进 Docker 容器。详见 ADR-0004。

### 启动

```bash
cd /home/chengnanfeng/code/second_brain/services/shiji/

# 生产环境（使用默认数据库 pro/data/db.db）
nohup python3 main.py collector --poll-interval 60 > /tmp/collector.log 2>&1 &

# 测试环境（指定测试数据库）
nohup python3 main.py collector --db sqlite:///test/data/db_test.db --poll-interval 60 > /tmp/collector_test.log 2>&1 &
```

- `--poll-interval`：DB 轮询间隔（秒），默认 60
- `--db`：覆盖数据库连接，测试环境必传

### 查看状态

```bash
ps aux | grep "main.py collector" | grep -v grep
```

正常输出示例：
```
chengnanfeng  179036  ... python3 main.py collector --db sqlite:///test/data/db_test.db --poll-interval 60
```

### 停止

```bash
# 通过 PID 停止
kill <PID>

# 或一次性停止所有采集器进程
pkill -f "main.py collector"
```

### 日志

```bash
# 实时查看
tail -f /tmp/collector.log          # 生产环境
tail -f /tmp/collector_test.log     # 测试环境
```