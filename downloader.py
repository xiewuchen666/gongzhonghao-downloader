"""Article downloading and export, independent of the desktop UI."""
import html
import ast
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse, urlunparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    _SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:
    _SHANGHAI_TZ = timezone(timedelta(hours=8))

import browser_cookie3
import requests
from bs4 import BeautifulSoup
from wechat_page_data import assigned_string, server_page_data

if sys.platform == "win32":
    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/136.0.0.0 Safari/537.36"
    )
else:
    USER_AGENT = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/136.0.0.0 Safari/537.36"
    )

_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _clean_picture_caption(raw_caption: str, unescape_first: bool = False) -> str:
    """清理贴图消息文案：保留正文与话题文本，去掉微信话题 <a> 标签包装。"""
    text = str(raw_caption or "")
    if unescape_first:
        text = html.unescape(text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<a\b[^>]*>(.*?)</a>", r"\1", text, flags=re.IGNORECASE | re.DOTALL)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def _render_caption_html(caption: str) -> str:
    """将纯文本贴图文案转为分段 HTML，确保 TXT/Markdown/HTML/PDF 均正常排版。"""
    cleaned = str(caption or "").strip()
    if not cleaned:
        return ""
    blocks = [part.strip() for part in re.split(r"\n{2,}", cleaned) if part.strip()]
    return "".join(
        "<p>" + html.escape(block).replace("\n", "<br>") + "</p>"
        for block in blocks
    )


class DownloadError(Exception):
    pass


def content_kind_from_show_type(value):
    show_type = str(value).strip()
    if show_type == '8':
        return 'picture'
    if re.fullmatch(r'[0-9]+', show_type):
        return 'article'
    return None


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
    cleaned = cleaned.encode("utf-8")[:180].decode("utf-8", errors="ignore").rstrip(" .")
    if not cleaned or cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        return fallback
    return cleaned


def format_article_stats(stats: dict | None) -> str:
    """将文章阅读/点赞/在看/留言等统计数据格式化为单行摘要。"""
    if not isinstance(stats, dict):
        return ""
    parts = []
    read_num = stats.get("read_num")
    if isinstance(read_num, int) and read_num >= 0:
        parts.append(f"阅读 {'10万+' if read_num >= 100001 else read_num}")
    old_like = stats.get("old_like_num")
    if isinstance(old_like, int) and old_like >= 0:
        parts.append(f"点赞 {old_like}")
    like_num = stats.get("like_num")
    if isinstance(like_num, int) and like_num >= 0:
        parts.append(f"在看 {like_num}")
    share_num = stats.get("share_num")
    if isinstance(share_num, int) and share_num > 0:
        parts.append(f"转发 {share_num}")
    collect_num = stats.get("collect_num")
    if isinstance(collect_num, int) and collect_num > 0:
        parts.append(f"收藏 {collect_num}")
    comment_count = stats.get("comment_count")
    if isinstance(comment_count, int) and comment_count >= 0:
        parts.append(f"留言 {comment_count}")
    return " · ".join(parts)


def _parse_publish_time(raw) -> date | datetime | None:
    text = " ".join(str(raw or "").split())
    if not text:
        return None
    if text.isdigit():
        try:
            ts = int(text)
            if ts > 10_000_000_000:
                ts //= 1000
            return datetime.fromtimestamp(ts, _SHANGHAI_TZ) if ts > 0 else None
        except (ValueError, OverflowError, OSError):
            return None
    text = text.replace("年", "-").replace("月", "-").replace("日", "")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def format_publish_time(raw) -> str:
    """将时间戳或日期字符串统一格式化为中文样式（如 2025年11月21日 07:20）。"""
    text = str(raw or "").strip()
    if "年" in text:
        return text
    published = _parse_publish_time(text)
    if isinstance(published, datetime):
        return published.strftime("%Y年%m月%d日 %H:%M")
    return published.strftime("%Y年%m月%d日") if published else text


def article_directory_name(title: str, publish_time, history_time=None) -> str:
    """按北京时间命名，日期信息保留到可确认的精度。"""
    published = _parse_publish_time(publish_time)
    if not isinstance(published, datetime):
        from_history = _parse_publish_time(history_time)
        if published is None or (isinstance(from_history, datetime) and from_history.date() == published):
            published = from_history
    if published is None:
        return sanitize_filename(title)
    fmt = "%Y-%m-%d %H%M" if isinstance(published, datetime) else "%Y-%m-%d"
    return sanitize_filename(f"{published.strftime(fmt)} {title}")


def _publish_time_candidates(visible_time, data, html_text):
    yield visible_time
    for key in ("create_time", "publish_time", "format_time", "create_timestamp"):
        yield data.get(key)
    for pattern in (
        r"""\bcreate_time\s*:\s*['"](\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)['"]""",
        r"""\bct\s*=\s*['"]?(\d{9,13})\b""",
        r"""\bcreate_timestamp\s*:\s*['"]?(\d{9,13})\b""",
        r"""\bcreate_time\s*:\s*['"]?(\d{9,13})\b""",
    ):
        match = re.search(pattern, html_text)
        if match:
            yield match.group(1)


_KNOWN_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".svg", ".ico", ".avif"}
_NON_IMAGE_DATA_SRC_TAGS = {
    "iframe", "video", "audio", "source", "script", "a",
    "mpvoice", "qqmusic", "mp-common-videosnap", "mp-common-mpaudio",
    "mp-common-profile", "mp-common-product", "mp-miniprogram",
}


