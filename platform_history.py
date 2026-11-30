"""Public-platform login and target-validated history (independent provider).

Protocol field names are cross-checked against we-mp-rss. No third-party code
is executed. Auth stays in the isolated WebKit helper and this process memory.
"""
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from account_history import identify_account, public_url, redact, timestamp_text
from downloader import DownloadError, USER_AGENT, WechatDownloader


class PlatformDenied(DownloadError):
    pass


class WrongAccount(DownloadError):
    pass


def helper_path():
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    for root in (base / "helpers", base / "assets"):
        app = root / "WechatPlatformLogin.app/Contents/MacOS/WechatPlatformLogin"
        if app.is_file():
            return app
    raise DownloadError("此版本缺少微信官方登录窗口，请使用完整的新版应用。")


def login_platform(cancelled=lambda: False, timeout=300):
    process = subprocess.Popen([str(helper_path()), "--stdout"], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
    started = time.monotonic()
    try:
        while True:
            if cancelled():
                raise DownloadError("已取消公众号后台登录。")
            if time.monotonic() - started >= timeout:
                raise DownloadError("扫码登录等待超时，请重新点击登录按钮。")
            try:
                output, _ = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                continue
        if len(output) > 1024 * 1024:
            raise DownloadError("登录窗口返回数据异常，已停止。")
        try:
            data = json.loads(output)
        except (ValueError, TypeError):
            raise DownloadError("登录窗口未完成授权，请重新扫码登录。") from None
        if data.get("cancelled"):
            raise DownloadError("已取消公众号后台登录。")
        return PlatformHistoryClient.from_login(data)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)


def decode_object(value):
    if isinstance(value, str):
        return json.loads(value)
    return value


def parse_platform_page(payload, account):
    """Return records, raw group count, explicit total and explicit has_more.

    Digests never become text bodies. Counts refer to publication groups, not
    flattened articles; secondary articles are retained within each group.
    """
    payload = decode_object(payload)
    box = decode_object(payload.get("publish_page", payload))
    if not isinstance(box, dict):
        raise DownloadError("公众平台历史数据格式暂未支持。")
    rows = None
    for key in ("publish_list", "free_publish_list", "app_msg_list"):
        if key in box:
            rows = decode_object(box[key])
            break
    if not isinstance(rows, list):
        raise DownloadError("公众平台未返回可识别的历史列表。")
    total = None
    for key in ("total_count", "publish_count", "total"):
        value = box.get(key, payload.get(key))
        if value is not None:
            try:
                total = int(value)
            except (TypeError, ValueError):
                pass
            break
    has_more = box.get("has_more", payload.get("has_more"))
    records = []
    for group_index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise DownloadError("历史列表含未知发布项，未跳过或标记完整。")
        info = decode_object(row.get("publish_info", row))
        if not isinstance(info, dict):
            raise DownloadError("历史发布项格式暂未支持。")
        articles = info.get("appmsgex") or info.get("appmsg_info") or [info]
        if not isinstance(articles, list):
            raise DownloadError("历史次条格式暂未支持。")
        for index, item in enumerate(articles):
            if not isinstance(item, dict):
                raise DownloadError("历史内容格式暂未支持。")
            raw_url = item.get("link") or item.get("content_url") or item.get("url") or ""
            url = public_url(raw_url) if raw_url else ""
            query = parse_qs(urlparse(url).query)
            if query.get("__biz") and query["__biz"][0] != account["biz"]:
                raise WrongAccount("接口返回了其他公众号的内容，已拒绝保存；该接口可能忽略目标账号。")
            stamp = item.get("create_time") or item.get("update_time") or row.get("publish_time") or 0
            title = str(item.get("title") or "未命名内容")
            identity = (f"{account['biz']}:{query['mid'][0]}:{query.get('idx', ['1'])[0]}"
                        if query.get("mid") else url or f"{account['biz']}:{item.get('aid')}:{stamp}:{group_index}:{index}")
            records.append({"id": hashlib.sha256(identity.encode()).hexdigest()[:24],
                            "biz": account["biz"], "title": title, "url": url,
                            "kind": "article" if url else "unsupported", "text": "",
                            "publish_time": timestamp_text(stamp),
                            "raw_message": redact(item) if not url else None})
    return records, len(rows), total, has_more


