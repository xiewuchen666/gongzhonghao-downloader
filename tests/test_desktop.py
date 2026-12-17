import json
import os
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from desktop_core import LibraryStore, DownloadQueue, markdown_document
from downloader import WechatDownloader, DownloadError
from wechat_engine import WechatEngine

URL = 'https://mp.weixin.qq.com/s?__biz=MzTest%3D%3D&mid=1&idx=1&sn=one'
HTML = '<h1 id="activity-name">完整文章</h1><span id="js_name">测试号</span><div id="js_content"><p>正文第一段。</p><p>正文最后一段。</p></div>'


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = LibraryStore(self.root/'library.json')
        self.store.sync_accounts([{'biz':'MzTest==','nickname':'测试号','is_effective':True,'key':'PRIVATE'}])
        self.store.merge('MzTest==',[{'url':URL+'&key=PRIVATE','title':'测试文章','published':1}])

    def test_public_library_strips_credentials(self):
        value = (self.root/'library.json').read_text(encoding='utf-8')
        self.assertNotIn('PRIVATE', value)
        self.assertNotIn('key=', value)
        self.assertEqual(len(self.store.articles()), 1)
        if os.name != 'nt':
            self.assertEqual((self.root/'library.json').stat().st_mode & 0o777, 0o600)

    def test_merge_does_not_lose_download_state(self):
        item=self.store.articles()[0]
        self.store.update(item['id'],status='failed',error='网络异常')
        self.store.merge('MzTest==',[{'url':URL,'title':'更新标题','published':2}])
        item=self.store.articles()[0]
        self.assertEqual(item['status'],'failed')
        self.assertEqual(item['title'],'更新标题')
        self.assertEqual(len(self.store.articles()),1)

    def test_restart_pauses_interrupted_queue_and_detects_missing_output(self):
        item=self.store.articles()[0]
        self.store.update(item['id'],status='downloading')
        reloaded=LibraryStore(self.store.path)
        self.assertEqual(reloaded.articles()[0]['status'],'paused')
        reloaded.update(item['id'],status='done',formats=['TXT'],outputs={'TXT':str(self.root/'missing.txt')})
        self.assertEqual(reloaded.articles()[0]['status'],'missing')

    def make_queue(self, html=HTML):
        client=WechatDownloader()
        patcher=patch.object(client,'fetch_article',return_value=html)
        patcher.start();self.addCleanup(patcher.stop)
        work=DownloadQueue(self.store,self.root/'output',client_factory=lambda:client)
        self.addCleanup(work.close)
        return work

    def test_selected_formats_export_real_body_and_skip_existing(self):
        work=self.make_queue()
        self.store.merge('MzTest==', [{'url': URL, 'published': 1797069899}])
        item=self.store.articles()[0]
        self.assertEqual(work.enqueue([item],['TXT','Markdown','HTML']),(1,0))
        work.pending.join()
        result=self.store.articles()[0]
        self.assertEqual(result['status'],'done')
        self.assertEqual(Path(result['directory']), self.root / 'output' / '测试号' / '2026-12-12 1804 完整文章')
        self.assertEqual(Path(result['outputs']['TXT']).name, '完整文章.txt')
        self.assertEqual(set(result['outputs']),{'TXT','Markdown','HTML'})
        for path in result['outputs'].values():self.assertIn('正文最后一段',Path(path).read_text(encoding='utf-8'))
        self.assertIn('Content-Security-Policy',Path(result['outputs']['HTML']).read_text(encoding='utf-8'))
        self.assertEqual(work.enqueue([result],['TXT']),(0,1))

    def test_link_download_uses_title_when_publish_time_is_unavailable(self):
        work = self.make_queue(HTML + '<span id="publish_time">未知</span>')
        items = self.store.add_urls(['https://mp.weixin.qq.com/s/no-publish-time'])
        self.assertEqual(work.enqueue(items, ['TXT']), (1, 0))
        work.pending.join()
        self.assertTrue((self.root / 'output' / '完整文章' / '完整文章.txt').is_file())

    def test_supplementing_formats_reuses_the_existing_title_directory(self):
        work = self.make_queue(HTML + '<span id="publish_time">2026-12-12 18:04</span>')
        items = self.store.add_urls([URL])
        previous_dir = self.root / 'output' / '完整文章'
        previous_dir.mkdir(parents=True)
        original = previous_dir / '完整文章.txt'
        original.write_text('已保存的正文', encoding='utf-8')
        self.store.update(
            items[0]['id'], directory=str(previous_dir), status='done',
            outputs={'TXT': str(original)}, formats=['TXT'],
        )
        self.assertEqual(work.enqueue(self.store.add_urls([URL]), ['Markdown']), (1, 0))
        work.pending.join()
        self.assertEqual(list(previous_dir.parent.iterdir()), [previous_dir])
        self.assertTrue((previous_dir / '完整文章.md').is_file())
        self.assertEqual(original.read_text(encoding='utf-8'), '已保存的正文')

    def test_image_only_txt_failure_preserves_previous_file(self):
        work=self.make_queue('<div id="js_content"><img src="https://mmbiz.qpic.cn/a/0"></div>')
        item=self.store.articles()[0]
        work.enqueue([item],['TXT']);work.pending.join()
        result=self.store.articles()[0]
        self.assertEqual(result['status'],'failed')
        self.assertIn('没有可导出的正文文字',result['error'])
        self.assertFalse(list((self.root/'output').rglob('*.txt')))

    def test_queue_prevents_duplicate_pending_jobs(self):
        work=self.make_queue();work.paused.set()
        item=self.store.articles()[0]
        self.assertEqual(work.enqueue([item,item],['TXT']),(1,1))
        self.assertEqual(work.enqueue([item],['TXT']),(0,1))
        work.paused.clear();work.pending.join()

    def test_batch_enqueue_writes_once_and_can_retry_after_a_failed_write(self):
        from desktop_core import atomic_json

        work = self.make_queue()
        work.paused.set()
        items = self.store.add_urls([
            'https://mp.weixin.qq.com/s/batch-one',
            'https://mp.weixin.qq.com/s/batch-two',
        ])
        with patch('desktop_core.atomic_json', side_effect=OSError('write failed')):
            with self.assertRaises(OSError):
                work.enqueue(items, ['TXT'])
        self.assertFalse(work.busy)
        self.assertEqual(self.store.active_download_count(), 0)
        self.assertTrue(work.pending.empty())

        with patch('desktop_core.atomic_json', wraps=atomic_json) as write:
            self.assertEqual(work.enqueue([*items, items[0]], ['TXT']), (2, 1))
            write.assert_called_once()
        self.assertEqual(self.store.active_download_count(), 2)

    def test_content_filter_reuses_scan_types_and_caches_legacy_page_types(self):
        legacy_picture = 'https://mp.weixin.qq.com/s/legacy-picture'
        unavailable = 'https://mp.weixin.qq.com/s/unavailable'
        listed_picture = 'https://mp.weixin.qq.com/s/listed-picture'
        self.store.merge('MzTest==', [
            {'url': legacy_picture},
            {'url': unavailable},
            {'url': listed_picture, 'item_show_type': 8},
        ])
        self.store.merge('MzTest==', [{'url': listed_picture}])
        picture_page = HTML + "<script>window.cgiDataNew = {item_show_type: 0, real_item_show_type: '8' * 1};</script>"
        work = self.make_queue()
        client = work.client_factory()

        def fetch(url):
            if url == unavailable:
                raise DownloadError('微信返回了验证页')
            return picture_page if url == legacy_picture else HTML

        with patch.object(client, 'fetch_article', side_effect=fetch) as fetch_article:
            pictures, unknown = work.filter_by_content_kind(self.store.articles(), 'picture')
            self.assertCountEqual([item['url'] for item in pictures], [legacy_picture, listed_picture])
            self.assertEqual(unknown, 1)
            self.assertEqual(len(fetch_article.call_args_list), 3)
            fetch_article.assert_any_call(legacy_picture)

            articles, unknown = work.filter_by_content_kind(LibraryStore(self.store.path).articles(), 'article')
            self.assertEqual([item['title'] for item in articles], ['测试文章'])
            self.assertEqual(unknown, 1)
            self.assertEqual(len(fetch_article.call_args_list), 4)
            self.assertEqual(fetch_article.call_args.args, (unavailable,))
        self.assertTrue(all(item['status'] == 'pending' for item in self.store.articles()))

    def test_library_download_options_use_checked_items_or_full_filter(self):
        from desktop_ui import DesktopApp, LIBRARY_DOWNLOAD_OPTIONS

        self.store.merge('MzTest==', [
            {'url': 'https://mp.weixin.qq.com/s/another', 'title': '测试贴图', 'item_show_type': 8},
            {'url': 'https://mp.weixin.qq.com/s/unmatched', 'title': '范围外文章'},
        ])
        app = DesktopApp.__new__(DesktopApp)
        app.store = self.store
        app.selected_biz = 'MzTest=='
        app.selected_ids = set()
        app.search = MagicMock()
        app.search.get.return_value = '测试'
        app.status_filter = 'pending'
        app.closing = False
        app.download_preparing = False
        app.download_btn = MagicMock()
        app.enqueue_items = MagicMock()
        checked = next(item for item in self.store.articles() if item['title'] == '范围外文章')
        self.store.update(checked['id'], status='failed')

        for option, kind in LIBRARY_DOWNLOAD_OPTIONS.items():
            with self.subTest(option=option):
                app.selected_ids.clear()
                app.download_articles(option)
                args, kwargs = app.enqueue_items.call_args
                self.assertEqual(kwargs, {'content_kind': kind})
                self.assertCountEqual([item['title'] for item in args[0]()], ['测试文章', '测试贴图'])

                app.selected_ids.add(checked['id'])
                app.download_articles(option)
                args, kwargs = app.enqueue_items.call_args
                self.assertEqual(kwargs, {'content_kind': kind})
                self.assertEqual([item['id'] for item in args[0]()], [checked['id']])

    def test_desktop_link_download_submits_on_a_worker(self):
        from desktop_ui import DesktopApp

        app = DesktopApp.__new__(DesktopApp)
        app.store = self.store
        app.exports = self.make_queue()
        app.exports.paused.set()
        app.view = 'links'
        app.closing = False
        app._operation_count = 0
        app.link_text = MagicMock()
        app.link_text.get.return_value = URL
        app.connect_btn = MagicMock()
        app.toast = MagicMock()
        app.log = MagicMock()
        app.show_view = MagicMock()
        app.formats = MagicMock(return_value=['TXT'])
        app.include_stats_var = MagicMock()
        app.include_stats_var.get.return_value = False
        app._update_downloads_badge = MagicMock()
        app._operation_finished = MagicMock()
        callbacks = queue.Queue()
        app.post = callbacks.put
        started = threading.Event()
        release = threading.Event()
        original_add_urls = self.store.add_urls

        def add_urls(urls):
            self.assertIsNot(threading.current_thread(), threading.main_thread())
            started.set()
            if not release.wait(3):
                raise AssertionError('等待界面返回超时')
            return original_add_urls(urls)

        with patch.object(self.store, 'add_urls', side_effect=add_urls):
            try:
                app.download_links()
                self.assertTrue(started.wait(2))
                self.assertTrue(callbacks.empty())
                app.show_view.assert_not_called()
            finally:
                release.set()
            callbacks.get(timeout=3)()
            callbacks.get(timeout=3)()
        app.show_view.assert_called_once_with('downloads')
        self.assertEqual(self.store.active_download_count(), 1)

    def test_markdown_keeps_structure_and_local_image(self):
        value=markdown_document({'title':'标题'},'<p><strong>加粗</strong>段落</p><p>结尾<img src="images/001.png"></p>')
        self.assertIn('**加粗**',value)
        self.assertIn('![](images/001.png)',value)
        self.assertIn('结尾',value)

    def test_image_only_export_and_missing_image_repair(self):
        client=WechatDownloader();self.addCleanup(client.session.close)
        work=DownloadQueue(self.store,self.root/'output',client_factory=lambda:client)
        self.addCleanup(work.close)
        source='<h1 id="activity-name">图片文章</h1><div id="js_content"><img src="https://mmbiz.qpic.cn/test/0"></div>'
        with patch.object(client,'fetch_article',return_value=source),patch.object(client,'download_binary',return_value=(b'image','image/png')):
            work.enqueue(self.store.articles(),['图片']);work.pending.join()
        item=self.store.articles()[0]
        self.assertEqual(item['status'],'done')
        self.assertEqual(set(item['outputs']),{'图片'})
        self.assertFalse(list((self.root/'output').rglob('*.txt')))
        manifest=Path(item['outputs']['图片'])
        Path(json.loads(manifest.read_text(encoding='utf-8'))[0]).unlink()
        self.assertFalse(self.store.complete(item,['图片']))

    def test_article_stats_and_comments_md_excel_export_in_dated_folder(self):
        from openpyxl import load_workbook

        html = (
            '<head><meta property="og:image" content="https://mmbiz.qpic.cn/cover/0?wx_fmt=jpeg"></head>'
            '<h1 id="activity-name">深度好文</h1>'
            '<span id="js_name">测试号</span><span id="publish_time">2026-11-25</span>'
            '<div id="js_content"><p>文章正文内容。</p><img src="https://mmbiz.qpic.cn/pic/0?wx_fmt=png"></div>'
            '<script>var comment_id = "888888";</script>'
        )
        client = WechatDownloader()
        patcher = patch.object(client, 'fetch_article', return_value=html)
        patcher.start()
        self.addCleanup(patcher.stop)
        bin_patcher = patch.object(client, 'download_binary', return_value=(b'\xff\xd8\xff\xe0fakejpeg', 'image/jpeg'))
        bin_patcher.start()
        self.addCleanup(bin_patcher.stop)

        fake_engine = type('FakeEngine', (), {
            'authenticate': lambda self, c, biz, url: url,
            'fetch_article_stats': lambda self, biz, mid, idx, sn, url: {
                'read_num': 100001, 'old_like_num': 520, 'like_num': 88, 'share_num': 12, 'comment_count': 2
            },
            'fetch_article_comments': lambda self, biz, cid, url, mid='', idx='1': {
                'enabled': True,
                'total': 2,
                'comments': [
                    {
                        'content_id': 'c1',
                        'nick_name': '读者甲',
                        'content': '干货满满',
                        'create_time': 1700000000,
                        'like_num': 99,
                        'is_top': True,
                        'ip_wording': '北京',
                        'replies': [
                            {'content': '感谢认可', 'create_time': 1700000100, 'like_num': 15, 'is_from_author': True, 'nick_name': ''}
                        ],
                    }
                ],
            },
        })()

        work = DownloadQueue(self.store, self.root / 'output', engine=fake_engine, client_factory=lambda: client)
        self.addCleanup(work.close)
        link_items = self.store.add_urls([URL])
        self.assertEqual(work.enqueue(link_items, ['TXT', 'Markdown', 'HTML', '留言MD', '留言Excel'], include_stats=True), (1, 0))
        work.pending.join()

        result = next(x for x in self.store.articles() if x['id'] == link_items[0]['id'])
        self.assertEqual(result['status'], 'done')
        folder = Path(result['directory'])
        self.assertEqual(folder.name, '2026-11-25 深度好文')
        self.assertEqual(folder.parent.resolve(), (self.root / 'output').resolve())
        self.assertFalse((folder / '.article.json').exists())
        self.assertTrue((folder / '封面.jpg').is_file())
        self.assertTrue((folder / '配图').is_dir())
        self.assertIn('配图/001.jpg', Path(result['outputs']['Markdown']).read_text(encoding='utf-8'))
        for fmt in ('TXT', 'Markdown', 'HTML'):
            text = Path(result['outputs'][fmt]).read_text(encoding='utf-8')
            self.assertIn('测试号-2026年11月25日', text)
            if fmt == 'HTML':
                self.assertIn('链接：<a href=', text)
            else:
                self.assertIn('链接：' + URL, text)
            self.assertIn('阅读 10万+ · 点赞 520 · 在看 88', text)
        self.assertEqual(Path(result['outputs']['留言MD']).name, '留言.md')
        self.assertEqual(Path(result['outputs']['留言Excel']).name, '留言.xlsx')
        md_comments = Path(result['outputs']['留言MD']).read_text(encoding='utf-8')
        self.assertIn('读者甲', md_comments)
        self.assertIn('👍 99', md_comments)
        self.assertIn('作者回复', md_comments)
        self.assertIn('👍 15', md_comments)

        wb = load_workbook(result['outputs']['留言Excel'])
        ws = wb.active
        self.assertEqual(ws.cell(1, 5).value, '点赞数')
        self.assertEqual(ws.cell(2, 2).value, '是')
        self.assertEqual(ws.cell(2, 3).value, '读者甲')
        self.assertEqual(ws.cell(2, 5).value, 99)
        self.assertEqual(ws.cell(2, 9).value, 15)
        wb.close()

    def test_web_download_uses_live_settings_and_reports_after_all_exports(self):
        from desktop_ui import DesktopApp
        from openpyxl import load_workbook

        engine = MagicMock(connected=True)
        engine.authenticate.side_effect = lambda client, biz, url: url
        engine.fetch_article_stats.return_value = {'read_num': 123, 'old_like_num': 8, 'like_num': 2}
        engine.fetch_article_comments.return_value = {
            'enabled': True, 'total': 1,
            'comments': [{'nick_name': '读者甲', 'content': '留言', 'like_num': 2, 'replies': []}],
        }
        client = WechatDownloader()
        self.addCleanup(client.session.close)
        work = DownloadQueue(self.store, self.root / 'web-output', engine=engine, client_factory=lambda: client)
        self.addCleanup(work.close)

        app = DesktopApp.__new__(DesktopApp)
        app.engine = engine
        app.store = self.store
        app.exports = work
        app.closing = False
        app.format_vars = {'Markdown': MagicMock()}
        app.format_vars['Markdown'].get.return_value = True
        app.include_stats_var = MagicMock()
        app.include_stats_var.get.return_value = True
        app.include_comments_var = MagicMock()
        app.include_comments_var.get.return_value = True
        app.comment_format_var = MagicMock()
        app.comment_format_var.get.return_value = 'Excel (.xlsx)'
        app._web_download_statuses = {}
        callbacks = queue.Queue()
        app.post = callbacks.put

        source = HTML + (
            '<span id="publish_time">2026年12月12日</span>'
            '<script>var comment_id = "888888"; var ct = "1797069899000";</script>'
        )
        with patch.object(client, 'fetch_article', return_value=source):
            request = {'id': 'first', 'url': URL}
            work.paused.set()
            resume_submission = threading.Event()
            started = threading.Event()
            add_urls = self.store.add_urls

            def blocked_add_urls(urls):
                self.assertIsNot(threading.current_thread(), threading.main_thread())
                started.set()
                if not resume_submission.wait(3):
                    raise AssertionError('界面线程没有及时返回')
                return add_urls(urls)

            with patch.object(self.store, 'add_urls', side_effect=blocked_add_urls) as add:
                try:
                    app._apply_web_downloads([request], {})
                    self.assertTrue(started.wait(2))
                    app._apply_web_downloads([request], {})
                    self.assertEqual(app._web_download_statuses, {'first': 'submitting'})
                    add.assert_called_once()
                finally:
                    resume_submission.set()
                callbacks.get(timeout=3)()
            self.assertEqual(app._web_download_statuses, {'first': 'queued'})
            self.assertTrue(callbacks.empty())
            work.paused.clear()
            work.pending.join()
            callbacks.get(timeout=3)()
            self.assertEqual(app._web_download_statuses, {'first': 'done'})
            result = self.store.articles()[0]
            self.assertEqual(set(result['outputs']), {'Markdown', '留言Excel'})
            self.assertEqual(Path(result['directory']), self.root / 'web-output' / '2026-12-12 1804 完整文章')
            self.assertIn('阅读 123 · 点赞 8 · 在看 2', Path(result['outputs']['Markdown']).read_text())
            workbook = load_workbook(result['outputs']['留言Excel'])
            self.addCleanup(workbook.close)
            self.assertEqual(workbook.active.cell(2, 3).value, '读者甲')
            app._apply_web_downloads([{'id': 'duplicate', 'url': URL}], {'first': 'done'})
            callbacks.get(timeout=3)()
            self.assertEqual(app._web_download_statuses, {'duplicate': 'saved'})

            with patch('desktop_core.write_comments_excel', side_effect=DownloadError('Excel 写入失败')):
                work.paused.set()
                app._apply_web_downloads([{'id': 'broken', 'url': URL.replace('&mid=1', '&mid=2')}], {})
                callbacks.get(timeout=3)()
                work.paused.clear()
                work.pending.join()
            callbacks.get(timeout=3)()
            self.assertEqual(app._web_download_statuses['broken'], 'failed')

    def test_engine_passive_cache_serves_stats_and_comments_without_session(self):
        with tempfile.TemporaryDirectory() as d:
            engine = WechatEngine(d, d)
            self.addCleanup(engine.session.close)
            cached = {
                'stats': {'read_num': 321, 'old_like_num': 12, 'like_num': 3, 'share_num': 0, 'comment_count': 1},
                'comment_total': 1,
                'comments': [{'content_id': 'x1', 'nick_name': '路人', 'content': '不错', 'create_time': 1700000000, 'like_num': 6, 'is_top': False, 'ip_wording': '上海', 'replies': []}],
            }
            with patch.object(engine, 'cached_extras', return_value=cached):
                stats = engine.fetch_article_stats('MzOther==', '1', '1', 'sn1', URL)
                comments = engine.fetch_article_comments('MzOther==', '777', URL)
            self.assertEqual(stats['read_num'], 321)
            self.assertEqual(comments['comments'][0]['like_num'], 6)

    def test_library_reads_do_not_wait_for_persistence(self):
        identity = self.store.articles()[0]['id']
        write_started = threading.Event()
        allow_write = threading.Event()
        from desktop_core import atomic_json

        def slow_write(path, data):
            write_started.set()
            if not allow_write.wait(3):
                raise AssertionError('存储测试未及时解除阻塞')
            atomic_json(path, data)

        with patch('desktop_core.atomic_json', side_effect=slow_write):
            thread = threading.Thread(
                target=self.store.update,
                args=(identity,),
                kwargs={'status': 'queued', 'requested_formats': ['Markdown']},
            )
            thread.start()
            reader = None
            try:
                self.assertTrue(write_started.wait(2))
                result = queue.Queue()
                reader = threading.Thread(target=lambda: result.put(self.store.active_download_count()))
                reader.start()
                self.assertEqual(result.get(timeout=1), 1)
            finally:
                allow_write.set()
                thread.join(2)
                if reader is not None:
                    reader.join(2)

    def test_delete_account_removes_store_and_engine_session(self):
        self.store.set_setting('selected_biz', 'MzTest==')
        self.store.delete_account('MzTest==', remove_articles=True)
        self.assertEqual(self.store.accounts(), [])
        self.assertEqual(self.store.articles('MzTest=='), [])
        self.assertIsNone(self.store.settings().get('selected_biz'))
        with tempfile.TemporaryDirectory() as d:
            engine = WechatEngine(d, d)
            self.addCleanup(engine.session.close)
            (engine.data / 'mp.json').write_text(json.dumps({'MzTest==': {'biz': 'MzTest=='}, 'MzKeep==': {'biz': 'MzKeep=='}}), encoding='utf-8')
            with patch.object(engine, 'call', side_effect=DownloadError('offline')):
                engine.delete_account('MzTest==')
            remaining = json.loads((engine.data / 'mp.json').read_text(encoding='utf-8'))
            self.assertNotIn('MzTest==', remaining)
            self.assertIn('MzKeep==', remaining)

    def test_delete_accounts_batch_removes_multiple_and_keeps_others(self):
        self.store.sync_accounts([
            {'biz': 'MzA==', 'nickname': '公众号A'},
            {'biz': 'MzB==', 'nickname': '公众号B'},
            {'biz': 'MzC==', 'nickname': '公众号C'},
        ])
        self.store.merge('MzA==', [{'url': 'https://mp.weixin.qq.com/s/a1', 'title': 'A1', 'published': 1}])
        self.store.merge('MzB==', [{'url': 'https://mp.weixin.qq.com/s/b1', 'title': 'B1', 'published': 2}])
        self.store.merge('MzC==', [{'url': 'https://mp.weixin.qq.com/s/c1', 'title': 'C1', 'published': 3}])
        self.store.set_setting('selected_biz', 'MzA==')

        self.store.delete_accounts(['MzA==', 'MzB=='], remove_articles=True)
        remaining_bizs = {a['biz'] for a in self.store.accounts()}
        self.assertNotIn('MzA==', remaining_bizs)
        self.assertNotIn('MzB==', remaining_bizs)
        self.assertIn('MzC==', remaining_bizs)
        self.assertEqual(self.store.articles('MzA=='), [])
        self.assertEqual(self.store.articles('MzB=='), [])
        self.assertEqual(len(self.store.articles('MzC==')), 1)
        self.assertIsNone(self.store.settings().get('selected_biz'))
        # 删除后后台队列回写旧文章 ID 不应抛 KeyError
        self.assertFalse(self.store.update('nonexistent-id', status='done'))

    def test_add_urls_preserves_existing_account_title_and_timestamp(self):
        self.store.merge('MzTest==', [{'url': URL, 'title': '真实标题', 'published': 1700000000}])
        items = self.store.add_urls([URL])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['biz'], 'MzTest==')
        self.assertEqual(items[0]['title'], '真实标题')
        self.assertEqual(items[0]['published'], 1700000000)

    def test_write_comments_excel_strips_illegal_xml_control_chars(self):
        from desktop_core import write_comments_excel
        from openpyxl import load_workbook
        target = self.root / '留言.xlsx'
        comments_data = {
            'enabled': True,
            'total': 1,
            'comments': [
                {
                    'content_id': '1',
                    'nick_name': '用户\x00测试\x0b',
                    'content': '正文含控制符\x1f正常文字',
                    'like_num': 3,
                    'create_time': 1700000000,
                    'ip_wording': '上海\x08',
                    'replies': [{'is_from_author': True, 'content': '回复\x0c内容', 'like_num': 1, 'create_time': 1700000100}],
                }
            ],
        }
        write_comments_excel(target, {'title': '测试'}, comments_data)
        wb = load_workbook(target)
        row = [cell.value for cell in wb.active[2]]
        self.assertEqual(row[2], '用户测试')
        self.assertEqual(row[3], '正文含控制符正常文字')
        self.assertEqual(row[6], '上海')
        self.assertEqual(row[7], '[作者] 回复内容')

    def test_fetch_article_comments_paginates_past_passive_cache_overlap(self):
        with tempfile.TemporaryDirectory() as d:
            engine = WechatEngine(d, d)
            self.addCleanup(engine.session.close)
            cached = {
                'comment_total': 2,
                'comments': [{'content_id': 'c1', 'nick_name': 'A', 'content': '第一条', 'like_num': 5, 'create_time': 1, 'replies': []}],
            }
            page1 = MagicMock()
            page1.json.return_value = {
                'base_resp': {'ret': 0},
                'elected_comment_total_cnt': 2,
                'continue_flag': 1,
                'buffer': 'buf2',
                'elected_comment': [{'content_id': 'c1', 'nick_name': 'A', 'content': '第一条', 'like_num': 5, 'create_time': 1}],
            }
            page2 = MagicMock()
            page2.json.return_value = {
                'base_resp': {'ret': 0},
                'elected_comment_total_cnt': 2,
                'continue_flag': 0,
                'buffer': '',
                'elected_comment': [{'content_id': 'c2', 'nick_name': 'B', 'content': '第二条', 'like_num': 2, 'create_time': 2}],
            }
            mock_session = MagicMock()
            mock_session.__enter__.return_value = mock_session
            mock_session.get.side_effect = [page1, page2]
            with patch.object(engine, 'cached_extras', return_value=cached), \
                 patch.object(engine, '_credentials', return_value={'uin': 'u', 'key': 'k'}), \
                 patch.object(engine, '_build_auth_session', return_value=mock_session), \
                 patch.object(engine.close_event, 'wait', return_value=False):
                result = engine.fetch_article_comments('MzTest==', '888', URL)
            self.assertEqual([c['content_id'] for c in result['comments']], ['c1', 'c2'])

    def test_stop_guard_tolerates_broken_pipe_and_clears_handles(self):
        with tempfile.TemporaryDirectory() as d:
            engine = WechatEngine(d, d)
            self.addCleanup(engine.session.close)
            broken_conn = MagicMock()
            broken_conn.sendall.side_effect = BrokenPipeError('gone')
            dead_proc = MagicMock()
            dead_proc.wait.return_value = 1
            dead_proc.poll.return_value = 1
            engine.guard_connection = broken_conn
            engine.guard_process = dead_proc
            engine._stop_guard()
            self.assertIsNone(engine.guard_connection)
            self.assertIsNone(engine.guard_process)


