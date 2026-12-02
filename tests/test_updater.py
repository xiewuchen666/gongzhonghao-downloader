import io
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import updater


class UpdaterTests(unittest.TestCase):
    def test_version_parsing_and_comparison(self):
        self.assertEqual(updater.parse_version('v2.6.0'), (2, 6, 0))
        self.assertEqual(updater.parse_version('2.6.1-beta.1'), (2, 6, 1))
        self.assertTrue(updater.is_newer_version('v2.6.0', '2.5.0'))
        self.assertTrue(updater.is_newer_version('2.10.0', '2.6.0'))
        self.assertFalse(updater.is_newer_version('v2.6.0', '2.6.0'))
        self.assertFalse(updater.is_newer_version('2.5.9', '2.6.0'))

    def test_select_release_asset_prefers_matching_platform_and_arch_zip(self):
        assets = [
            {
                'name': 'WeChat-Official-Account-Downloader-2.7.0-mac-arm64.dmg',
                'browser_download_url': 'https://github.com/xiewuchen666/gongzhonghao-downloader/releases/download/v2.7.0/mac.dmg',
                'size': 100,
            },
            {
                'name': 'WeChat-Official-Account-Downloader-2.7.0-mac-arm64.zip',
                'browser_download_url': 'https://github.com/xiewuchen666/gongzhonghao-downloader/releases/download/v2.7.0/mac.zip',
                'size': 200,
            },
            {
                'name': 'WeChat-Official-Account-Downloader-2.7.0-win-x64.zip',
                'browser_download_url': 'https://github.com/xiewuchen666/gongzhonghao-downloader/releases/download/v2.7.0/win.zip',
                'size': 300,
            },
            {
                'name': 'malicious-mac-arm64.zip',
                'browser_download_url': 'https://evil.example.com/mac.zip',
                'size': 50,
            },
        ]
        mac = updater.select_release_asset(assets, platform_name='darwin', machine='arm64')
        self.assertIsNotNone(mac)
        self.assertTrue(mac['name'].endswith('mac-arm64.zip'))

        win = updater.select_release_asset(assets, platform_name='win32', machine='AMD64')
        self.assertIsNotNone(win)
        self.assertTrue(win['name'].endswith('win-x64.zip'))

        untrusted = updater.select_release_asset([assets[-1]], platform_name='darwin', machine='arm64')
        self.assertIsNone(untrusted)

        # Intel Mac 不应错误回退到仅限 arm64 的压缩包
        intel_pick = updater.select_release_asset([assets[1]], platform_name='darwin', machine='x86_64')
        self.assertIsNone(intel_pick)

    def test_check_for_updates_parses_github_release(self):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            'tag_name': 'v2.7.0',
            'name': 'v2.7.0 更新',
            'body': '- 修复贴图文案下载\n- 新增应用内更新',
            'published_at': '2026-12-03T00:00:00Z',
            'html_url': 'https://github.com/xiewuchen666/gongzhonghao-downloader/releases/tag/v2.7.0',
            'assets': [
                {
                    'name': 'WeChat-Official-Account-Downloader-2.7.0-mac-arm64.zip',
                    'browser_download_url': 'https://github.com/xiewuchen666/gongzhonghao-downloader/releases/download/v2.7.0/mac.zip',
                    'size': 12345,
                }
            ],
        }
        mock_session = MagicMock()
        with patch('updater._get_with_proxy_fallback', return_value=(mock_session, mock_response)):
            info = updater.check_for_updates(current_version='2.6.0', platform_name='darwin', machine='arm64')
        self.assertTrue(info.has_update)
        self.assertEqual(info.latest_version, '2.7.0')
        self.assertEqual(info.asset_size, 12345)
        self.assertIn('修复贴图文案下载', info.notes)
        mock_session.close.assert_called_once()

    def test_detect_install_target_handles_source_and_frozen_modes(self):
        can, reason, target = updater.detect_install_target(platform_name='darwin', frozen=False)
        self.assertFalse(can)
        self.assertIn('源码', reason)
        self.assertIsNone(target)

        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / '公众号下载助手.app' / 'Contents' / 'MacOS'
            app_dir.mkdir(parents=True)
            exe = app_dir / '公众号下载助手'
            exe.write_bytes(b'bin')
            can, reason, target = updater.detect_install_target(
                platform_name='darwin',
                frozen=True,
                executable=str(exe),
            )
            self.assertTrue(can, reason)
            self.assertEqual(target, (Path(tmp) / '公众号下载助手.app').resolve())

    def test_download_release_asset_streams_and_verifies_size(self):
        release = updater.ReleaseInfo(
            current_version='2.6.0',
            latest_version='2.7.0',
            tag_name='v2.7.0',
            title='v2.7.0',
            notes='',
            published_at='',
            html_url='https://github.com/xiewuchen666/gongzhonghao-downloader/releases/tag/v2.7.0',
            has_update=True,
            asset_name='app-mac-arm64.zip',
            asset_url='https://github.com/xiewuchen666/gongzhonghao-downloader/releases/download/v2.7.0/app-mac-arm64.zip',
            asset_size=10,
        )
        mock_response = MagicMock()
        mock_response.headers = {'Content-Length': '10'}
        mock_response.iter_content.return_value = [b'12345', b'67890']
        mock_session = MagicMock()
        progress = []
        with tempfile.TemporaryDirectory() as tmp:
            with patch('updater._get_with_proxy_fallback', return_value=(mock_session, mock_response)):
                downloaded = updater.download_release_asset(
                    release,
                    Path(tmp),
                    progress_callback=lambda done, total: progress.append((done, total)),
                )
            self.assertEqual(downloaded.read_bytes(), b'1234567890')
            self.assertEqual(progress, [(5, 10), (10, 10)])

    def test_download_release_asset_honors_cancel(self):
        release = updater.ReleaseInfo(
            current_version='2.6.0',
            latest_version='2.7.0',
            tag_name='v2.7.0',
            title='v2.7.0',
            notes='',
            published_at='',
            html_url='https://github.com/xiewuchen666/gongzhonghao-downloader/releases/tag/v2.7.0',
            has_update=True,
            asset_name='app-mac-arm64.zip',
            asset_url='https://github.com/xiewuchen666/gongzhonghao-downloader/releases/download/v2.7.0/app-mac-arm64.zip',
            asset_size=10,
        )
        mock_response = MagicMock()
        mock_response.headers = {'Content-Length': '10'}
        mock_response.iter_content.return_value = [b'12345', b'67890']
        mock_session = MagicMock()
        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as tmp:
            with patch('updater._get_with_proxy_fallback', return_value=(mock_session, mock_response)):
                with self.assertRaisesRegex(updater.UpdateError, '已取消'):
                    updater.download_release_asset(release, Path(tmp), cancel_event=cancel)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_safe_extract_zip_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_zip = Path(tmp) / 'bad.zip'
            with zipfile.ZipFile(bad_zip, 'w') as zf:
                zf.writestr('../escape.txt', 'nope')
            with self.assertRaisesRegex(updater.UpdateError, '非法路径'):
                updater._safe_extract_zip(bad_zip, Path(tmp) / 'out')


if __name__ == '__main__':
    unittest.main()
