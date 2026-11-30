import copy
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlencode
from unittest.mock import Mock

from live_capture import LocalHistoryCapture
try:
    from research.capture_wechat import restore, snapshot
except ModuleNotFoundError:
    restore = snapshot = None

BIZ = "MzA3NzgyNDA0MA=="
ACCOUNT = {"biz": BIZ, "name": "贩财局", "home_url": "https://mp.weixin.qq.com/mp/profile_ext?" + urlencode({"__biz": BIZ, "action": "home"})}


def payload(mid, more=1, next_offset=10, biz=BIZ):
    return {"ret": 0, "can_msg_continue": more, "next_offset": next_offset,
            "general_msg_list": {"list": [{"comm_msg_info": {"id": mid, "datetime": 1700000000, "type": 49},
                "app_msg_ext_info": {"title": f"内容{mid}", "content_url": "https://mp.weixin.qq.com/s?" + urlencode({"__biz": biz, "mid": mid, "idx": 1, "sn": "public", "key": "FAKE_SECRET"})}}]}}


def url(offset=0, biz=BIZ):
    return "https://mp.weixin.qq.com/mp/profile_ext?" + urlencode({"action": "getmsg", "__biz": biz, "offset": offset, "key": "FAKE_SECRET"})


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.collector = LocalHistoryCapture(self.temp.name, ACCOUNT, log=lambda *_: None)

    def accept(self, data, offset=0, request_url=None):
        return self.collector.accept(request_url or url(offset), 200, json.dumps(data).encode())

    def test_contiguous_pages_prove_end_and_strip_credentials(self):
        self.assertTrue(self.accept(payload(1)))
        self.assertFalse(self.collector.archive.data["history_complete"])
        self.assertTrue(self.accept(payload(2, 0), 10))
        self.assertTrue(self.collector.archive.data["history_complete"])
        for path in Path(self.temp.name).rglob("*.json"):
            self.assertNotIn("FAKE_SECRET", path.read_text(encoding="utf-8"))

    def test_missing_first_or_middle_page_never_marks_complete(self):
        self.accept(payload(3, 0), 20)
        self.accept(payload(1))
        self.assertFalse(self.collector.archive.data["history_complete"])

    def test_wrong_account_or_host_does_not_enter_archive(self):
        self.assertFalse(self.accept(payload(1), request_url=url(biz="OTHER")))
        self.assertFalse(self.accept(payload(1), request_url=url().replace("mp.weixin.qq.com", "example.com")))
        self.assertFalse(self.accept(payload(1, biz="OTHER")))
        self.assertEqual(self.collector.archive.data["items"], [])

    def test_error_empty_and_missing_marker_do_not_prove_completion(self):
        self.assertFalse(self.accept({"ret": 200013}))
        self.accept({"ret": 0, "general_msg_list": {"list": []}, "can_msg_continue": 0})
        self.assertFalse(self.collector.archive.data["history_complete"])
        data = payload(1)
        del data["can_msg_continue"]
        self.accept(data)
        self.assertFalse(self.collector.archive.data["history_complete"])

    def test_conflicting_page_snapshots_invalidate_completeness(self):
        self.accept(payload(1, 0))
        self.assertTrue(self.collector.archive.data["history_complete"])
        self.accept(payload(2, 0))
        self.assertFalse(self.collector.archive.data["history_complete"])

    def test_home_initial_records_cannot_claim_completion(self):
        messages = json.dumps(payload(1)["general_msg_list"])
        source = "var msgList = " + repr(messages) + ";"
        self.assertTrue(self.collector.accept(ACCOUNT["home_url"], 200, source.encode()))
        self.assertEqual(len(self.collector.archive.data["items"]), 1)
        self.assertFalse(self.collector.archive.data["history_complete"])

    def test_plain_text_and_unknown_message_types_remain_distinct(self):
        data = {"ret": 0, "can_msg_continue": 0, "general_msg_list": {"list": [
            {"comm_msg_info": {"id": 1, "datetime": 1700000000, "type": 1, "content": "完整短文字"}},
            {"comm_msg_info": {"id": 2, "datetime": 1700000001, "type": 3}, "private": "FAKE_SECRET"}]}}
        self.accept(data)
        self.assertEqual({item["kind"] for item in self.collector.archive.data["items"]}, {"text", "unsupported"})
        self.assertNotIn("FAKE_SECRET", self.collector.archive.path.read_text(encoding="utf-8"))


@unittest.skipIf(snapshot is None, "research/capture_wechat not present in repository")
class ProxyTests(unittest.TestCase):
    def fake_network(self, old):
        states = copy.deepcopy(old)
        calls = []

        def run(args):
            calls.append(args)
            option = args[1]
            if option == "-getautoproxyurl":
                return "URL: (null)\nEnabled: No\n"
            for protocol in states:
                if option == "-get" + protocol:
                    value = states[protocol]
                    return f"Enabled: {'Yes' if value['enabled'] else 'No'}\nServer: {value['server']}\nPort: {value['port']}\nAuthenticated Proxy Enabled: 0\n"
                if option == "-set" + protocol:
                    states[protocol].update(server=args[3], port=int(args[4]))
                    return ""
                if option == "-set" + protocol + "state":
                    states[protocol]["enabled"] = args[3] == "on"
                    return ""
            raise AssertionError(args)
        return states, calls, run

    def test_existing_proxy_becomes_upstream_and_both_settings_restore(self):
        old = {p: {"enabled": True, "server": "127.0.0.1", "port": 10808, "authenticated": False}
               for p in ("webproxy", "securewebproxy")}
        states, calls, run = self.fake_network(old)
        data = snapshot("Wi-Fi", 18763, run)
        self.assertEqual(data["upstream"], "http://127.0.0.1:10808")
        for p in states:
            states[p]["port"] = 18763
        self.assertEqual(restore(data, run), [])
        self.assertEqual(states, old)

    def test_external_proxy_change_is_not_overwritten(self):
        old = {p: {"enabled": True, "server": "127.0.0.1", "port": 10808, "authenticated": False}
               for p in ("webproxy", "securewebproxy")}
        states, calls, run = self.fake_network(old)
        data = snapshot("Wi-Fi", 18763, run)
        states["webproxy"]["port"] = 20000
        states["securewebproxy"]["port"] = 18763
        restore(data, run)
        self.assertEqual(states["webproxy"]["port"], 20000)
        self.assertEqual(states["securewebproxy"]["port"], 10808)

    def test_auto_proxy_and_unsupported_config_fail_before_changes(self):
        run = Mock(return_value="URL: https://example.com/proxy.pac\nEnabled: Yes\n")
        with self.assertRaises(RuntimeError):
            snapshot("Wi-Fi", 18763, run)
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