class EngineTests(unittest.TestCase):
    def test_api_ready_does_not_announce_connection_before_proxy_activation(self):
        with tempfile.TemporaryDirectory() as d:
            engine=WechatEngine(d,d);self.addCleanup(engine.session.close)
            def activate(_):
                self.assertFalse(engine.connected)
                (engine.data/'proxy-snapshot.json').write_text('{}')
            def listening(port):return engine.process is not None
            with patch.object(engine,'_stop_process'),patch.object(engine,'_start_guard'),patch.object(engine,'listening',side_effect=listening),patch.object(engine,'call',return_value={}) as api,patch('wechat_engine.subprocess.Popen') as spawn,patch('wechat_engine.time.sleep',side_effect=activate):
                spawn.return_value.poll.return_value=None
                spawn.return_value.stdout=[]
                engine.start(True)
                self.assertTrue(engine.connected)
                self.assertGreaterEqual(api.call_count,2)
            engine.process=None

    def test_second_instance_does_not_restore_active_instances_proxy(self):
        with tempfile.TemporaryDirectory() as d:
            engine=WechatEngine(d,d);self.addCleanup(engine.session.close)
            with patch.object(engine,'listening',return_value=True),patch.object(engine,'_stop_process') as stop:
                with self.assertRaisesRegex(DownloadError,'已在运行'):engine.start()
                stop.assert_not_called()

    def test_credentials_only_from_wechat_authenticated_requests(self):
        url='https://mp.weixin.qq.com/mp/jsmonitor?__biz=MzTest&uin=1&key=PRIVATE&pass_ticket=TICKET'
        value=WechatEngine.credential_from_url(url)
        self.assertEqual(value['biz'],'MzTest')
        for wrong in [url.replace('mp.weixin.qq.com','example.com'),url.replace('https:','http:'),'https://mp.weixin.qq.com/mp/jsmonitor?idkey=1']:
            self.assertIsNone(WechatEngine.credential_from_url(wrong))

    def test_cached_page_recovery_registers_name_without_logging_secrets(self):
        with tempfile.TemporaryDirectory() as d:
            messages=[];engine=WechatEngine(d,d,log=messages.append)
            self.addCleanup(engine.session.close)
            response=type('Response',(),{'raise_for_status':lambda s:None,'encoding':'utf-8','text':'<script>var nickname = "缓存页面公众号";</script>'})()
            credential={'biz':'MzTest','uin':'1','key':'PRIVATE','pass_ticket':'TICKET','appmsg_token':''}
            engine.recovering.add('MzTest')
            with patch.object(engine,'accounts',return_value=[]),patch.object(engine.close_event,'wait',return_value=False),patch('wechat_engine.requests.Session') as session,patch.object(engine,'call',return_value=None) as call:
                session.return_value.__enter__.return_value.get.return_value=response
                engine._recover_cached_account(credential)
                self.assertEqual(call.call_args.args[1]['nickname'],'缓存页面公众号')
                self.assertNotIn('PRIVATE',''.join(messages))
                self.assertNotIn('TICKET',''.join(messages))
            self.assertNotIn('MzTest',engine.recovering)

    def test_auth_stays_on_article_host_and_out_of_public_library(self):
        with tempfile.TemporaryDirectory() as d:
            engine=WechatEngine(d,d);self.addCleanup(engine.session.close)
            (engine.data/'mp.json').write_text(json.dumps({'MzTest':{'key':'PRIVATE','uin':'1','cookie':'test_cookie=value'}}))
            client=WechatDownloader();self.addCleanup(client.session.close)
            protected=engine.authenticate(client,'MzTest',URL)
            self.assertIn('key=PRIVATE',protected)
            self.assertEqual(engine.authenticate(client,'MzTest','https://example.com/image.png'),'https://example.com/image.png')
            self.assertEqual(next(iter(client.session.cookies)).domain,'mp.weixin.qq.com')



