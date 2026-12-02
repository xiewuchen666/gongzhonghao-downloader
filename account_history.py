"""Account discovery, paginated history and resumable local archives.

The history provider is deliberately separate from public article downloading.
Session URLs/cookies stay in memory; manifests contain public identifiers only.
"""
import base64
import hashlib
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:
    SHANGHAI_TZ = timezone(timedelta(hours=8))

import requests
from bs4 import BeautifulSoup

from downloader import ArticleExporter, DownloadError, sanitize_filename
from wechat_page_data import assigned_string, server_page_data

HOST = "mp.weixin.qq.com"
SECRET_KEYS = {"key", "uin", "pass_ticket", "appmsg_token", "poc_token", "poc_sid",
               "wxtoken", "token", "cookie", "authorization", "wap_sid2"}
PUBLIC_QUERY = {"__biz", "mid", "idx", "sn", "chksm"}


def capture_cached_session(biz, roots=None, max_bytes=32 * 1024 * 1024, max_files=800):
    """Best-effort, bounded read of recent web caches, never chat databases.

    This is optional: current Mac versions can deny cache access or store no
    usable URL. A discovered candidate still needs server-side verification.
    """
    if roots is None:
        home = Path.home()
        if os.name == "nt":
            appdata = Path(os.environ.get("APPDATA", home / "AppData/Roaming"))
            local_appdata = Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local"))
            roots = [
                appdata / "Tencent/WeChat/xweb",
                appdata / "Tencent/WeChat/radium",
                local_appdata / "Tencent/WeChat",
            ]
        else:
            roots = [home / "Library/Containers/com.tencent.xinWeChat/Data/Library/Caches",
                     home / "Library/Containers/com.tencent.xinWeChat/Data/Library/WebKit",
                     home / "Library/Caches/com.tencent.xinWeChat",
                     home / "Library/Caches/com.tencent.flue.WeChatAppEx"]
    deadline = time.monotonic() + 8
    candidates, visited = [], 0
    cutoff = time.time() - 3600
    forbidden = {"message", "messages", "msg", "db", "database", "databases", "avatar", "image", "video", "filestorage"}
    for root in roots:
        for directory, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [name for name in dirs if name.lower() not in forbidden and not (Path(directory) / name).is_symlink()]
            if time.monotonic() >= deadline:
                break
            for name in files:
                visited += 1
                if visited > max_files or time.monotonic() >= deadline:
                    break
                path = Path(directory) / name
                if path.is_symlink() or path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".key"}:
                    continue
                try:
                    stat = path.stat()
                    if stat.st_mtime >= cutoff and stat.st_size <= 2 * 1024 * 1024:
                        candidates.append((stat.st_mtime, path))
                except OSError:
                    continue
            if visited > max_files:
                break
        if visited > max_files or time.monotonic() >= deadline:
            break
    used = 0
    for _, path in sorted(candidates, reverse=True):
        if used >= max_bytes or time.monotonic() >= deadline:
            break
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        used += len(raw)
        for encoding in ("utf-8", "utf-16-le"):
            text = raw.decode(encoding, errors="ignore").replace("\\/", "/")
            for match in re.finditer(r'https://mp\.weixin\.qq\.com/[^\s<>"\'\x00]+', text):
                try:
                    parsed = wechat_url(html.unescape(match.group()))
                    params = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
                    if params.get("__biz") != biz:
                        continue
                    if not (params.get("appmsg_token") or (params.get("uin") and params.get("key"))):
                        continue
                    fields = {k: v for k, v in params.items() if k in SECRET_KEYS or k == "__biz"}
                    return "https://" + HOST + "/mp/profile_ext?" + urlencode(dict(fields, action="home"))
                except (DownloadError, ValueError):
                    continue
    raise DownloadError("最近的微信网页缓存中未找到该号的可用会话。可能未写入缓存或 macOS 禁止读取。请导入历史响应文件，或使用高级会话输入。")


def wechat_url(value):
    value = html.unescape(str(value or "")).replace("\\/", "/").strip()
    if value.startswith("/"):
        value = "https://" + HOST + value
    parsed = urlparse(value)
    if parsed.scheme != "https" or parsed.hostname != HOST or parsed.username or parsed.port:
        raise DownloadError("请使用 https://mp.weixin.qq.com 的公众号链接。")
    return parsed


_PUBLIC_QUERY_ORDER = ("__biz", "mid", "idx", "sn", "chksm")


def public_url(value):
    parsed = wechat_url(value)
    query = parse_qs(parsed.query)
    safe = [(k, query[k][-1]) for k in _PUBLIC_QUERY_ORDER if k in query]
    return urlunparse(("https", HOST, parsed.path, "", urlencode(safe), ""))


