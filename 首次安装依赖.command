#!/bin/bash
set -e
source "$(dirname "$0")/scripts/environment.sh"
prepare_environment
echo "正在安装公众号下载助手的运行依赖…"
"$PYTHON_BIN" -m pip install -r "$PROJECT_DIR/requirements.txt" || fail "安装失败，请检查网络后重试。"
echo "安装完成。现在可以双击“启动工具.command”。"
if [[ -t 0 ]]; then read -r -p "按回车键关闭窗口…"; fi
