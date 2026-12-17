import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
from bs4 import BeautifulSoup

from app import App
from downloader import ArticleExporter, DownloadError, WechatDownloader, sanitize_filename

ARTICLE_URL = "https://mp.weixin.qq.com/s/example"
IMAGE_URL = "https://mmbiz.qpic.cn/mmbiz_png/example/640?wx_fmt=png"
ARTICLE_HTML = f'''<html><head><title>fallback</title></head><body>
<div id="img-content"><h1 id="activity-name">中文测试文章</h1>
<span id="js_name">测试公众号</span><span id="publish_time">2026年10月7日</span>
<div id="js_content"><p>第一段：普通文字。</p><p><strong>第二段：强调文字。</strong></p>
<img data-src="{IMAGE_URL}" src="placeholder.gif">
<section style="background-image:url('{IMAGE_URL}')">背景图文字</section>
<script>should_not_export()</script></div></div></body></html>'''


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.downloader = WechatDownloader()
        self.exporter = ArticleExporter()
        self.article = self.downloader.parse_article(ARTICLE_URL, ARTICLE_HTML)
        self.addCleanup(self.downloader.session.close)

    def test_session_ignores_system_proxy(self):
        self.assertFalse(self.downloader.session.trust_env)

    def test_parse_deduplicates_and_upgrades_images(self):
        self.assertEqual(self.article["title"], "中文测试文章")
        self.assertEqual(len(self.article["image_items"]), 1)
        self.assertIn("/0?wx_fmt=png", self.article["image_items"][0]["resolved_url"])

    def test_text_preserves_body_without_duplicating_title_or_scripts(self):
        text = self.exporter.build_plain_text(self.article)
        self.assertEqual(text.count("中文测试文章"), 1)
        self.assertIn("测试公众号-2026年10月7日", text)
        self.assertIn(f"链接：{ARTICLE_URL}", text)
        self.assertIn("第一段：普通文字。", text)
        self.assertNotIn("should_not_export", text)

    def test_picture_payload_does_not_overwrite_full_article_body(self):
        for payload in (
            'window.cgiDataNew = ' + json.dumps({'picture_page_info_list': [{'cdn_url': IMAGE_URL}]}),
            'var picture_page_info = ' + json.dumps({'list': [{'cdn_url': IMAGE_URL}], 'desc': '贴图说明'}),
        ):
            with self.subTest(payload=payload):
                source = ARTICLE_HTML + '<script>' + payload + ';</script>'
                article = self.downloader.parse_article(ARTICLE_URL, source)
                text = self.exporter.build_plain_text(article)
                self.assertIn('第一段：普通文字。', text)
                self.assertIn('第二段：强调文字。', text)
                self.assertIn('背景图文字', text)
                self.assertEqual(len(article['image_items']), 1)
                self.assertEqual(article['content_kind'], 'article')

    def test_short_text_dom_is_preserved_when_picture_payload_exists(self):
        source = '<div id="js_text_content">完整短正文</div><script>window.cgiDataNew = ' + json.dumps({'picture_page_info_list': [{'cdn_url': IMAGE_URL}]}) + ';</script>'
        article = self.downloader.parse_article(ARTICLE_URL, source)
        self.assertIn('完整短正文', self.exporter.build_plain_text(article))

    def test_empty_dom_uses_complete_text_page_data(self):
        source = '<div id="js_content"><script>placeholder()</script></div><script>window.cgiDataNew = {text_page_info: {content: "完整短正文"}};</script>'
        article = self.downloader.parse_article(ARTICLE_URL, source)
        self.assertIn('完整短正文', self.exporter.build_plain_text(article))

    def test_image_only_text_export_fails_without_overwriting_previous_file(self):
        source = '<h1 id="activity-name">中文测试文章</h1><div id="js_content"><img src="' + IMAGE_URL + '"></div>'
        article = self.downloader.parse_article(ARTICLE_URL, source)
        with self.assertRaisesRegex(DownloadError, '没有可导出的正文文字'):
            self.exporter.build_plain_text(article)
        with tempfile.TemporaryDirectory() as directory:
            target = App.article_directory(Path(directory), article['title'], ARTICLE_URL)
            text_path = target / (article['title'] + '.txt')
            text_path.write_text('原有完整正文', encoding='utf-8')
            app = App.__new__(App)
            app.closed = False
            logs, callbacks = [], []
            app.log = logs.append
            app.post_ui = callbacks.append
            with patch('app.WechatDownloader', return_value=self.downloader), patch.object(self.downloader, 'fetch_article', return_value=source):
                app._download_worker([ARTICLE_URL], directory, 'text', False)
            self.assertEqual(text_path.read_text(encoding='utf-8'), '原有完整正文')
            self.assertIn('成功: 0/1', logs)
            self.assertTrue(any('没有可导出的正文文字' in line for line in logs))
            with patch('app.messagebox.showerror') as dialog, patch('app.messagebox.showinfo') as success:
                callbacks[0]()
                dialog.assert_called_once()
                self.assertEqual(dialog.call_args.args[0], '下载失败')
                success.assert_not_called()

    def test_images_localized_for_img_and_css_with_unicode_paths(self):
        url = self.article["image_items"][0]["resolved_url"]
        with tempfile.TemporaryDirectory(prefix="中文 空格_") as directory:
            root = Path(directory).resolve()
            (root / "images").mkdir()
            (root / "images/001.png").write_bytes(b"image")
            localized = self.exporter.replace_html_image_sources(ARTICLE_URL, self.article["content_html"], {url: "images/001.png"})
            absolute = self.exporter.make_html_image_sources_absolute(localized, root)
            soup = BeautifulSoup(absolute, "html.parser")
            self.assertEqual(soup.img["src"], (root / "images/001.png").as_uri())
            self.assertNotIn("data-src", soup.img.attrs)
            self.assertIn((root / "images/001.png").as_uri(), soup.section["style"])

    def test_rejects_html_in_place_of_an_image(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(self.downloader, "download_binary", return_value=(b"validation", "text/html")):
                result = self.exporter.download_article_images(self.downloader, ARTICLE_URL, self.article, Path(directory))
            self.assertEqual(result, {})
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_image_download_falls_back_to_original_url_and_supports_svg_suffix(self):
        from downloader import ensure_suffix_from_content_type
        self.assertEqual(ensure_suffix_from_content_type("https://example.com/get.php?id=1", "image/svg+xml"), ".svg")
        with tempfile.TemporaryDirectory() as directory:
            calls = []
            def fake_download(url, referer):
                calls.append(url)
                if "/0?" in url:
                    raise requests.HTTPError("404")
                return b"<svg></svg>", "image/svg+xml"
            with patch.object(self.downloader, "download_binary", side_effect=fake_download):
                result = self.exporter.download_article_images(self.downloader, ARTICLE_URL, self.article, Path(directory))
            self.assertEqual(len(calls), 2)
            self.assertTrue(next(iter(result.values())).endswith(".svg"))

    def test_cookie_fallback_and_domain_filter(self):
        jar = requests.cookies.RequestsCookieJar()
        jar.set("test_cookie", "test_value", domain="mp.weixin.qq.com")
        with patch("downloader.browser_cookie3.chrome", side_effect=RuntimeError("locked")), patch("downloader.browser_cookie3.edge", return_value=jar) as edge:
            self.assertTrue(self.downloader.load_browser_cookies())
            edge.assert_called_once_with(domain_name="mp.weixin.qq.com")

    def test_same_title_articles_have_separate_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = App.article_directory(root, "同名文章", ARTICLE_URL)
            second = App.article_directory(root, "同名文章", ARTICLE_URL + "2")
            self.assertNotEqual(first, second)
            self.assertEqual(first, App.article_directory(root, "同名文章", ARTICLE_URL))
            self.assertEqual(second, App.article_directory(root, "同名文章", ARTICLE_URL + "2"))

    def test_chinese_filename_fits_macos_byte_limit(self):
        name = sanitize_filename("长标题" * 100)
        self.assertLessEqual(len(name.encode("utf-8")), 180)
        self.assertNotIn("/", sanitize_filename("测试/标题"))
        self.assertEqual(sanitize_filename("CON"), "wechat-article")

    def test_failed_pdf_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf = Path(directory) / "previous.pdf"
            pdf.write_bytes(b"%PDF-old")
            with patch.object(self.exporter, "find_pdf_browser", return_value="/fake/chrome"), patch.object(self.exporter, "_run_pdf_browser", side_effect=DownloadError("failed")):
                with self.assertRaises(DownloadError):
                    self.exporter.export_pdf_from_html("<p>hello</p>", pdf)
            self.assertEqual(pdf.read_bytes(), b"%PDF-old")

    def test_pdf_timeout_has_actionable_error(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(self.exporter, "find_pdf_browser", return_value="/fake/chrome"), patch("downloader.subprocess.Popen") as spawn, patch("downloader.time.monotonic", side_effect=[0, 91]), patch.object(self.exporter, "_stop_browser") as stop:
                spawn.return_value.poll.return_value = None
                with self.assertRaisesRegex(DownloadError, "超时"):
                    self.exporter.export_pdf_from_html("<p>hello</p>", Path(directory) / "new.pdf")
                stop.assert_called_once_with(spawn.return_value)

    def test_finished_pdf_does_not_wait_for_browser_to_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "done.pdf"
            pdf.write_bytes(b"%PDF-1.4\nfixture\n%%EOF\n")
            with patch("downloader.subprocess.Popen") as spawn, patch.object(self.exporter, "_stop_browser") as stop:
                spawn.return_value.poll.return_value = None
                self.exporter._run_pdf_browser(["fake"], pdf, root / "log")
                stop.assert_called_once_with(spawn.return_value)

    def test_truncated_pdf_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf = Path(directory) / "partial.pdf"
            pdf.write_bytes(b"%PDF-1.4\nunfinished")
            self.assertFalse(self.exporter._pdf_complete(pdf))

    def test_complete_pdf_saved_when_process_group_signal_denied(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'export.pdf'
            killpg_ctx = patch('downloader.os.killpg', side_effect=PermissionError('denied')) if hasattr(os, 'killpg') else patch('downloader.subprocess.run')
            with patch.object(self.exporter, 'find_pdf_browser', return_value='/fake/chrome'), patch('downloader.subprocess.Popen') as spawn, killpg_ctx:
                process = spawn.return_value
                process.poll.return_value = None
                def launch(command, **kwargs):
                    path = next(arg.split('=', 1)[1] for arg in command if arg.startswith('--print-to-pdf='))
                    Path(path).write_bytes(b'%PDF-1.4\nfixture\n%%EOF\n')
                    return process
                spawn.side_effect = launch
                self.exporter.export_pdf_from_html('<p>正文</p>', output)
                self.assertTrue(self.exporter._pdf_complete(output))
                process.terminate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
