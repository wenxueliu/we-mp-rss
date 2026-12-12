#!/usr/bin/env bash
# 启动宿主机微信授权 daemon（纯 HTTP 实现，无需浏览器；详见 host_auth/daemon.py）
# 用法: bash host_auth/start.sh
set -e
cd "$(dirname "$0")/.."

PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
"$PY" -c "import requests" 2>/dev/null || { echo "缺少 requests"; exit 1; }

nohup "$PY" host_auth/daemon.py >> host_auth/daemon.log 2>&1 &
echo "daemon 已启动 pid=$! ，日志: host_auth/daemon.log"
