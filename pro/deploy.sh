#!/bin/bash
set -e

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
COMPOSE_FILE="$PROJECT_DIR/pro/docker-compose.yaml"

usage() {
  echo "用法: $0 <command>"
  echo ""
  echo "命令:"
  echo "  up        启动生产环境所有服务"
  echo "  down      停止并移除所有服务"
  echo "  restart   重启所有服务"
  echo "  build     构建镜像并启动服务"
  echo "  logs      查看所有服务日志"
  echo "  status    查看服务运行状态"
  echo "  clean     停止服务并清理数据卷"
}

get_compose_cmd() {
  if docker compose version &>/dev/null; then
    echo "docker compose"
  else
    echo "docker-compose"
  fi
}

COMPOSE_CMD=$(get_compose_cmd)

case "${1:-}" in
  up)
    echo "启动生产环境..."
    cd "$PROJECT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" up -d
    echo ""
    echo "生产环境已启动:"
    echo "  访问: http://localhost:25808"
    ;;

  down)
    echo "关闭生产环境..."
    cd "$PROJECT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" down
    echo "生产环境已关闭"
    ;;

  restart)
    echo "重启生产环境..."
    cd "$PROJECT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" restart
    echo "生产环境已重启"
    ;;

  build)
    echo "构建并启动生产环境..."
    cd "$PROJECT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" build --no-cache
    $COMPOSE_CMD -f "$COMPOSE_FILE" up -d
    echo ""
    echo "生产环境已构建并启动:"
    echo "  访问: http://localhost:25808"
    ;;

  logs)
    cd "$PROJECT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" logs -f
    ;;

  status)
    cd "$PROJECT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" ps
    ;;

  clean)
    echo "清理生产环境..."
    cd "$PROJECT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" down -v --remove-orphans
    echo "清理完成"
    ;;

  *)
    usage
    exit 1
    ;;
esac
