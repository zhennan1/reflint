#!/bin/bash
# 服务没在运行时，在 tmux 会话 reflintweb 中启动。可以放进 crontab 定时执行。
cd "$(dirname "$0")/.." || exit 1
tmux has-session -t reflintweb 2>/dev/null || tmux new-session -d -s reflintweb "bash deploy/start.sh >> web.log 2>&1"