def redact(value):
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items() if k.lower() not in SECRET_KEYS}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        def clean(match):
            parsed = urlparse(html.unescape(match.group()))
            query = parse_qs(parsed.query)
            safe = {k: v[-1] for k, v in query.items() if k.lower() not in SECRET_KEYS}
            return urlunparse(parsed._replace(query=urlencode(safe)))
        return re.sub(r'https?://[^\s<>"\']+', clean, value)
    return value


def identify_account(url, html_text=""):
    parsed = wechat_url(url)
    biz = parse_qs(parsed.query).get("__biz", [""])[0]
    soup = BeautifulSoup(html_text, "html.parser")
    if not biz:
        biz = assigned_string(html_text, "biz") or assigned_string(html_text, "__biz")
    if not biz:
        match = re.search(r'''(?<![\w$])["']?(?:__biz|biz)["']?\s*:\s*["']([A-Za-z0-9+/=]+)["']''', html_text)
        if match:
            biz = match.group(1)
    data = server_page_data(html_text) if html_text else {}
    if not biz:
        biz = data.get("biz") or data.get("__biz") or ""
    if not biz:
        for node in soup.select('a[href*="__biz="]'):
            biz = parse_qs(urlparse(html.unescape(node["href"])).query).get("__biz", [""])[0]
            if biz:
                break
    if not re.fullmatch(r"[A-Za-z0-9+/=]{4,256}", biz):
        if html_text:
            raise DownloadError("已打开链接，但未从返回页面识别出公众号标识。可能是登录/验证页面或尚未适配的页面格式；这不代表复制的链接有误。")
        raise DownloadError("该链接未直接包含公众号标识，需要读取页面后识别。")
    name_node = soup.select_one("#js_name, .profile_nickname, .profile_meta_value")
    name = name_node.get_text(" ", strip=True) if name_node else data.get("nick_name") or assigned_string(html_text, "nickname")
    return {"biz": biz, "name": name,
            "home_url": "https://" + HOST + "/mp/profile_ext?" + urlencode({"action": "home", "__biz": biz, "scene": 124})}


def timestamp_text(value):
    try:
        return datetime.fromtimestamp(int(value), SHANGHAI_TZ).isoformat()
    except (TypeError, ValueError, OSError):
        return ""


def _json(value):
    if isinstance(value, str):
        return json.loads(value)
    return value


def parse_history_page(payload, biz):
    """Keep non-article messages too; unsupported media are explicit records."""
    try:
        payload = _json(payload)
        if not isinstance(payload, dict):
            raise ValueError()
        ret = payload.get("ret", payload.get("base_resp", {}).get("ret", 0))
        if int(ret or 0) != 0:
            raise DownloadError(f"微信历史接口拒绝请求（错误码 {int(ret)}）。请恢复正常访问并更新会话；任务已停止。")
        data = _json(payload.get("general_msg_list", payload if "list" in payload else None))
        if not isinstance(data, dict) or not isinstance(data.get("list"), list):
            raise ValueError()
        records = []
        for message in data["list"]:
            common = message.get("comm_msg_info", {})
            stamp = common.get("datetime", 0)
            message_id = str(common.get("id", ""))
            ext = message.get("app_msg_ext_info")
            items = [ext] + ext.get("multi_app_msg_item_list", []) if ext else [None]
            for index, item in enumerate(items):
                item = item or {}
                url = item.get("content_url") or item.get("url") or ""
                try:
                    url = public_url(url) if url else ""
                except DownloadError:
                    url = ""
                text = common.get("content", "") if not ext else ""
                # Only type 1 is a complete standalone text message. An article
                # digest is a preview and must never masquerade as its body.
                kind = "article" if url else "text" if str(common.get("type")) == "1" else "unsupported"
                if kind == "text":
                    text = BeautifulSoup(html.unescape(text), "html.parser").get_text("\n", strip=True)
                title = html.unescape(item.get("title", "")) or (text[:50] if text else f"消息-{message_id or stamp}")
                query = parse_qs(urlparse(url).query) if url else {}
                identity = (f"{biz}:{query['mid'][0]}:{query.get('idx', ['1'])[0]}"
                            if query.get("mid") else url or f"{biz}:{message_id}:{stamp}:{index}")
                records.append({"id": hashlib.sha256(identity.encode()).hexdigest()[:24],
                                "biz": biz, "title": title, "url": url, "kind": kind,
                                "publish_time": timestamp_text(stamp), "text": text,
                                "raw_message": redact(message) if kind == "unsupported" else None})
        return records
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise DownloadError("历史响应格式不受支持，未将它视为完整列表。") from exc


