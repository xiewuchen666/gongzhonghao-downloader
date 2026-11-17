import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from account_history import (AccountArchive, HistoryClient, identify_account,
    load_history_file, parse_history_page, public_url, capture_cached_session)
from downloader import DownloadError, WechatDownloader

BIZ = 'MzExample=='
ACCOUNT = identify_account('https://mp.weixin.qq.com/s?__biz=' + BIZ)
ARTICLE = 'https://mp.weixin.qq.com/s?__biz=MzExample%3D%3D&mid=7&idx=1&sn=abc'
SESSION = ACCOUNT['home_url'] + '&uin=test-user&key=SECRET&pass_ticket=PRIVATE'

def page(continuation=0, offset=10):
    return {'ret': 0, 'can_msg_continue': continuation, 'next_offset': offset,
        'general_msg_list': json.dumps({'list': [
            {'comm_msg_info': {'id': 1, 'datetime': 1700000000, 'type': 49},
             'app_msg_ext_info': {'title': '长文', 'content_url': ARTICLE + '&key=SECRET',
                'multi_app_msg_item_list': [{'title': '贴图', 'content_url': ARTICLE.replace('idx=1', 'idx=2')}] }},
            {'comm_msg_info': {'id': 2, 'datetime': 1700000001, 'type': 1, 'content': '完整短文字<br>第二行'}},
            {'comm_msg_info': {'id': 3, 'datetime': 1700000002, 'type': 34, 'content': '语音消息'},
             'voice_msg_ext_info': {'media_id': 'example', 'key': 'SECRET'}}]}, ensure_ascii=False)}

