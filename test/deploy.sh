#!/bin/bash
set -e

# ============================================
# 测试环境部署脚本
# 启动/停止/重启测试环境的所有服务
# ============================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.test.yaml"

usage() {
  echo "用法: $0 <command>"
  echo ""
  echo "命令:"
  echo "  up        启动测试环境所有服务"
  echo "  down      停止并移除测试环境所有服务"
  echo "  restart   重启测试环境所有服务"
  echo "  build     构建镜像并启动服务"
  echo "  logs      查看所有服务日志"
  echo "  logs          查看服务日志"
  echo "  status    查看服务运行状态"
  echo "  clean     停止服务并清理所有测试数据"
  echo ""
  echo "示例:"
  echo "  $0 up              # 启动测试环境"
  echo "  $0 logs backend    # 查看后端日志"
  echo "  $0 clean           # 清理测试环境"
}

# 检查 docker compose 命令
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
    echo "======================================"
    echo "  启动测试环境"
    echo "======================================"
    cd "$SCRIPT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" up -d
    echo ""
    echo "测试环境已启动:"
    echo "  访问:  http://localhost:25809"
    ;;

  down)
    echo "关闭测试环境..."
    cd "$SCRIPT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" down
    echo "测试环境已关闭"
    ;;

  restart)
    echo "重启测试环境..."
    cd "$SCRIPT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" restart
    echo "测试环境已重启"
    ;;

  build)
    echo "======================================"
    echo "  构建并启动测试环境"
    echo "======================================"
    cd "$SCRIPT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" build --no-cache
    $COMPOSE_CMD -f "$COMPOSE_FILE" up -d
    echo ""
    echo "测试环境已构建并启动:"
    echo "  访问:  http://localhost:25809"
    ;;

  logs)
    cd "$SCRIPT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" logs -f
    ;;

  status)
    cd "$SCRIPT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" ps
    ;;

  clean)
    echo "======================================"
    echo "  清理测试环境"
    echo "======================================"
    cd "$SCRIPT_DIR"
    $COMPOSE_CMD -f "$COMPOSE_FILE" down -v --remove-orphans
    echo ""
    read -p "是否删除测试数据目录? [y/N] " -n 1 -r
    echo
    if [[ $REPLY =~ ^[Yy]$ ]]; then
      rm -rf "$SCRIPT_DIR/data"
      echo "测试数据已删除"
    else
      echo "保留测试数据目录: $SCRIPT_DIR/data"
    fi
    echo "清理完成"
    ;;

  *)
    usage
    exit 1
    ;;
esac
