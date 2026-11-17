"""Exercise all export modes with local fixtures and a real headless browser.

No cookies or live WeChat content are accessed. Outputs go to tmp/smoke-test.
Run with the project's Python on macOS; a local Chromium browser is required.
"""
import io
import sys
import threading
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageDraw

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from app import App

image = Image.new("RGB", (900, 240), "#e9f5ee")
draw = ImageDraw.Draw(image)
draw.rounded_rectangle((40, 40, 860, 200), radius=20, fill="#24835e")
draw.text((80, 100), "LOCAL IMAGE EXPORT TEST", fill="white")
buffer = io.BytesIO()
image.save(buffer, format="PNG")
IMAGE_DATA = buffer.getvalue()


class FixtureServer(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/image.png":
            body, content_type, status = IMAGE_DATA, "image/png", 200
        elif self.path.startswith("/article"):
            body = '''<!doctype html><html><head><meta charset="utf-8"></head><body>
<div id="img-content"><h1 id="activity-name">macOS 导出验证</h1>
<span id="js_name">本地测试公众号</span><span id="publish_time">2026年10月7日</span>
<div id="js_content"><p>这是一篇本地测试文章，用于验证中文、图片和文件导出。</p>
<p style="color:#24835e"><strong>强调文字与颜色应当保留。</strong></p>
<img data-src="/image.png" style="width:100%">
<p>图片后的正文应当完整显示。</p></div></div></body></html>'''.encode()
            content_type, status = "text/html; charset=utf-8", 200
        else:
            body, content_type, status = b"not found", "text/plain", 404
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    output_root = PROJECT / "tmp" / "smoke-test"
    output_root.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="run-", dir=output_root))
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        for mode in ("text", "images", "pdf"):
            app = App.__new__(App)
            app.closed = False
            logs = []
            app.log = logs.append
            app.post_ui = lambda callback: None  # Avoid dialogs in a CLI integration test.
            app._download_worker([base + "/article"], str(output / mode), mode, False)
            if "成功: 1/1" not in logs:
                raise AssertionError("\n".join(logs))
            print(f"{mode.upper()}_EXPORT_OK")
        app._download_worker([base + "/article-a", base + "/bad", base + "/article-b"], str(output / "batch"), "text", False)
        assert "成功: 2/3" in logs, "Failed batch item must not stop later articles"
        assert len(list((output / "batch").glob("*/*.txt"))) == 2
        print("BATCH_FAILURE_CONTINUATION_OK")
        pdf = next((output / "pdf").glob("*/*.pdf"))
        assert pdf.read_bytes().startswith(b"%PDF-")
        print(f"PDF: {pdf}")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
