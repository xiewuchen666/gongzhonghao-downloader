#!/bin/bash
# Shared by Finder-friendly .command entry points. Never depends on cwd.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

fail() {
    echo ""
    echo "$1"
    if [[ -t 0 ]]; then read -r -p "按回车键关闭窗口…"; fi
    exit 1
}

find_python() {
    local candidate
    for candidate in "${WECHAT_PYTHON:-}" "$PROJECT_DIR/.venv/bin/python" /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3)"; do
        [[ -n "$candidate" && -x "$candidate" ]] || continue
        if "$candidate" -c 'import sys, tkinter; assert sys.version_info >= (3, 10)' >/dev/null 2>&1; then
            PYTHON_BIN="$candidate"
            return 0
        fi
    done
    echo "需要 Python 3.10 以上版本，并且包含 Tk 图形组件。"
    echo "Homebrew 用户可运行：brew install python@3.14 python-tk@3.14"
    echo "也可以从 https://www.python.org/downloads/macos/ 安装含 Tk 的 Python。"
    fail "安装后重新双击此脚本。可通过 WECHAT_PYTHON 指定解释器路径。"
}

prepare_environment() {
    find_python
    if [[ ! -x "$PROJECT_DIR/.venv/bin/python" ]]; then
        "$PYTHON_BIN" -m venv "$PROJECT_DIR/.venv" || fail "创建虚拟环境失败。"
    fi
    PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"
    "$PYTHON_BIN" -c 'import tkinter' >/dev/null 2>&1 || fail "项目虚拟环境缺少 Tk。请移走 .venv 后重新安装依赖。"
    cd "$PROJECT_DIR" || fail "无法进入项目目录。"
}
