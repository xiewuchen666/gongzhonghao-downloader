#!/bin/bash
set -e
source "$(dirname "$0")/scripts/environment.sh"
prepare_environment
if ! "$PYTHON_BIN" -c 'import requests, bs4, browser_cookie3, customtkinter, openpyxl, PIL' >/dev/null 2>&1; then
    echo "首次启动，正在安装依赖…"
    "$PYTHON_BIN" -m pip install -r "$PROJECT_DIR/requirements.txt" || fail "依赖安装失败，请检查网络后重试。"
fi
"$PYTHON_BIN" "$PROJECT_DIR/app.py" || fail "启动失败，请查看上方错误信息。"