class HistoryTests(unittest.TestCase):
    def test_identity_from_short_link_page(self):
        found = identify_account('https://mp.weixin.qq.com/s/short', '<span id="js_name">贩财局</span><script>var biz = "MzExample==";</script>')
        self.assertEqual(found['biz'], BIZ)
        self.assertEqual(found['name'], '贩财局')

    def test_domain_and_auth_cleaning(self):
        for bad in ['https://mp.weixin.qq.com.evil.test/s', 'http://mp.weixin.qq.com/s', 'https://user@mp.weixin.qq.com/s']:
            with self.assertRaises(DownloadError):
                identify_account(bad)
        self.assertNotIn('SECRET', public_url(ARTICLE + '&key=SECRET'))

    def test_multi_articles_text_and_unknown_retained(self):
        records = parse_history_page(page(), BIZ)
        self.assertEqual(len(records), 4)
        self.assertEqual([r['kind'] for r in records], ['article', 'article', 'text', 'unsupported'])
        self.assertEqual(records[2]['text'], '完整短文字\n第二行')
        self.assertNotIn('SECRET', json.dumps(records))

    def test_import_har_filters_other_accounts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'history.har'
            entries = [{'request': {'url': SESSION.replace('action=home', 'action=getmsg')},
                'response': {'content': {'text': json.dumps(page())}}},
                {'request': {'url': SESSION.replace('MzExample', 'MzOther').replace('action=home', 'action=getmsg')},
                'response': {'content': {'text': 'invalid'}}}]
            path.write_text(json.dumps({'log': {'entries': entries}}))
            self.assertEqual(len(load_history_file(path, BIZ)), 4)

    def test_auth_failure_does_not_mark_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = AccountArchive(directory, ACCOUNT)
            session = Mock()
            session.get.return_value.status_code = 200
            session.get.return_value.json.return_value = {'ret': -3}
            with self.assertRaisesRegex(DownloadError, '错误码 -3'):
                HistoryClient(session, ACCOUNT, SESSION).collect(archive)
            self.assertFalse(archive.data['history_complete'])
            self.assertNotIn('SECRET', archive.path.read_text())

    def test_network_error_does_not_leak_auth(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Mock()
            session.get.side_effect = requests.ConnectionError('GET ' + SESSION)
            with self.assertRaises(DownloadError) as caught:
                HistoryClient(session, ACCOUNT, SESSION).collect(AccountArchive(directory, ACCOUNT))
            self.assertNotIn('SECRET', str(caught.exception))

    def test_requires_auth_and_matching_account(self):
        for url in [ACCOUNT['home_url'], SESSION.replace('MzExample', 'MzOther')]:
            with self.assertRaises(DownloadError):
                HistoryClient(Mock(), ACCOUNT, url)

    def test_pagination_and_terminal_page(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = AccountArchive(directory, ACCOUNT)
            session = Mock()
            response = session.get.return_value
            response.status_code = 200
            response.json.side_effect = [page(1), page(0)]
            client = HistoryClient(session, ACCOUNT, SESSION)
            client.interval = 0
            client.collect(archive)
            self.assertEqual(len(archive.data['items']), 4)
            self.assertTrue(archive.data['history_complete'])
            self.assertEqual(session.get.call_args_list[1].kwargs['params']['offset'], 10)
            self.assertFalse(session.get.call_args.kwargs['allow_redirects'])

    def test_bad_pagination_keeps_partial_index(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = AccountArchive(directory, ACCOUNT)
            session = Mock()
            session.get.return_value.status_code = 200
            session.get.return_value.json.return_value = page(1, 0)
            with self.assertRaisesRegex(DownloadError, '没有继续推进'):
                HistoryClient(session, ACCOUNT, SESSION).collect(archive)
            self.assertEqual(len(archive.data['items']), 4)
            self.assertFalse(archive.data['history_complete'])

    def test_cancel_does_not_issue_request(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Mock()
            archive = AccountArchive(directory, ACCOUNT)
            HistoryClient(session, ACCOUNT, SESSION).collect(archive, lambda: True)
            session.get.assert_not_called()
            self.assertFalse(archive.data['history_complete'])

    def test_resume_and_missing_file_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = AccountArchive(directory, ACCOUNT)
            record = parse_history_page(page(), BIZ)[2]
            archive.merge([record])
            with patch('account_history.time.monotonic', side_effect=range(100)):
                self.assertEqual(archive.download(Mock())['saved'], 1)
            item = archive.data['items'][0]
            text_path = next(archive.root.rglob('正文.txt'))
            self.assertIn('完整短文字', text_path.read_text())
            archive.merge([record])
            reloaded = AccountArchive(directory, ACCOUNT)
            self.assertEqual(reloaded.download(Mock())['skipped'], 1)
            text_path.unlink()
            with patch('account_history.time.monotonic', side_effect=range(100)):
                self.assertEqual(reloaded.download(Mock())['saved'], 1)

    def test_unknown_saved_as_unsupported(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = AccountArchive(directory, ACCOUNT)
            archive.merge([parse_history_page(page(), BIZ)[3]])
            result = archive.download(Mock())
            self.assertEqual(result['unsupported'], 1)
            self.assertEqual(result['saved'], 0)
            self.assertTrue(list(archive.root.rglob('未支持消息.json')))

    def test_image_only_article_archives_images_and_explains_text_file(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = AccountArchive(directory, ACCOUNT)
            archive.merge([parse_history_page(page(), BIZ)[0]])
            client = WechatDownloader()
            self.addCleanup(client.session.close)
            source = '<h1 id="activity-name">纯图片</h1><div id="js_content"><img src="https://mmbiz.qpic.cn/example/0"></div>'
            with patch.object(client, 'fetch_article', return_value=source), patch.object(client, 'download_binary', return_value=(b'image', 'image/png')):
                result = archive.download(client)
            self.assertEqual(result['saved'], 1)
            self.assertTrue(list(archive.root.rglob('images/001.png')))
            self.assertIn('正文仅含图片', next(archive.root.rglob('正文.txt')).read_text())
            self.assertIn('images/001.png', next(archive.root.rglob('正文.html')).read_text())

    def test_cache_candidate_scoped_to_account(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'cache').write_text(SESSION + '\nhttps://mp.weixin.qq.com/s?__biz=MzOther&key=NO&uin=OTHER')
            candidate = capture_cached_session(BIZ, [root])
            self.assertIn('SECRET', candidate)
            self.assertNotIn('OTHER', candidate)
            with self.assertRaises(DownloadError):
                capture_cached_session('MzMissing', [root])

class ShortContentTests(unittest.TestCase):
    def setUp(self):
        self.client = WechatDownloader()
        self.addCleanup(self.client.session.close)

    def test_picture_caption_and_images(self):
        data = {'desc': '贴图完整说明\n第二行', 'list': [{'cdn_url': 'https://mmbiz.qpic.cn/mmbiz_png/test/640?wx_fmt=png'}]}
        source = '<meta property="og:title" content="贴图标题"><script>var picture_page_info = ' + json.dumps(data) + ';</script>'
        article = self.client.parse_article(ARTICLE, source)
        self.assertIn('贴图完整说明', article['content_html'])
        self.assertEqual(len(article['image_items']), 1)
        self.assertIn('/0?', article['image_items'][0]['resolved_url'])

    def test_json_parse_picture_payload(self):
        data = {'desc': '完整说明', 'list': [{'cdn_url': 'https://mmbiz.qpic.cn/a/0'}]}
        source = '<script>var picture_page_info = JSON.parse(' + json.dumps(json.dumps(data)) + ');</script>'
        self.assertEqual(len(self.client.parse_article(ARTICLE, source)['image_items']), 1)

    def test_no_preview_as_body(self):
        for source in ['<meta property="og:description" content="只有摘要">', '<div id="js_content"></div>', '<div id="img-content"><h1>只有标题</h1></div>']:
            with self.assertRaises(DownloadError):
                self.client.parse_article(ARTICLE, source)

    def test_short_text_dom(self):
        article = self.client.parse_article(ARTICLE, '<title>短评</title><div id="js_text_content">第一行<br>第二行</div>')
        self.assertIn('第二行', article['content_html'])

if __name__ == '__main__':
    unittest.main()
