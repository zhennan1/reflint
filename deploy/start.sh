#!/bin/bash
# 启动 Web 服务，只监听本机，由 Cloudflare Tunnel 或 nginx 对外。任务存在进程内存中，只能用一个 worker。
cd "$(dirname "$0")/.." || exit 1
if [ -f .env ]; then set -a; source .env; set +a; fi
exec .venv/bin/uvicorn reflint.web:app --host 127.0.0.1 --port "${PORT:-18766}" --workers 1 --no-access-log
