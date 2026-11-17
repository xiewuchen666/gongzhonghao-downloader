"""Passive, target-scoped history collection. No credential persistence or replay."""
import hashlib
import html
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from account_history import AccountArchive, identify_account, parse_history_page, public_url
from downloader import DownloadError
from wechat_page_data import assigned_string

MAX_BODY = 8 * 1024 * 1024


class LocalHistoryCapture:
    def __init__(self, output, account, log=print):
        self.account = account
        self.archive = AccountArchive(output, account)
        self.log = log
        self.pages = {}
        self.conflict = False
        self.events = {"history_pages": 0, "target_public_pages": 0,
                       "unrecognized_target_pages": 0, "rejected_pages": 0}
        self.proof = self.archive.root / "本机监听进度.json"

    def accept(self, url, status, body):
        """Only target-account history enters the archive; never store headers/URLs."""
        parsed = urlparse(url)
        if (parsed.scheme != "https" or parsed.hostname != "mp.weixin.qq.com"
                or parsed.port not in (None, 443) or status != 200 or len(body) > MAX_BODY):
            return False
        query = parse_qs(parsed.query)
        source = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
        if parsed.path == "/mp/profile_ext":
            if query.get("__biz") != [self.account["biz"]]:
                return False
            action = query.get("action", [""])[0]
            if action == "getmsg":
                try:
                    payload = json.loads(source)
                    offset = int(query.get("offset", ["0"])[0])
                    if offset < 0:
                        raise ValueError()
                    return self._history(payload, offset)
                except (ValueError, TypeError, DownloadError, AttributeError):
                    self.events["rejected_pages"] += 1
                    self._save()
                    self.log("目标历史响应不可用；未保存原始请求或凭据。")
                    return False
            if action == "home":
                message_list = assigned_string(source, "msgList")
                if message_list:
                    try:
                        # The HTML home page usually omits authoritative paging
                        # metadata. Its records count, but it cannot prove an end.
                        self._history({"ret": 0, "general_msg_list": json.loads(html.unescape(message_list))}, 0)
                        return True
                    except (ValueError, TypeError, DownloadError, AttributeError):
                        pass
                self.events["unrecognized_target_pages"] += 1
                self._save()
                return False
        elif parsed.path.startswith("/s/") or parsed.path == "/s":
            try:
                if identify_account(url, source)["biz"] == self.account["biz"]:
                    self.events["target_public_pages"] += 1
                    self._save()
            except DownloadError:
                pass
        return False

    def _history(self, payload, offset):
        records = parse_history_page(payload, self.account["biz"])
        for record in records:
            if record["url"]:
                url_biz = parse_qs(urlparse(record["url"]).query).get("__biz")
                if url_biz and url_biz != [self.account["biz"]]:
                    raise DownloadError("响应包含其他公众号内容。")
        # Rebuild the allowlisted public record; unknown message structures
        # remain explicitly unsupported, without persisting arbitrary auth data.
        for record in records:
            if record["raw_message"] is not None:
                record["raw_message"] = {"note": "本机监听未保存未知结构的原始响应", "kind": "unsupported"}
        self.archive.merge(records)
        marker = str(payload.get("can_msg_continue", ""))
        next_offset = payload.get("next_offset")
        if marker not in {"0", "1"}:
            marker, next_offset = None, None
        elif marker == "1":
            try:
                next_offset = int(next_offset)
                if next_offset <= offset or not records:
                    raise ValueError()
            except (TypeError, ValueError):
                marker, next_offset = None, None
        else:
            next_offset = None
        digest = hashlib.sha256(json.dumps(records, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        old = self.pages.get(offset)
        if old and old["digest"] != digest:
            self.conflict = True
        # A later JSON first page may supply the continuation omitted by home.
        self.pages[offset] = {"offset": offset, "next_offset": next_offset,
                              "continue": marker, "count": len(records), "digest": digest}
        self.events["history_pages"] += 1
        complete = self._complete()
        self.archive.set_coverage(complete,
            "本次本机监听页面从0连续覆盖到明确末页；仅代表本次微信可见历史" if complete else
            "已保存本机监听到的历史页；尚未证明从首页至末页连续完整")
        self._save()
        self.log(f"已捕获历史第{offset}位置，合并后{len(self.archive.data['items'])}条；完整性{'已核对' if complete else '待核对'}。")
        return True

    def _complete(self):
        if self.conflict or not self.archive.data["items"]:
            return False
        offset, visited = 0, set()
        while offset in self.pages and offset not in visited:
            visited.add(offset)
            page = self.pages[offset]
            if page["continue"] == "0":
                return True
            if page["continue"] != "1":
                return False
            offset = page["next_offset"]
        return False

    def _save(self):
        data = {"account": self.account, "events": self.events,
                "pages": sorted(self.pages.values(), key=lambda p: p["offset"]),
                "page_conflict": self.conflict, "credentials_saved": False,
                "history_complete_this_run": self._complete()}
        temporary = self.proof.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.proof)
