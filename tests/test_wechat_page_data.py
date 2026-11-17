import unittest
from pathlib import Path

from account_history import identify_account
from downloader import ArticleExporter, WechatDownloader
from wechat_page_data import LiteralReader, assigned_string, server_page_data

FIXTURE = Path(__file__).parent / 'fixtures/wechat_type9.html'
URL = 'https://mp.weixin.qq.com/s/short-text-example'


class PageDataTests(unittest.TestCase):
    def test_account_uses_nonempty_js_fallback(self):
        account = identify_account(URL, FIXTURE.read_text())
        self.assertEqual(account['biz'], 'MzExample==')
        self.assertEqual(account['name'], '测试公众号')

    def test_type9_full_text_without_content_dom(self):
        source = FIXTURE.read_text()
        client = WechatDownloader()
        self.addCleanup(client.session.close)
        article = client.parse_article(URL, source)
        self.assertEqual(article['publish_time'], '2026-10-17 08:36')
        text = ArticleExporter().build_plain_text(article)
        self.assertIn('第一段完整文字。', text)
        self.assertIn('最后一段。', text)
        self.assertIn("'甲'、\"乙\"，保留符号 < > &。", text)
        self.assertNotIn('不能当全文的摘要', text)
        self.assertNotIn('扫一扫', text)
        self.assertNotIn('cgiDataNew', text)

    def test_string_fallback_and_chained_assignment(self):
        self.assertEqual(assigned_string("window.biz = '' || '' || 'MzExample==';", 'biz'), 'MzExample==')
        self.assertEqual(assigned_string("window.msg_title = window.title = '中文\\x26标题' || '';", 'msg_title'), '中文&标题')
        self.assertEqual(assigned_string("window.nickname === '错误匹配';", 'nickname'), '')

    def test_data_literals_support_template_not_code(self):
        value = LiteralReader("{a: '9' * 1, b: [false, null, '中文\\x0a第二行',], c: '',}").value()
        self.assertEqual(value, {'a': 9, 'b': [False, None, '中文\n第二行'], 'c': ''})
        for source in ["fetch('https://example.com')", "{a: doSomething()}", "{a: '9' * 2}"]:
            with self.assertRaises(ValueError):
                LiteralReader(source).value()

    def test_parser_rejects_executable_data_and_preserves_literal_words(self):
        self.assertEqual(server_page_data("window.cgiDataNew = {x: doSomething()};"), {})
        result = server_page_data("window.cgiDataNew = {text_page_info: {content: 'title: hello } { nick_name: nope'}, nick_name: '真实名称'};")
        self.assertEqual(result['nick_name'], '真实名称')

    def test_new_picture_data_uses_real_image_list(self):
        source = """<script>window.cgiDataNew = {title: '贴图', nick_name: '测试号',
        picture_page_info_list: [{cdn_url: 'https://mmbiz.qpic.cn/example/640?wx_fmt=png'}],
        text_page_info: {content: '完整贴图说明'}};</script>"""
        client = WechatDownloader()
        self.addCleanup(client.session.close)
        article = client.parse_article(URL, source)
        self.assertEqual(len(article['image_items']), 1)
        self.assertIn('完整贴图说明', article['content_html'])


if __name__ == '__main__':
    unittest.main()
