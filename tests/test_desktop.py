import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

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
        value = (self.root/'library.json').read_text()
        self.assertNotIn('PRIVATE', value)
        self.assertNotIn('key=', value)
        self.assertEqual(len(self.store.articles()), 1)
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
        item=self.store.articles()[0]
        self.assertEqual(work.enqueue([item],['TXT','Markdown','HTML']),(1,0))
        work.pending.join()
        result=self.store.articles()[0]
        self.assertEqual(result['status'],'done')
        self.assertEqual(set(result['outputs']),{'TXT','Markdown','HTML'})
        for path in result['outputs'].values():self.assertIn('正文最后一段',Path(path).read_text())
        self.assertIn('Content-Security-Policy',Path(result['outputs']['HTML']).read_text())
        self.assertEqual(work.enqueue([result],['TXT']),(0,1))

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
        Path(json.loads(manifest.read_text())[0]).unlink()
        self.assertFalse(self.store.complete(item,['图片']))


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
            (Path(d)/'guard-generation').write_text('current')
            with patch('connection_guard.subprocess.run') as run:
                self.assertEqual(recover('/engine','/config',d,'current'),0)
                run.assert_not_called()


if __name__=='__main__':unittest.main()