class HistoryClient:
    def __init__(self, session, account, session_url, cookie="", interval=3):
        parsed = wechat_url(session_url)
        if parsed.path != "/mp/profile_ext":
            raise DownloadError("会话地址须为微信历史页 /mp/profile_ext 的地址。")
        self.params = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        if self.params.get("__biz") != account["biz"]:
            raise DownloadError("会话地址与当前公众号不一致，请重新打开该公众号历史页。")
        if not (self.params.get("appmsg_token") or (self.params.get("uin") and self.params.get("key"))):
            raise DownloadError("当前只是公开主页地址，缺少临时会话。请导入历史文件，或提供带会话的历史页地址。")
        self.session = session
        self.account = account
        self.cookie = cookie.strip()
        self.interval = max(2, interval)

    def collect(self, archive, cancelled=lambda: False, max_pages=1000):
        offset = 0
        seen_offsets = set()
        archive.set_coverage(False, "正在读取历史列表")
        for page_index in range(max_pages):
            if cancelled():
                archive.set_coverage(False, "用户停止，列表尚未取完")
                return
            if offset in seen_offsets:
                raise DownloadError("历史接口重复返回相同分页位置，已停止，列表尚未取完。")
            seen_offsets.add(offset)
            params = dict(self.params, action="getmsg", f="json", offset=offset, count=10, scene=124)
            try:
                headers = {"Referer": self.account["home_url"]}
                if self.cookie:
                    headers["Cookie"] = self.cookie
                response = self.session.get("https://" + HOST + "/mp/profile_ext", params=params,
                                            headers=headers, timeout=30, allow_redirects=False)
                if response.status_code != 200:
                    raise DownloadError(f"微信历史请求返回 HTTP {response.status_code}；列表未取完。")
                payload = response.json()
            except (requests.RequestException, ValueError) as exc:
                # Never stringify a requests exception: it can contain auth URLs.
                raise DownloadError("无法读取微信历史列表，可能会话失效或需要验证。已停止，请更新会话后重试。") from None
            records = parse_history_page(payload, self.account["biz"])
            archive.merge(records)
            archive.log(f"历史第 {page_index + 1} 页：本页 {len(records)} 条，累计 {len(archive.data['items'])} 条")
            continuation = payload.get("can_msg_continue")
            if continuation is None:
                raise DownloadError("历史响应未提供分页终止标记，无法确认完整性。")
            if str(continuation) not in {"0", "1"}:
                raise DownloadError("历史响应的分页标记无法识别，列表未取完。")
            if str(continuation) == "0":
                archive.set_coverage(True, "本次会话从首页连续读取至微信返回的末页；不包含已删除或不可见内容")
                return
            try:
                next_offset = int(payload["next_offset"])
            except (KeyError, TypeError, ValueError):
                raise DownloadError("历史响应缺少下一页位置，列表未取完。") from None
            if next_offset <= offset or not records:
                raise DownloadError("历史分页没有继续推进，列表未取完。")
            offset = next_offset
            # Event-compatible cancellation, without blocking the desktop UI.
            deadline = time.monotonic() + self.interval
            while time.monotonic() < deadline:
                if cancelled():
                    archive.set_coverage(False, "用户停止，列表尚未取完")
                    return
                time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        archive.set_coverage(False, "已达到分页上限，可更新会话后重新获取并合并")


def load_history_file(path, biz):
    """Import a JSON response, JSON page array or HAR; never retain auth."""
    path = Path(path)
    try:
        if path.stat().st_size > 100 * 1024 * 1024:
            raise DownloadError("历史文件超过100MB，请分批导入。")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        pages = []
        if isinstance(data, dict) and "log" in data:
            for entry in data["log"].get("entries", []):
                request_url = entry.get("request", {}).get("url", "")
                parsed = urlparse(request_url)
                query = parse_qs(parsed.query)
                if parsed.hostname != HOST or parsed.path != "/mp/profile_ext" or query.get("action") != ["getmsg"]:
                    continue
                if query.get("__biz") != [biz]:
                    continue
                content = entry.get("response", {}).get("content", {})
                body = content.get("text", "")
                if content.get("encoding") == "base64":
                    body = base64.b64decode(body).decode("utf-8")
                pages.append(json.loads(body))
        else:
            pages = data if isinstance(data, list) else [data]
        records = []
        for page in pages:
            records.extend(parse_history_page(page, biz))
        if not pages:
            raise DownloadError("没有找到该公众号的历史响应。HAR需要包含响应正文。")
        # File exports can have gaps; even a captured last page doesn't prove
        # that earlier pages are present. Only live sequential reads mark complete.
        return records
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise DownloadError("无法导入历史文件。请使用历史响应 JSON、JSON分页数组或带正文的 HAR。") from exc


