#!/bin/bash
set -e
source "$(dirname "$0")/scripts/environment.sh"
prepare_environment
"$PYTHON_BIN" -m pip install -r requirements-build.txt || fail "打包依赖安装失败。"
"$PYTHON_BIN" scripts/make_icon.py || fail "生成图标失败。"
bash scripts/build_wechat_engine.sh || fail "构建微信连接引擎失败。请先安装 Go 1.21+。"
bash scripts/build_connection_helper.sh || fail "编译本机连接辅助程序失败。请先安装 Xcode Command Line Tools。"
export PYINSTALLER_CONFIG_DIR="$PROJECT_DIR/build/pyinstaller-cache"
"$PYTHON_BIN" -m PyInstaller --noconfirm --clean --distpath dist --workpath build macOS.spec || fail "打包失败。"
echo "完成：$PROJECT_DIR/dist/公众号下载助手.app"
open "$PROJECT_DIR/dist" || true
if [[ -t 0 ]]; then read -r -p "按回车键关闭窗口…"; fi
