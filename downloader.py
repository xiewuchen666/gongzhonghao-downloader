"""Article downloading and export, independent of the desktop UI."""
import html
import ast
import json
import os
import re
import signal
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlunparse

import browser_cookie3
import requests
from bs4 import BeautifulSoup
from wechat_page_data import assigned_string, server_page_data

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/136.0.0.0 Safari/537.36"
)


class DownloadError(Exception):
    pass


def extract_article_urls(raw_text: str) -> list:
    urls = []
    seen = set()
    for line in raw_text.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        if not candidate.startswith(("http://", "https://")):
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        urls.append(candidate)
    return urls


def sanitize_filename(name: str, fallback: str = "wechat-article") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    # macOS limits each path component by bytes; 120 Chinese characters exceed it.
    return cleaned.encode("utf-8")[:180].decode("utf-8", errors="ignore").rstrip(" .") or fallback


def ensure_suffix_from_content_type(url: str, content_type: str) -> str:
    path = urlparse(url).path
    match = re.search(r"\.([a-zA-Z0-9]+)$", path)
    if match:
        return "." + match.group(1).lower()

    mapping = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/bmp": ".bmp"
    }
    return mapping.get((content_type or "").split(";")[0].strip().lower(), ".jpg")


def upgrade_wechat_image_url(raw_url: str, article_url: str) -> str:
    if not raw_url:
        return ""

    normalized = urljoin(article_url, raw_url)
    parsed = urlparse(normalized)
    if not parsed.scheme or not parsed.netloc:
        return ""

    host = parsed.netloc.lower()
    if host.endswith("mmbiz.qpic.cn") or host.endswith("mmbiz.qlogo.cn"):
        segments = parsed.path.split("/")
        if segments and segments[-1].isdigit() and segments[-1] != "0":
            segments[-1] = "0"

        query_pairs = []
        for part in parsed.query.split("&"):
            if not part:
                continue
            if part.startswith("tp="):
                continue
            if part.startswith("wxfrom="):
                query_pairs.append("wxfrom=5")
            elif part == "wx_fmt=jpeg":
                query_pairs.append("wx_fmt=jpg")
            else:
                query_pairs.append(part)

        parsed = parsed._replace(path="/".join(segments), query="&".join(query_pairs))
        return urlunparse(parsed)

    return normalized