class GuardTests(unittest.TestCase):
    def test_recovery_uses_exact_profile_directory(self):
        from connection_guard import recover
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'proxy-snapshot.json').write_text('{}')
            (Path(d)/'guard-generation').write_text('current')
            with patch('connection_guard.subprocess.run') as run:
                run.return_value.returncode=0
                self.assertEqual(recover('/owned/engine','/owned/config.json',d,'current'),0)
                self.assertEqual(run.call_args.kwargs['env']['MP_ARCHIVE_DATA'],d)
                self.assertEqual(run.call_args.kwargs['env']['MP_ARTICLE_DOWNLOADER_CONFIG_FILEPATH'],'/owned/config.json')

    def test_old_guard_does_not_restore_a_new_connection(self):
        from connection_guard import recover
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'proxy-snapshot.json').write_text('{}')
            (Path(d)/'guard-generation').write_text('new')
            with patch('connection_guard.subprocess.run') as run:
                self.assertEqual(recover('/engine','/config',d,'old'),0)
                run.assert_not_called()

    def test_no_snapshot_does_not_change_network(self):
        from connection_guard import recover
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'guard-generation').write_text('current', encoding='utf-8')
            with patch('connection_guard.subprocess.run') as run:
                self.assertEqual(recover('/engine','/config',d,'current'),0)
                run.assert_not_called()

    def test_guard_process_normal_handshake_and_stop(self):
        with tempfile.TemporaryDirectory() as d:
            engine = WechatEngine(d, d)
            self.addCleanup(engine.session.close)
            (engine.data / 'guard-generation').write_text(engine.generation, encoding='utf-8')
            engine._start_guard()
            self.assertIsNotNone(engine.guard_process)
            engine._stop_guard()
            self.assertIsNone(engine.guard_process)
            self.assertIsNone(engine.guard_connection)