class PlatformHistoryClient:
    # Read-only endpoints only. A rate limit aborts the entire attempt.
    endpoints = (
        ("free_publish", {"action": "list"}),
        ("publish", {"action": "publish_list"}),
        ("appmsgpublish", {"sub": "list", "sub_action": "list_ex"}),
        ("appmsg", {"action": "list_ex", "type": 9}),
    )

    def __init__(self, session, token, interval=3):
        self.session, self.token = session, str(token)
        self.interval = max(2, interval)

    @classmethod
    def from_login(cls, data):
        token = str(data.get("token", ""))
        if not token.isdigit() or int(token) == 0:
            raise DownloadError("公众号后台登录结果缺少有效会话。")
        session = requests.Session()
        # NOTE: 禁用系统代理继承，避免连接微信时请求绕回本机自签名抓包代理触发 SSL 校验失败。
        session.trust_env = False
        session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json",
                                "Referer": "https://mp.weixin.qq.com/"})
        for cookie in data.get("cookies", []):
            domain = str(cookie.get("domain", "")).lstrip(".")
            if domain != "mp.weixin.qq.com":
                continue
            session.cookies.set(cookie["name"], cookie["value"], domain=cookie["domain"],
                                path=cookie.get("path", "/"), secure=bool(cookie.get("secure", True)))
        if not any(cookie.name == "slave_sid" for cookie in session.cookies):
            session.close()
            raise DownloadError("公众号后台登录未完成，缺少授权Cookie。")
        return cls(session, token)

    def request(self, endpoint, params):
        params = dict(params, token=self.token, f="json", lang="zh_CN", ajax=1)
        try:
            response = self.session.get("https://mp.weixin.qq.com/cgi-bin/" + endpoint,
                                        params=params, timeout=30, allow_redirects=False)
            if response.status_code in (401, 403, 429):
                raise PlatformDenied(f"公众平台限制本次访问（HTTP {response.status_code}），已停止。")
            if response.status_code != 200:
                raise DownloadError(f"公众平台请求失败（HTTP {response.status_code}）。")
            payload = response.json()
        except (requests.RequestException, ValueError):
            raise PlatformDenied("公众平台未返回有效数据，可能登录已失效或需要人工验证。") from None
        if not isinstance(payload, dict):
            raise DownloadError("公众平台返回了未知格式。")
        ret = payload.get("base_resp", {}).get("ret", payload.get("ret", -1))
        try:
            ret = int(ret)
        except (ValueError, TypeError):
            raise DownloadError("公众平台未返回有效状态码。") from None
        if ret == 200013:
            raise PlatformDenied("微信公众平台限制了历史列表读取（200013），已停止；更换接口或反复点击不能保证恢复。")
        if ret in (200003, 200002, -3):
            raise PlatformDenied("公众平台登录已失效或权限不足，请重新登录后再试。")
        if ret:
            raise DownloadError(f"公众平台接口不可用（错误码 {ret}）。")
        return payload

    def verify_target(self, account):
        if not account.get("name"):
            raise DownloadError("需先从内容页面识别公众号名称，再登录后台读取列表。")
        result = self.request("searchbiz", {"action": "search_biz", "query": account["name"], "begin": 0, "count": 10})
        for candidate in result.get("list", []):
            if candidate.get("fakeid") == account["biz"]:
                return candidate["fakeid"]
        raise WrongAccount("后台搜索未找到与该链接标识一致的公众号，未使用同名结果代替。")

    def validate_records(self, records, account):
        public_client = WechatDownloader()
        try:
            for record in records:
                if not record["url"]:
                    raise DownloadError("历史列表含无来源链接的消息，无法确认目标账号；该接口未采用。")
                query = parse_qs(urlparse(record["url"]).query)
                if query.get("__biz") == [account["biz"]]:
                    continue
                try:
                    source = public_client.fetch_article(record["url"])
                    found = identify_account(record["url"], source)
                except Exception:
                    raise WrongAccount("无法核对返回内容属于目标公众号，该接口未采用。") from None
                if found["biz"] != account["biz"]:
                    raise WrongAccount("接口返回了其他公众号的内容，未采用该接口。")
        finally:
            public_client.session.close()

    def collect(self, archive, cancelled=lambda: False, max_pages=1000):
        archive.set_coverage(False, "正在通过公众平台读取历史列表")
        fakeid = self.verify_target(archive.account)
        selected = None
        first = None
        for endpoint, options in self.endpoints:
            if cancelled():
                return
            archive.log(f"核对历史接口：{endpoint}")
            try:
                payload = self.request(endpoint, dict(options, fakeid=fakeid, begin=0, count=5))
                parsed = parse_platform_page(payload, archive.account)
                records, group_count, _, _ = parsed
                if not records or not group_count:
                    raise DownloadError("接口未返回目标号内容，不能据此判断历史为空。")
                self.validate_records(records, archive.account)
                selected, first = (endpoint, options), parsed
                break
            except PlatformDenied:
                raise
            except DownloadError as error:
                archive.log(str(error))
                self.pause(cancelled)
        if selected is None:
            raise DownloadError("后台登录成功，但各历史接口未返回可验证的目标列表。整号列表尚未获取，已有单篇下载仍可使用。")
        endpoint, options = selected
        begin = 0
        seen = set()
        for page in range(max_pages):
            if cancelled():
                return
            if page == 0:
                records, group_count, total, has_more = first
            else:
                payload = self.request(endpoint, dict(options, fakeid=fakeid, begin=begin, count=5))
                records, group_count, total, has_more = parse_platform_page(payload, archive.account)
                self.validate_records(records, archive.account)
            identity = tuple(record["id"] for record in records)
            if identity and identity in seen:
                raise DownloadError("后台重复返回相同列表，已停止；历史未取完。")
            seen.add(identity)
            archive.merge(records)
            begin += group_count
            archive.log(f"后台历史第{page + 1}页：{len(records)}条；累计{len(archive.data['items'])}条")
            terminal = str(has_more) == "0" if has_more is not None else total is not None and begin >= total
            if terminal:
                archive.set_coverage(True, "公众平台返回的列表已读取至明确末页；不保证该接口涵盖所有短内容或不可见内容，请与主页核对")
                return
            if not group_count:
                raise DownloadError("接口返回空页但未提供完整性依据，保留已有列表，未标记完整。")
            self.pause(cancelled)
        archive.set_coverage(False, "已达到分页上限，列表未取完")

    def pause(self, cancelled):
        deadline = time.monotonic() + self.interval
        while time.monotonic() < deadline and not cancelled():
            time.sleep(0.1)
