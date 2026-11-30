#!/bin/bash
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/local/go/bin:$PATH"
SOURCE="$PROJECT_DIR/vendor/wechat_engine/source/mp_article_downloader_src"
OUTPUT="$PROJECT_DIR/vendor/wechat_engine/mp_article_batch_downloader"
if ! command -v go >/dev/null 2>&1; then
  echo "需要 Go 1.21 或更新版本来编译第三方连接引擎。" >&2
  exit 1
fi
(cd "$SOURCE" && go build -o "$OUTPUT" .)
chmod +x "$OUTPUT"
echo "连接引擎构建完成: $OUTPUT"