class WechatDownloader:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"
            }
        )

    def load_browser_cookies(self):
        loaders = [browser_cookie3.chrome, browser_cookie3.edge]
        loaded = False
        for loader in loaders:
            try:
                jar = loader(domain_name="mp.weixin.qq.com")
                self.session.cookies.update(jar)
                loaded = loaded or bool(list(jar))
            except Exception:
                continue
        return loaded

    def fetch_article(self, url: str) -> str:
        response = self.session.get(url, timeout=30)
        response.raise_for_status()
        response.encoding = "utf-8"
        text = response.text

        if "环境异常" in text and "去验证" in text:
            raise DownloadError("微信返回了验证页。请先用本机 Chrome 正常打开该文章，再重试。")

        return text

    def parse_article(self, article_url: str, html_text: str) -> dict:
        soup = BeautifulSoup(html_text, "html.parser")
        data = server_page_data(html_text)
        root = soup.select_one("#js_content") or soup.select_one(".rich_media_content")
        if root is None:
            root = soup.select_one("#js_text_content, #js_text_desc, .share_media_text")
        if root is not None:
            for tag in root.select("script, style"):
                tag.decompose()
            if not root.get_text(strip=True) and not root.select("img, video, audio, iframe, mpvoice, qqmusic"):
                root = None
        # The new type-9 text page has no #js_content. The complete text is in
        # cgiDataNew.text_page_info, unlike description/digest preview fields.
        text_info = data.get("text_page_info") or {}
        if not isinstance(text_info, dict):
            text_info = {}
        # Picture posts can put their full caption and image list in page data.
        # Parse data only; never execute scripts, and never use an og:description
        # preview as a substitute for the complete body.
        picture_data = None
        for match in re.finditer(r'(?:var\s+)?picture_page_info\s*=\s*', html_text):
            tail = html_text[match.end():]
            try:
                if tail.startswith("JSON.parse("):
                    quoted = re.match(r'''JSON\.parse\(\s*((?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'))''', tail)
                    if quoted:
                        picture_data = json.loads(ast.literal_eval(quoted.group(1)))
                else:
                    picture_data, _ = json.JSONDecoder().raw_decode(tail)
            except (ValueError, SyntaxError, TypeError):
                continue
            if isinstance(picture_data, dict):
                break
        if not picture_data and data.get("picture_page_info_list"):
            picture_data = {"list": data["picture_page_info_list"], "desc": text_info.get("content", "")}
        # Ordinary articles also carry picture_page_info_list. It is only a
        # fallback: replacing a real body here discards all article paragraphs.
        if root is None and isinstance(picture_data, dict) and picture_data.get("list"):
            caption = picture_data.get("desc", "")
            if not caption:
                desc_match = re.search(r'''(?:var\s+)?msg_desc\s*=\s*((?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'))''', html_text)
                if desc_match:
                    try:
                        caption = ast.literal_eval(desc_match.group(1))
                    except (ValueError, SyntaxError):
                        pass
            markup = '<div id="js_content">' + html.escape(str(caption)).replace("\n", "<br>")
            for picture in picture_data["list"]:
                if not isinstance(picture, dict):
                    continue
                image_url = picture.get("cdn_url") or picture.get("url") or picture.get("pic_url")
                if image_url:
                    markup += '<img data-src="' + html.escape(image_url, quote=True) + '">'
            markup += "</div>"
            root = BeautifulSoup(markup, "html.parser").div
        if root is None and text_info.get("content"):
            text = html.unescape(str(text_info["content"]))
            markup = '<div id="js_content">' + html.escape(text).replace("\n", "<br>") + '</div>'
            root = BeautifulSoup(markup, "html.parser").div
        if root is None:
            raise DownloadError("没有找到完整正文，可能为尚未支持的短内容或验证页面；未用摘要代替全文。")
        if not root.get_text(strip=True) and not root.select("img, video, audio, iframe, mpvoice, qqmusic"):
            raise DownloadError("正文区域为空，可能需要微信脚本加载；未计作保存成功。")

        title = ""
        title_node = soup.select_one("#activity-name")
        if title_node:
            title = title_node.get_text(" ", strip=True)
        if not title:
            meta_title = soup.find("meta", attrs={"property": "og:title"})
            if meta_title and meta_title.get("content"):
                title = meta_title["content"].strip()
        if not title:
            title = data.get("title") or assigned_string(html_text, "msg_title")
        if not title:
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
        if not title or title == "微信公众平台":
            title = "公众号文章"

        account_name = ""
        account_node = soup.select_one("#js_name") or soup.select_one(".profile_meta_value")
        if account_node:
            account_name = account_node.get_text(" ", strip=True)
        if not account_name:
            account_name = data.get("nick_name") or assigned_string(html_text, "nickname")

        publish_time = ""
        publish_node = soup.select_one("#publish_time") or soup.select_one(".rich_media_meta.rich_media_meta_text")
        if publish_node:
            publish_time = publish_node.get_text(" ", strip=True)
        if not publish_time:
            publish_time = data.get("create_time") or data.get("publish_time") or data.get("format_time") or ""
            publish_time = str(publish_time)

        styles = []
        for style_tag in soup.find_all("style"):
            styles.append(style_tag.string or "")

        css_links = []
        for link_tag in soup.find_all("link", rel="stylesheet"):
            href = link_tag.get("href")
            if href:
                css_links.append(urljoin(article_url, href))

        image_items = []
        seen_urls = set()

        def add_image_candidate(candidate_url: str):
            if not candidate_url:
                return
            upgraded = upgrade_wechat_image_url(candidate_url, article_url)
            if upgraded and upgraded not in seen_urls:
                seen_urls.add(upgraded)
                image_items.append(
                    {
                        "original_candidate": candidate_url,
                        "resolved_url": upgraded
                    }
                )

        # 1. 提取所有 img 标签的图片
        for img in root.select("img"):
            candidate = (
                img.get("data-src")
                or img.get("data-original")
                or img.get("data-actualsrc")
                or img.get("data-url")
                or img.get("data-backsrc")
                or img.get("src")
            )
            add_image_candidate(candidate)

        # 2. 提取非 img 标签的背景图片以及 inline style 中的背景图
        bg_pattern = re.compile(r'url\(\s*[\'"]?([^\'\"\)]+)[\'"]?\s*\)', re.IGNORECASE)
        for tag in root.find_all():
            for attr in ["data-background-image", "data-backsrc"]:
                val = tag.get(attr)
                if val:
                    add_image_candidate(val)
            if tag.name != "img" and tag.get("data-src"):
                add_image_candidate(tag.get("data-src"))

            style_val = tag.get("style")
            if style_val:
                matches = bg_pattern.findall(style_val)
                for m in matches:
                    if m.startswith(("http://", "https://")):
                        add_image_candidate(m)

        return {
            "title": title,
            "account_name": account_name,
            "publish_time": publish_time,
            "content_html": str(root),
            "article_url": article_url,
            "image_items": image_items,
            "styles": styles,
            "css_links": css_links,
            "unsupported_media": bool(root.select("video, audio, iframe, mpvoice, qqmusic, mp-common-videosnap"))
        }

    def download_binary(self, url: str, referer: str) -> tuple:
        headers = {
            "Referer": referer,
            "User-Agent": USER_AGENT
        }
        response = self.session.get(url, headers=headers, timeout=30)
        response.raise_for_status()
        return response.content, response.headers.get("Content-Type", "application/octet-stream")