class BatchAccountUITests(unittest.TestCase):
    def test_manage_button_toggles_batch_bar_selection_and_delete(self):
        import tkinter as tk
        import customtkinter as ctk
        import desktop_ui

        try:
            root = ctk.CTk()
        except tk.TclError as exc:
            self.skipTest(f'Tk display unavailable: {exc}')
        root.withdraw()

        deleted_bizs: list[str] = []

        class StubEngine:
            def __init__(self, data_dir, output_dir, notify=None, log=None):
                self.connected = False
                self.state = '未连接微信'

            def start(self):
                pass

            def close(self):
                pass

            def status(self):
                return {'connected': False}

            def accounts(self):
                return []

            def scan(self, biz):
                return {}

            def delete_account(self, biz):
                deleted_bizs.append(biz)

        with tempfile.TemporaryDirectory() as d:
            store_seed = LibraryStore(Path(d) / 'library.json')
            store_seed.sync_accounts([
                {'biz': 'MzA==', 'nickname': '翠华闲谈', 'is_effective': True},
                {'biz': 'MzB==', 'nickname': '老谢巨有才', 'is_effective': True},
                {'biz': 'MzC==', 'nickname': '英子的影', 'is_effective': True},
            ])
            with patch.object(desktop_ui.DesktopApp, 'run', lambda self, fn, *a, **kw: None):
                app = desktop_ui.DesktopApp(root, data_dir=d, engine_factory=StubEngine)
            try:
                app._render_accounts()
                self.assertFalse(app.account_batch_mode)
                self.assertEqual(app.account_batch_bar.winfo_manager(), '')
                self.assertEqual(app.account_manage_btn.cget('text'), '管理')
                self.assertEqual(app.download_btn.cget('values'), ['下载文章', '下载贴图', '下载全部'])
                self.assertEqual(app.download_btn.get(), '下载')

                # 侧栏公众号行不应设置抓手光标，且文本标签应使用原生 tk.Label 避免 macOS 深色模式 Canvas 灰块
                for widgets in app._account_row_widgets.values():
                    self.assertEqual(widgets['row'].cget('cursor'), '')
                    self.assertIs(type(widgets['name_lbl']), tk.Label)
                    self.assertIs(type(widgets['count_lbl']), tk.Label)

                # 切换选中项后，所有子控件底层 tk bg 必须与当前行色完全一致
                app.select_account('MzB==')
                self.assertEqual(app._account_row_widgets['MzA==']['name_lbl'].cget('bg'), desktop_ui.SIDE)
                self.assertEqual(tk.Misc.cget(app._account_row_widgets['MzA==']['avatar_lbl'], 'bg'), desktop_ui.SIDE)
                self.assertEqual(app._account_row_widgets['MzB==']['name_lbl'].cget('bg'), desktop_ui.SIDE_ACTIVE)
                self.assertEqual(tk.Misc.cget(app._account_row_widgets['MzB==']['avatar_lbl'], 'bg'), desktop_ui.SIDE_ACTIVE)

                # 单行互斥悬停：滑到新行时自动清除上一行的 hover 背景与删除按钮
                app._set_hovered_account('MzA==')
                self.assertEqual(app._account_row_widgets['MzA==']['name_lbl'].cget('bg'), desktop_ui.SIDE_HOVER)
                self.assertEqual(app._account_row_widgets['MzA==']['del_btn'].winfo_manager(), 'pack')
                app._set_hovered_account('MzC==')
                self.assertEqual(app._account_row_widgets['MzA==']['name_lbl'].cget('bg'), desktop_ui.SIDE)
                self.assertEqual(app._account_row_widgets['MzA==']['del_btn'].winfo_manager(), '')
                self.assertEqual(app._account_row_widgets['MzA==']['count_lbl'].winfo_manager(), 'pack')
                self.assertEqual(app._account_row_widgets['MzC==']['name_lbl'].cget('bg'), desktop_ui.SIDE_HOVER)
                app._set_hovered_account(None)
                self.assertEqual(app._account_row_widgets['MzC==']['name_lbl'].cget('bg'), desktop_ui.SIDE)

                # 进出管理模式应保留已有公众号行和头像控件。
                original_rows = {biz: widgets['row'] for biz, widgets in app._account_row_widgets.items()}
                original_avatar = app._account_row_widgets['MzA==']['avatar_lbl']
                app.account_manage_btn.invoke()
                self.assertTrue(app.account_batch_mode)
                self.assertEqual(app.account_batch_bar.winfo_manager(), 'pack')
                self.assertEqual(app.account_manage_btn.cget('text'), '完成')
                slaves = app.account_heading.master.pack_slaves()
                self.assertEqual(slaves.index(app.account_batch_bar), slaves.index(app.account_heading) + 1)
                self.assertEqual(len(app._account_row_widgets), 3)
                for biz, widgets in app._account_row_widgets.items():
                    self.assertIs(widgets['row'], original_rows[biz])
                    self.assertEqual(widgets['cb'].winfo_manager(), 'pack')
                    self.assertIsNotNone(widgets['cb_var'])
                self.assertIs(app._account_row_widgets['MzA==']['avatar_lbl'], original_avatar)
                self.assertEqual(app.account_batch_delete_btn.cget('state'), 'disabled')
                self.assertEqual(app.account_batch_delete_btn.cget('text'), '删除 (0)')

                # 单项勾选
                app.toggle_account_batch_item('MzA==')
                self.assertEqual(app.batch_account_bizs, {'MzA=='})
                self.assertTrue(app._account_row_widgets['MzA==']['cb_var'].get())
                self.assertEqual(app.account_batch_delete_btn.cget('state'), 'normal')
                self.assertEqual(app.account_batch_delete_btn.cget('text'), '删除 (1)')

                # 定时更新认证状态时，列表和操作栏无需重绘。
                app._set_hovered_account('MzC==')
                app.store.sync_accounts([{'biz': 'MzA==', 'nickname': '翠华闲谈', 'is_effective': False}])
                with (
                    patch.object(app.account_manage_btn, 'configure', wraps=app.account_manage_btn.configure) as manage_config,
                    patch.object(app.account_batch_delete_btn, 'configure', wraps=app.account_batch_delete_btn.configure) as delete_config,
                    patch.object(original_rows['MzA=='], 'configure', wraps=original_rows['MzA=='].configure) as row_config,
                ):
                    for _ in range(3):
                        app._apply_refresh({}, 'MzA==')
                    manage_config.assert_not_called()
                    delete_config.assert_not_called()
                    row_config.assert_not_called()

                # 文章数发生变化时，原地更新数字并保留勾选和悬停。
                app.store.merge('MzA==', [{'url': URL, 'title': '新文章', 'published': 1}])
                app._apply_refresh({}, 'MzA==')
                self.assertIs(app._account_row_widgets['MzA==']['row'], original_rows['MzA=='])
                self.assertEqual(app._account_row_widgets['MzA==']['count_lbl'].cget('text'), '1')
                self.assertTrue(app._account_row_widgets['MzA==']['cb_var'].get())
                self.assertEqual(app._hovered_account_biz, 'MzC==')

                # 改名导致排序变化时，也应保留原行。
                app.store.sync_accounts([{'biz': 'MzA==', 'nickname': '鹤鸣测试号'}])
                app._apply_refresh({}, 'MzA==')
                self.assertIs(app.account_box.pack_slaves()[-1], original_rows['MzA=='])
                self.assertEqual(app._account_row_widgets['MzA==']['name_lbl'].cget('text'), '鹤鸣测试号')

                # 全选与取消全选
                app.toggle_select_all_accounts()
                self.assertEqual(app.batch_account_bizs, {'MzA==', 'MzB==', 'MzC=='})
                self.assertEqual(app.account_batch_select_all_btn.cget('text'), '取消全选')
                self.assertEqual(app.account_batch_delete_btn.cget('text'), '删除 (3)')

                app.toggle_select_all_accounts()
                self.assertEqual(app.batch_account_bizs, set())
                self.assertEqual(app.account_batch_select_all_btn.cget('text'), '全选')
                self.assertEqual(app.account_batch_delete_btn.cget('state'), 'disabled')

                # 批量删除两个公众号
                app.toggle_account_batch_item('MzA==')
                app.toggle_account_batch_item('MzB==')
                with patch('desktop_ui.show_confirm_modal', return_value=True):
                    app.delete_selected_accounts()
                self.assertFalse(app.account_batch_mode)
                self.assertEqual(app.account_batch_bar.winfo_manager(), '')
                remaining_bizs = [a['biz'] for a in app.store.accounts()]
                self.assertEqual(remaining_bizs, ['MzC=='])
                self.assertIs(app._account_row_widgets['MzC==']['row'], original_rows['MzC=='])
                self.assertEqual(app._account_row_widgets['MzC==']['cb'].winfo_manager(), '')

                # 再次进入再点「完成」退出，操作栏应正常收起
                app.toggle_account_batch_mode()
                self.assertEqual(app.account_batch_bar.winfo_manager(), 'pack')
                app.toggle_account_batch_mode()
                self.assertEqual(app.account_batch_bar.winfo_manager(), '')
                self.assertEqual(app.account_manage_btn.cget('text'), '管理')

                # 顶部与底部导航项无嵌套 CTkButton 100ms 动画闪烁，切页与互斥悬停背景完全同步
                for nav_key in ('links', 'downloads', 'settings', 'library'):
                    app._set_hovered_nav(nav_key)
                    app.show_view(nav_key)
                    self.assertEqual(app._nav_widgets[nav_key]['row'].cget('fg_color'), desktop_ui.SIDE_ACTIVE)
                    self.assertEqual(app._nav_widgets[nav_key]['title_lbl'].cget('bg'), desktop_ui.SIDE_ACTIVE)
                    self.assertEqual(tk.Misc.cget(app._nav_widgets[nav_key]['icon_lbl'], 'bg'), desktop_ui.SIDE_ACTIVE)
                    for other_key in ('library', 'links', 'downloads', 'settings'):
                        if other_key != nav_key:
                            self.assertEqual(app._nav_widgets[other_key]['row'].cget('fg_color'), desktop_ui.SIDE)
                            self.assertEqual(app._nav_widgets[other_key]['title_lbl'].cget('bg'), desktop_ui.SIDE)
                app._set_hovered_nav(None)

                app.store.merge('MzC==', [{'url': URL, 'title': '新文章'}])
                app._render_rows()
                self.assertEqual(app.download_btn.cget('state'), 'normal')
                with patch.object(app, 'enqueue_items') as enqueue:
                    app.download_btn._dropdown_menu.invoke(1)
                    self.assertEqual(enqueue.call_args.kwargs, {'content_kind': 'picture'})
                    self.assertEqual(app.download_btn.get(), '下载')

                # 下载状态变化时保留其他任务的控件，避免重新绘制整个下载中心。
                items = app.store.add_urls([
                    'https://mp.weixin.qq.com/s/download-test-1',
                    'https://mp.weixin.qq.com/s/download-test-2',
                ])
                first_id, second_id = (item['id'] for item in items)
                for item in items:
                    app.store.update(item['id'], status='queued', requested_formats=['Markdown'])
                app.show_view('downloads')
                unchanged_row = app._download_rows[second_id][1]
                app.store.update(first_id, status='downloading')
                app._render_downloads()
                self.assertIs(app._download_rows[second_id][1], unchanged_row)
                self.assertIs(app.task_rows.pack_slaves()[0], app._download_rows[first_id][1])
                app.store.update(first_id, status='failed')
                app._render_downloads()
                self.assertIs(app._download_rows[second_id][1], unchanged_row)
                app.show_view('library')

                # 全窗口组件树不得残留任何 fg_color/bg_color == 'transparent' 的 CTk 控件，杜绝深色模式灰块与点击阴影
                app._toggle_extras_popover(app.extras_trigger_buttons[0])
                app.toast.show('测试', kind='info')
                transparent_widgets: list[str] = []

                def collect_transparent(w: tk.Misc, path: str = 'root') -> None:
                    if isinstance(w, ctk.CTkBaseClass):
                        fg = getattr(w, '_fg_color', None)
                        bg = getattr(w, '_bg_color', None)
                        if fg == 'transparent' or bg == 'transparent':
                            transparent_widgets.append(f'{path}:{fg}/{bg}')
                    for idx, child in enumerate(w.winfo_children()):
                        collect_transparent(child, f'{path}/{type(child).__name__}[{idx}]')

                collect_transparent(root)
                self.assertEqual(transparent_widgets, [])
                app._close_extras_popover()
                app.toast.hide()
            finally:
                app.closed = True
                app.exports.close()
                try:
                    root.destroy()
                except tk.TclError:
                    pass


if __name__=='__main__':unittest.main()
