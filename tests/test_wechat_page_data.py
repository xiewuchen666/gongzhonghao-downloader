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
        self.assertEqual(assigned_string("var comment_id = '987654' * 1;", 'comment_id'), '987654')
        self.assertEqual(assigned_string("window.idx = 2;", 'idx'), '2')

    def test_data_literals_support_template_not_code(self):
        value = LiteralReader("{a: '9' * 1, b: [false, null, '中文\\x0a第二行',], c: '', d: 'LINK_TYPE_MP_APPMSG' * 1, e: 'BAD' * 1 || 'fallback',}").value()
        self.assertEqual(value, {'a': 9, 'b': [False, None, '中文\n第二行'], 'c': '', 'd': None, 'e': 'fallback'})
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
        self.assertEqual(article['content_kind'], 'picture')
        self.assertIn('完整贴图说明', article['content_html'])

    def test_type8_picture_post_extracts_content_noencode_and_cleans_topic_links(self):
        source = """<script>window.cgiDataNew = {
        item_show_type: '8' * 1,
        title: '贴图测试',
        nick_name: '测试号',
        create_time: '2026-12-01 13:47',
        picture_page_info_list: [{cdn_url: 'https://mmbiz.qpic.cn/example/0?wx_fmt=png'}],
        content_noencode: '第一段贴图文案，保留符号 < > &。\\x0a\\x0a第二段文案。\\x0a\\x0a<a class="wx_topic_link" topic-id="abc">#温暖日常</a>\\x0a<a class="wx_topic_link">#亲情</a>',
        desc: '已转义副本',
        desc_empty: false
        };</script>"""
        client = WechatDownloader()
        self.addCleanup(client.session.close)
        article = client.parse_article(URL, source)
        self.assertEqual(len(article['image_items']), 1)
        text = ArticleExporter().build_plain_text(article)
        self.assertIn('第一段贴图文案，保留符号 < > &。', text)
        self.assertIn('第二段文案。', text)
        self.assertIn('#温暖日常', text)
        self.assertIn('#亲情', text)
        self.assertNotIn('wx_topic_link', text)
        self.assertNotIn('<a ', article['content_html'])

    def test_type8_picture_post_falls_back_to_unescaped_desc_when_noencode_missing(self):
        source = """<script>window.cgiDataNew = {
        item_show_type: '8' * 1,
        title: '贴图兜底',
        nick_name: '测试号',
        picture_page_info_list: [{cdn_url: 'https://mmbiz.qpic.cn/example/0?wx_fmt=jpg'}],
        desc: '兜底贴图文案\\x0a&lt;a class=&quot;wx_topic_link&quot;&gt;#标签&lt;/a&gt;',
        desc_empty: false
        };</script>"""
        client = WechatDownloader()
        self.addCleanup(client.session.close)
        article = client.parse_article(URL, source)
        text = ArticleExporter().build_plain_text(article)
        self.assertIn('兜底贴图文案', text)
        self.assertIn('#标签', text)
        self.assertNotIn('wx_topic_link', text)


if __name__ == '__main__':
    unittest.main()