def _looks_like_image_url(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    host = (parsed.netloc or "").lower()
    if host.endswith(("mmbiz.qpic.cn", "mmbiz.qlogo.cn", "res.wx.qq.com")):
        return True
    path = (parsed.path or "").lower()
    if any(path.endswith(ext) for ext in _KNOWN_IMAGE_SUFFIXES):
        return True
    return "wx_fmt=" in (parsed.query or "").lower()


def ensure_suffix_from_content_type(url: str, content_type: str) -> str:
    path = urlparse(url).path
    match = re.search(r"\.([a-zA-Z0-9]+)$", path)
    if match:
        ext = "." + match.group(1).lower()
        if ext in _KNOWN_IMAGE_SUFFIXES:
            return ext

    mapping = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/bmp": ".bmp",
        "image/svg+xml": ".svg",
        "image/avif": ".avif",
        "image/x-icon": ".ico",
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
        # NOTE: 禁用系统代理继承，避免连接微信时请求绕回本机自签名抓包代理（2233）触发 SSL 校验失败。
        self.session.trust_env = False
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
        show_kinds = [
            content_kind_from_show_type(data.get(key))
            for key in ('item_show_type', 'real_item_show_type')
        ]
        if 'picture' in show_kinds:
            content_kind = 'picture'
        else:
            content_kind = next((kind for kind in show_kinds if kind), None)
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
        has_legacy_picture_list = isinstance(picture_data, dict) and bool(picture_data.get("list"))
        if not picture_data and data.get("picture_page_info_list"):
            caption_text = ""
            if text_info.get("content"):
                caption_text = _clean_picture_caption(text_info["content"], unescape_first=True)
            elif data.get("content_noencode"):
                caption_text = _clean_picture_caption(data["content_noencode"], unescape_first=False)
            elif content_kind == 'picture' and not data.get("desc_empty") and data.get("desc"):
                caption_text = _clean_picture_caption(data["desc"], unescape_first=True)
            picture_data = {"list": data["picture_page_info_list"], "desc": caption_text}
        # Ordinary articles also carry picture_page_info_list. It is only a
        # fallback: replacing a real body here discards all article paragraphs.
        if root is not None:
            content_kind = content_kind or 'article'
        if root is None and isinstance(picture_data, dict) and picture_data.get("list"):
            caption = _clean_picture_caption(picture_data.get("desc", ""), unescape_first=False)
            if not caption:
                desc_match = re.search(r'''(?:var\s+)?msg_desc\s*=\s*((?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'))''', html_text)
                if desc_match:
                    try:
                        caption = _clean_picture_caption(ast.literal_eval(desc_match.group(1)), unescape_first=True)
                    except (ValueError, SyntaxError):
                        pass
            if has_legacy_picture_list or caption:
                content_kind = content_kind or 'picture'
            markup = '<div id="js_content">' + _render_caption_html(caption)
            for picture in picture_data["list"]:
                if not isinstance(picture, dict):
                    continue
                image_url = picture.get("cdn_url") or picture.get("url") or picture.get("pic_url")
                if image_url:
                    markup += '<img data-src="' + html.escape(image_url, quote=True) + '">'
            markup += "</div>"
            root = BeautifulSoup(markup, "html.parser").div
        if root is None and text_info.get("content"):
            content_kind = content_kind or 'article'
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
        visible_time = publish_node.get_text(" ", strip=True) if publish_node else ""
        for candidate in _publish_time_candidates(visible_time, data, html_text):
            parsed = _parse_publish_time(candidate)
            if isinstance(parsed, datetime):
                publish_time = str(candidate)
                break
            if parsed and not publish_time:
                publish_time = str(candidate)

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
            if tag.name != "img" and tag.name not in _NON_IMAGE_DATA_SRC_TAGS and tag.get("data-src"):
                candidate_ds = tag.get("data-src")
                if _looks_like_image_url(candidate_ds):
                    add_image_candidate(candidate_ds)

            style_val = tag.get("style")
            if style_val:
                matches = bg_pattern.findall(style_val)
                for m in matches:
                    if m.startswith(("http://", "https://")):
                        add_image_candidate(m)

        parsed_query = parse_qs(urlparse(article_url).query)
        biz = (
            (parsed_query.get("__biz") or [""])[0]
            or str(data.get("biz") or data.get("__biz") or "")
            or assigned_string(html_text, "biz")
            or assigned_string(html_text, "__biz")
        )
        mid = (
            (parsed_query.get("mid") or [""])[0]
            or str(data.get("mid") or data.get("appmsgid") or "")
            or assigned_string(html_text, "mid")
            or assigned_string(html_text, "appmsgid")
        )
        idx = (
            (parsed_query.get("idx") or [""])[0]
            or str(data.get("idx") or "")
            or assigned_string(html_text, "idx")
            or "1"
        )
        sn = (
            (parsed_query.get("sn") or [""])[0]
            or str(data.get("sn") or "")
            or assigned_string(html_text, "sn")
        )
        comment_id = str(
            data.get("comment_id")
            or assigned_string(html_text, "comment_id")
            or ""
        ).strip()
        if comment_id == "0":
            comment_id = ""

        cover_candidate = ""
        og_image = soup.find("meta", attrs={"property": "og:image"})
        if og_image and og_image.get("content"):
            cover_candidate = og_image["content"].strip()
        if not cover_candidate:
            for key in ("msg_cdn_url", "cdn_url_235_1", "cdn_url_1_1", "cdn_url"):
                val = data.get(key) or assigned_string(html_text, key)
                if val:
                    cover_candidate = str(val).strip()
                    break
        if not cover_candidate:
            for key in ("msg_cdn_url", "cdn_url_235_1", "cdn_url_1_1"):
                m = re.search(rf"""{key}\s*[:=]\s*['"](https?://[^'"]+)['"]""", html_text)
                if m:
                    cover_candidate = m.group(1).strip()
                    break
        cover_url = upgrade_wechat_image_url(cover_candidate, article_url) if cover_candidate else ""

        return {
            "title": title,
            "content_kind": content_kind,
            "account_name": account_name,
            "publish_time": publish_time,
            "content_html": str(root),
            "article_url": article_url,
            "cover_url": cover_url,
            "biz": biz,
            "mid": mid,
            "idx": idx,
            "sn": sn,
            "comment_id": comment_id,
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

    def download_article_images(self, downloader: WechatDownloader, article_url: str, article: dict, images_dir: Path, subdir_name: str = "images") -> dict:
        resolved_to_local = {}
        for index, image in enumerate(article["image_items"], start=1):
            image_url = image["resolved_url"]
            original_url = urljoin(article_url, image.get("original_candidate") or "")
            self.log(f"下载第 {index} 张图片: {image_url}")
            candidates = [image_url]
            if original_url and original_url != image_url and original_url.startswith(("http://", "https://")):
                candidates.append(original_url)
            last_error = None
            for attempt_url in candidates:
                try:
                    content, content_type = downloader.download_binary(attempt_url, article_url)
                    if not content or not content_type.lower().startswith("image/"):
                        raise DownloadError("服务器没有返回有效图片")
                    suffix = ensure_suffix_from_content_type(attempt_url, content_type)
                    filename = f"{index:03d}{suffix}"
                    image_path = images_dir / filename
                    image_path.write_bytes(content)
                    resolved_to_local[image_url] = f"{subdir_name}/{filename}"
                    last_error = None
                    break
                except Exception as e:
                    last_error = e
            if last_error is not None:
                self.log(f"图片 {image_url} 下载失败 (已跳过): {last_error}")
        return resolved_to_local

    def download_cover_image(self, downloader: WechatDownloader, article_url: str, cover_url: str, target_path: Path) -> bool:
        """下载文章封面图并保存为 JPEG（默认 封面.jpg）。"""
        if not cover_url:
            return False
        temp = target_path.with_suffix(".tmp")
        try:
            content, content_type = downloader.download_binary(cover_url, article_url)
            ctype = (content_type or "").split(";")[0].strip().lower()
            if not content or not ctype.startswith("image/"):
                return False
            target_path.parent.mkdir(parents=True, exist_ok=True)
            if ctype in ("image/jpeg", "image/jpg") or content[:2] == b"\xff\xd8":
                temp.write_bytes(content)
            else:
                # 非 JPEG 格式转为标准 JPEG，保证文件名 封面.jpg 与实际格式一致。
                try:
                    import io
                    from PIL import Image

                    with Image.open(io.BytesIO(content)) as img:
                        img.convert("RGB").save(temp, format="JPEG", quality=92)
                except Exception:
                    temp.write_bytes(content)
            temp.replace(target_path)
            return True
        except Exception as exc:
            self.log(f"封面图下载失败 (已跳过): {exc}")
            return False
        finally:
            temp.unlink(missing_ok=True)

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
        meta_parts = [part for part in [article.get("account_name"), format_publish_time(article.get("publish_time"))] if part]
        if meta_parts:
            lines.append("-".join(meta_parts))
        article_url = str(article.get("article_url") or "").strip()
        if article_url:
            lines.append(f"链接：{article_url}")
        stats_line = format_article_stats(article.get("stats"))
        if stats_line:
            lines.append(stats_line)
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
        publish_time = html.escape(format_publish_time(article.get("publish_time")))
        meta_line = "-".join(part for part in [account_name, publish_time] if part)
        article_url = str(article.get("article_url") or "").strip()
        escaped_url = html.escape(article_url, quote=True)
        link_html = f'\n      <p class="meta link">链接：<a href="{escaped_url}">{escaped_url}</a></p>' if article_url else ""
        stats_line = format_article_stats(article.get("stats"))
        stats_html = f'\n      <p class="meta stats">{html.escape(stats_line)}</p>' if stats_line else ""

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
        margin: 0 0 8px;
        color: #576b95;
        font-size: 14px;
        line-height: 1.6;
      }}
      .meta.link {{
        margin: 0 0 8px;
        color: #576b95;
        font-size: 13px;
        word-break: break-all;
      }}
      .meta.link a {{
        color: #576b95;
        text-decoration: none;
      }}
      .meta.stats {{
        margin: 0 0 22px;
        color: #666666;
        font-size: 13px;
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
      <p class="meta">{meta_line}</p>{link_html}{stats_html}
      {clean_content}
    </main>
  </body>
</html>"""

    def find_pdf_browser(self) -> str:
        # Finder launches apps with a short PATH, so probe known install locations directly.
        override = os.environ.get("WECHAT_PDF_BROWSER")
        if override:
            candidate = Path(override).expanduser()
            if candidate.is_file() and (sys.platform == "win32" or os.access(candidate, os.X_OK)):
                return str(candidate)
            raise DownloadError("WECHAT_PDF_BROWSER 必须指向可执行的浏览器文件。")
        if sys.platform == "win32":
            roots = [
                Path(p)
                for p in (
                    os.environ.get("ProgramFiles"),
                    os.environ.get("ProgramFiles(x86)"),
                    os.environ.get("LocalAppData"),
                )
                if p
            ]
            relatives = (
                Path("Google/Chrome/Application/chrome.exe"),
                Path("Microsoft/Edge/Application/msedge.exe"),
                Path("Chromium/Application/chrome.exe"),
                Path("BraveSoftware/Brave-Browser/Application/brave.exe"),
            )
            for root in roots:
                for rel in relatives:
                    candidate = root / rel
                    if candidate.is_file():
                        return str(candidate)
            for name in ("chrome", "msedge", "chromium", "brave"):
                candidate = shutil.which(name)
                if candidate:
                    return candidate
            return ""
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
        # ignore_cleanup_errors 避免 Windows 上 Chromium 残留子进程短暂锁住临时 profile 导致已完成 PDF 被误标失败。
        with tempfile.TemporaryDirectory(prefix="wechat_pdf_", ignore_cleanup_errors=True) as work_dir:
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
                "--allow-file-access-from-files",
                f"--user-data-dir={work / 'profile'}",
                "--virtual-time-budget=5000",
                "--timeout=60000",
                "--no-pdf-header-footer",
                f"--print-to-pdf={result_path}",
                html_path.as_uri(),
            ]
            if sys.platform == "darwin":
                command.insert(7, "--use-mock-keychain")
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
        if sys.platform == "win32":
            # Windows 无 os.killpg，无论主进程是否已退出都通过 taskkill /T 清理渲染与 Crashpad 子进程树。
            try:
                process.terminate()
            except OSError:
                pass
            if getattr(process, "pid", None):
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
            try:
                process.wait(timeout=3)
                return True
            except subprocess.TimeoutExpired:
                pass
            try:
                process.kill()
            except OSError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                return False
            return True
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
        # Some Chrome builds print successfully, then stall at shutdown.
        # Wait for a complete, stable PDF instead of requiring process exit.
        popen_kwargs = {"stdout": None, "stderr": None}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        else:
            popen_kwargs["start_new_session"] = True
        with log_path.open("wb") as log:
            popen_kwargs["stdout"] = log
            popen_kwargs["stderr"] = log
            process = subprocess.Popen(command, **popen_kwargs)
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
