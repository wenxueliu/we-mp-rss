#!/bin/bash
set -e

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE_NAME=${IMAGE_NAME:-we-mp-rss:latest}

echo "======================================"
echo "  生产环境 Docker 镜像构建"
echo "======================================"
echo "项目目录: $PROJECT_DIR"
echo "镜像标签: $IMAGE_NAME"
echo ""

# 1. 编译前端
echo "[1/2] 编译前端..."
cd "$PROJECT_DIR/web_ui"
npm ci
npm run build
echo "前端编译完成，复制到 static/..."
rm -rf "$PROJECT_DIR/static/"*
cp -rf dist/* "$PROJECT_DIR/static/"

# 2. 构建 Docker 镜像
echo ""
echo "[2/2] 构建 Docker 镜像..."
cd "$PROJECT_DIR"
docker build \
  -t "$IMAGE_NAME" \
  -f Dockerfile \
  .

echo ""
echo "构建完成: $IMAGE_NAME"
echo ""
echo "使用方式:"
echo "  docker run -d --name we-mp-rss -p 25808:8001 $IMAGE_NAME"
echo "  或通过 docker-compose 部署: docker compose -f pro/docker-compose.yaml up -d"