class ArticleExporter:
    def __init__(self, log=None):
        self.log = log or (lambda message: None)

    def replace_html_image_sources(self, article_url: str, content_html: str, resolved_to_local: dict) -> str:
        soup = BeautifulSoup(content_html, "html.parser")
        bg_pattern = re.compile(r'url\(\s*[\'"]?([^\'\"\)]+)[\'"]?\s*\)', re.IGNORECASE)
        
        for tag in soup.find_all():
            # 1. 如果是 img 标签，替换 src 并清除多余懒加载属性
            if tag.name == "img":
                candidate = (
                    tag.get("data-src")
                    or tag.get("data-original")
                    or tag.get("data-actualsrc")
                    or tag.get("data-url")
                    or tag.get("data-backsrc")
                    or tag.get("src")
                )
                resolved_url = upgrade_wechat_image_url(candidate, article_url)
                if resolved_url in resolved_to_local:
                    tag["src"] = resolved_to_local[resolved_url]
                    for attr in ["data-src", "data-original", "data-actualsrc", "data-url", "data-backsrc", "srcset", "sizes"]:
                        tag.attrs.pop(attr, None)
            
            # 2. 如果是非 img 标签，但有 data-src、data-background-image 或 data-backsrc
            else:
                for attr in ["data-background-image", "data-backsrc", "data-src"]:
                    val = tag.get(attr)
                    if val:
                        resolved_url = upgrade_wechat_image_url(val, article_url)
                        if resolved_url in resolved_to_local:
                            local_path = resolved_to_local[resolved_url]
                            current_style = tag.get("style", "")
                            new_style = re.sub(r'background(?:-image)?\s*:\s*url\([^\)]+\)', '', current_style, flags=re.IGNORECASE)
                            tag["style"] = (new_style.strip(" ;") + f"; background-image: url('{local_path}') !important;").strip(" ;")
                            tag.attrs.pop(attr, None)
            
            # 3. 检查所有标签的 style 属性，若含有 url(...)
            style_val = tag.get("style")
            if style_val:
                def repl(match):
                    raw_url = match.group(1)
                    resolved_url = upgrade_wechat_image_url(raw_url, article_url)
                    if resolved_url in resolved_to_local:
                        return f"url('{resolved_to_local[resolved_url]}')"
                    return match.group(0)
                
                new_style = bg_pattern.sub(repl, style_val)
                tag["style"] = new_style
                
        return str(soup)

    def download_article_images(self, downloader: WechatDownloader, article_url: str, article: dict, images_dir: Path) -> dict:
        resolved_to_local = {}
        for index, image in enumerate(article["image_items"], start=1):
            image_url = image["resolved_url"]
            self.log(f"下载第 {index} 张图片: {image_url}")
            try:
                content, content_type = downloader.download_binary(image_url, article_url)
                if not content or not content_type.lower().startswith("image/"):
                    raise DownloadError("服务器没有返回有效图片")
                suffix = ensure_suffix_from_content_type(image_url, content_type)
                filename = f"{index:03d}{suffix}"
                image_path = images_dir / filename
                image_path.write_bytes(content)
                resolved_to_local[image_url] = f"images/{filename}"
            except Exception as e:
                self.log(f"图片 {image_url} 下载失败 (已跳过): {e}")
        return resolved_to_local

    def build_plain_text(self, article: dict, allow_image_only: bool = False) -> str:
        soup = BeautifulSoup(article["content_html"], "html.parser")
        for tag in soup.select("script, style, iframe"):
            tag.decompose()

        body_text = soup.get_text("\n", strip=True)
        body_text = re.sub(r"[ \t\r\f\v]+", " ", body_text)
        body_text = re.sub(r"\n{3,}", "\n\n", body_text).strip()
        if not body_text and allow_image_only and article.get("image_items"):
            body_text = "[正文仅含图片，请查看同目录的正文.html 和 images 文件夹。]"
        if not body_text:
            raise DownloadError("没有可导出的正文文字，内容可能仅含图片或音视频。请尝试下载图片或输出 PDF；未保存只有标题和时间的 TXT。")

        lines = [article["title"] or "公众号文章"]
        meta_parts = [part for part in [article.get("account_name"), article.get("publish_time")] if part]
        if meta_parts:
            lines.append(" | ".join(meta_parts))
        if body_text:
            lines.extend(["", body_text])
        return "\n".join(lines) + "\n"

    def make_html_image_sources_absolute(self, html_text: str, base_dir: Path) -> str:
        soup = BeautifulSoup(html_text, "html.parser")
        
        # 1. 绝对化所有 img 标签的 src
        for tag in soup.select("img"):
            src = tag.get("src")
            if not src or src.startswith(("http://", "https://", "file://", "data:")):
                continue
            image_path = (base_dir / src).resolve()
            if image_path.exists():
                tag["src"] = image_path.as_uri()
                
        # 2. 绝对化所有标签的 style 属性中的背景图相对路径
        bg_pattern = re.compile(r'url\(\s*[\'"]?([^\'\"\)]+)[\'"]?\s*\)', re.IGNORECASE)
        for tag in soup.find_all():
            style_val = tag.get("style")
            if style_val:
                def repl(match):
                    path_str = match.group(1)
                    if path_str.startswith(("http://", "https://", "file://", "data:")):
                        return match.group(0)
                    image_path = (base_dir / path_str).resolve()
                    if image_path.exists():
                        return f"url('{image_path.as_uri()}')"
                    return match.group(0)
                
                tag["style"] = bg_pattern.sub(repl, style_val)
                
        return str(soup)

    def build_pdf_html(self, article: dict, content_html: str) -> str:
        title = html.escape(article["title"] or "公众号文章")
        account_name = html.escape(article["account_name"] or "")
        publish_time = html.escape(article["publish_time"] or "")
        meta_line = " | ".join(part for part in [account_name, publish_time] if part)

        soup = BeautifulSoup(content_html, "html.parser")
        for tag in soup.select("script, iframe, style"):
            tag.decompose()
        for tag in soup.select("[contenteditable], [onclick], [onerror], [onload]"):
            for attr in ["contenteditable", "onclick", "onerror", "onload"]:
                tag.attrs.pop(attr, None)
        clean_content = str(soup)

        # 组装原生样式表
        css_tags = []
        for link in article.get("css_links", []):
            css_tags.append(f'<link rel="stylesheet" href="{html.escape(link)}">')
        
        style_tags = []
        for s in article.get("styles", []):
            if s and s.strip():
                style_tags.append(f'<style>{s}</style>')
        
        native_styles_html = "\n".join(css_tags + style_tags)

        return f"""<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{title}</title>
    {native_styles_html}
    <style>
      @page {{
        size: A4;
        margin: 14mm 13mm;
      }}
      * {{
        box-sizing: border-box;
      }}
      body {{
        margin: 0;
        background: #ffffff !important;
        color: #111111;
        font: 16px/1.75 -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei UI", "PingFang SC", Arial, sans-serif;
      }}
      main {{
        max-width: 700px !important;
        width: 100% !important;
        margin: 0 auto !important;
        padding: 0 !important;
      }}
      h1 {{
        margin: 0 0 12px;
        color: #111111;
        font-size: 24px;
        line-height: 1.35;
        font-weight: 700;
      }}
      .meta {{
        margin: 0 0 22px;
        color: #576b95;
        font-size: 14px;
        line-height: 1.6;
      }}
      p {{
        margin: 0 0 1em;
      }}
      table {{
        max-width: 100%;
        border-collapse: collapse;
      }}
      video, audio, iframe, script {{
        display: none !important;
      }}
      
      /* --- 强制覆盖微信默认隐藏与懒加载样式，确保内容完整显示 --- */
      #js_content, 
      .rich_media_content, 
      .rich_media_content *, 
      #js_content *,
      img, 
      section, 
      div, 
      p, 
      span,
      svg {{
        visibility: visible !important;
        opacity: 1 !important;
      }}
      
      /* 隐藏无效的占位元素 */
      .js_img_placeholder, 
      .img_loading, 
      .js_loading,
      .qr_code_pc,
      #js_pc_qr_code,
      #js_to_share_div {{
        display: none !important;
      }}
      
      /* 自适应与防截断排版优化 */
      .rich_media_content {{
        width: 100% !important;
        max-width: 100% !important;
      }}
      img {{
        max-width: 100% !important;
        height: auto !important;
        display: block !important;
        margin: 10px auto !important;
        page-break-inside: avoid;
        break-inside: avoid;
      }}
      svg {{
        max-width: 100% !important;
        height: auto !important;
      }}
      p, blockquote, pre, section, tr, li {{
        page-break-inside: avoid;
        break-inside: avoid;
      }}
    </style>
  </head>
  <body>
    <main>
      <h1>{title}</h1>
      <p class="meta">{meta_line}</p>
      {clean_content}
    </main>
  </body>
</html>"""

    def find_pdf_browser(self) -> str:
        # Finder launches apps with a short PATH, so probe .app bundles directly.
        override = os.environ.get("WECHAT_PDF_BROWSER")
        if override:
            candidate = Path(override).expanduser()
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
            raise DownloadError("WECHAT_PDF_BROWSER 必须指向可执行的浏览器文件。")
        bundles = [
            ("Google Chrome.app", "Google Chrome"),
            ("Microsoft Edge.app", "Microsoft Edge"),
            ("Chromium.app", "Chromium"),
            ("Brave Browser.app", "Brave Browser"),
        ]
        for directory in (Path("/Applications"), Path.home() / "Applications"):
            for bundle, executable in bundles:
                candidate = directory / bundle / "Contents" / "MacOS" / executable
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return str(candidate)
        for name in ("google-chrome", "chromium", "chromium-browser", "msedge"):
            candidate = shutil.which(name)
            if candidate:
                return candidate
        return ""

    def export_pdf_from_html(self, html_text: str, pdf_path: Path):
        browser_path = self.find_pdf_browser()
        if not browser_path:
            raise DownloadError("未找到 Chrome 或 Edge。请安装其中一个浏览器后再输出 PDF。")
        pdf_path = pdf_path.expanduser().resolve()
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        # Print to a fresh file first: an older PDF must never count as success.
        with tempfile.TemporaryDirectory(prefix="wechat_pdf_") as work_dir:
            work = Path(work_dir)
            html_path = work / "print.html"
            html_path.write_text(html_text, encoding="utf-8")
            result_path = work / "result.pdf"
            command = [
                browser_path,
                "--headless",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--use-mock-keychain",
                "--allow-file-access-from-files",
                f"--user-data-dir={work / 'profile'}",
                "--virtual-time-budget=5000",
                "--timeout=60000",
                "--no-pdf-header-footer",
                f"--print-to-pdf={result_path}",
                html_path.as_uri(),
            ]
            self._run_pdf_browser(command, result_path, work / "browser.log")
            # Atomic replace on the destination filesystem, preserving old files on failure.
            with tempfile.NamedTemporaryFile(dir=pdf_path.parent, suffix=".pdf", delete=False) as staged:
                staged_path = Path(staged.name)
                staged.write(result_path.read_bytes())
            try:
                staged_path.replace(pdf_path)
            finally:
                staged_path.unlink(missing_ok=True)

    @staticmethod
    def _pdf_complete(path: Path) -> bool:
        try:
            with path.open("rb") as file:
                if file.read(5) != b"%PDF-":
                    return False
                file.seek(max(0, path.stat().st_size - 1024))
                return file.read().rstrip().endswith(b"%%EOF")
        except OSError:
            return False

    @staticmethod
    def _stop_browser(process):
        # This is a dedicated process group with a temporary profile.
        # Also stop children if Chrome's main process exited before they did.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            # macOS can reject a group signal after protected Chrome helpers
            # join it. Fall back only to the process this export created.
            try:
                process.terminate()
            except (ProcessLookupError, PermissionError):
                pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                try:
                    process.kill()
                except (ProcessLookupError, PermissionError):
                    pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                # Chrome also has its own bounded --timeout. A cleanup failure
                # must not overwrite the result of validating the PDF itself.
                return False
        return True

    def _run_pdf_browser(self, command: list, result_path: Path, log_path: Path):
        # Some macOS Chrome builds print successfully, then stall at shutdown.
        # Wait for a complete, stable PDF instead of requiring process exit.
        with log_path.open("wb") as log:
            process = subprocess.Popen(command, stdout=log, stderr=log, start_new_session=True)
            deadline = time.monotonic() + 90
            last_size = -1
            try:
                while True:
                    if self._pdf_complete(result_path):
                        size = result_path.stat().st_size
                        if size == last_size:
                            return
                        last_size = size
                    if process.poll() is not None:
                        if self._pdf_complete(result_path):
                            return
                        detail = log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
                        raise DownloadError(f"PDF 输出失败。{detail or '浏览器没有生成完整 PDF'}")
                    if time.monotonic() >= deadline:
                        raise DownloadError("PDF 输出超时，请检查浏览器是否可正常启动。")
                    time.sleep(0.2)
            finally:
                self._stop_browser(process)