class AccountArchive:
    def __init__(self, output, account, log=None):
        self.log = log or (lambda message: None)
        self.account = account
        self.root = Path(output) / ("公众号-" + hashlib.sha256(account["biz"].encode()).hexdigest()[:12])
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "历史清单.json"
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            if self.data["account"]["biz"] != account["biz"]:
                raise DownloadError("保存目录的公众号标识不匹配。")
        else:
            self.data = {"version": 1, "account": account, "history_complete": False,
                         "coverage_note": "尚未获取完整列表", "items": []}
        if account.get("name"):
            self.data["account"]["name"] = account["name"]

    def save(self):
        staged = self.path.with_suffix(".tmp")
        staged.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        staged.replace(self.path)

    def set_coverage(self, complete, note):
        self.data.update(history_complete=complete, coverage_note=note)
        self.save()

    def merge(self, records):
        current = {item["id"]: item for item in self.data["items"]}
        for record in records:
            previous = current.get(record["id"], {})
            current[record["id"]] = dict(record, status=previous.get("status", "pending"),
                                               files=previous.get("files", []), error=previous.get("error", ""))
        self.data["items"] = sorted(current.values(), key=lambda item: item["publish_time"], reverse=True)
        self.save()

    def download(self, downloader, cancelled=lambda: False):
        exporter = ArticleExporter(log=self.log)
        counts = {"saved": 0, "skipped": 0, "failed": 0, "unsupported": 0}
        for index, item in enumerate(self.data["items"], 1):
            if cancelled():
                break
            if item["status"] == "saved" and item["files"] and all((self.root / f).is_file() for f in item["files"]):
                counts["skipped"] += 1
                continue
            self.log(f"[{index}/{len(self.data['items'])}] {item['title']}")
            date = item["publish_time"][:10] or "日期未知"
            target = self.root / "内容" / f"{date}-{sanitize_filename(item['title'])}-{item['id'][:8]}"
            target.mkdir(parents=True, exist_ok=True)
            try:
                if item["kind"] == "unsupported":
                    (target / "未支持消息.json").write_text(json.dumps(item.get("raw_message"), ensure_ascii=False, indent=2), encoding="utf-8")
                    item.update(status="unsupported", error="消息类型暂未支持，已保存脱敏原始数据，未计为成功", files=[])
                    counts["unsupported"] += 1
                    continue
                if item["kind"] == "text":
                    article = dict(title=item["title"], account_name=self.data["account"].get("name", ""),
                                   publish_time=item["publish_time"], article_url="",
                                   content_html="<div>" + html.escape(item["text"]).replace("\n", "<br>") + "</div>",
                                   image_items=[], styles=[], css_links=[])
                else:
                    source = downloader.fetch_article(item["url"])
                    article = downloader.parse_article(item["url"], source)
                    if not article.get("publish_time"):
                        article["publish_time"] = item["publish_time"]
                images = target / "images"
                images.mkdir(exist_ok=True)
                localized = exporter.download_article_images(downloader, item["url"], article, images)
                content = exporter.replace_html_image_sources(item["url"], article["content_html"], localized)
                (target / "正文.txt").write_text(exporter.build_plain_text(article, allow_image_only=True), encoding="utf-8")
                # Archive HTML only needs the content, not remote styles or scripts.
                offline_article = dict(article, styles=[], css_links=[])
                offline = exporter.build_pdf_html(offline_article, content)
                offline = offline.replace('<meta charset="utf-8">', '<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\' data:; style-src \'unsafe-inline\';">')
                (target / "正文.html").write_text(offline, encoding="utf-8")
                (target / "来源.json").write_text(json.dumps({"url": item["url"], "title": article["title"],
                    "publish_time": article["publish_time"], "account": self.data["account"],
                    "images_expected": len(article["image_items"]), "images_saved": len(localized)}, ensure_ascii=False, indent=2), encoding="utf-8")
                if article.get("unsupported_media"):
                    item.update(status="unsupported", error="已保存正文和图片，内嵌音视频暂未归档，未计为完整成功", files=[])
                    counts["unsupported"] += 1
                    continue
                if len(localized) != len(article["image_items"]):
                    raise DownloadError("图片未全部保存，已保留正文，重试会补下。")
                item.update(status="saved", error="", files=[str(p.relative_to(self.root)) for p in target.rglob("*") if p.is_file()])
                counts["saved"] += 1
            except Exception as exc:
                # Exception strings from requests may expose a session URL.
                item.update(status="failed", error="正文或媒体下载失败，请检查微信访问及该内容是否仍可见。", files=[])
                if isinstance(exc, DownloadError):
                    item["error"] = str(exc)
                self.log(item["error"])
                counts["failed"] += 1
                if isinstance(exc, DownloadError) and ("验证页" in str(exc) or "会话" in str(exc)):
                    self.log("遇到验证要求，已停止后续下载。")
                    break
            finally:
                self.save()
            if cancelled():
                break
            # Public content is also downloaded sequentially, with a pause.
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and not cancelled():
                time.sleep(0.1)
        self.save()
        self.log("本次处理：" + "，".join(f"{key}={value}" for key, value in counts.items()))
        return counts
