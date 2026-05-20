#!/bin/bash
set -e

# ============================================
# 测试环境构建脚本
# 构建测试环境的 Docker 镜像
# ============================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

echo "======================================"
echo "  测试环境 Docker 镜像构建"
echo "======================================"
echo "项目目录: $PROJECT_DIR"
echo ""

# 1. 编译前端
echo "[1/2] 编译前端..."
cd "$PROJECT_DIR/web_ui"
npm ci
npm run build
echo "前端编译完成，复制到 static/..."
rm -rf "$PROJECT_DIR/static/"*
cp -rf dist/* "$PROJECT_DIR/static/"

# 2. 构建 Docker 镜像（单个容器，前后端一体）
echo ""
echo "[2/2] 构建镜像 (we-mp-rss-backend:test)..."
cd "$PROJECT_DIR"
docker build \
  --platform linux/amd64 \
  -t we-mp-rss-backend:test \
  -f Dockerfile \
  .

echo ""
echo "构建完成: we-mp-rss-backend:test"
