#!/bin/sh
# 产出服务的启动脚本（CONVENTIONS.md §1）。
#
# * 前台启动，不 daemonize —— 评审的 harness 靠进程存活判断服务在跑。
# * 监听环境变量 PORT，默认 8080；地址固定 127.0.0.1。
# * 零第三方依赖：只要机器上有 python3 (>=3.10) 就能起来，不需要 pip install、
#   不需要网络、不需要 venv。
#
# 这个文件是模板，agent 不需要改它。端口与地址由 runtime/main.py 从环境变量读取，
# 生成代码改不到。
set -eu

cd "$(dirname "$0")"

PORT="${PORT:-8080}"
export PORT
export HOST="${HOST:-127.0.0.1}"
export PYTHONUNBUFFERED=1
# 让 app/ 与 runtime/ 可被 import，并且不受调用方 CWD 影响。
export PYTHONPATH="$(pwd)${PYTHONPATH:+:$PYTHONPATH}"

PYTHON="${PYTHON:-python3}"

exec "$PYTHON" -m runtime.main
