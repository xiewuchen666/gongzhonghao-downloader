"""Own the local WeChat connection; vendor engine is isolated from other tools.

The bundled engine is dingaiminGIT/wechat-article-batch-downloader v1.0.3.
See vendor/wechat_engine/LICENSE and THIRD_PARTY_NOTICES.md.
"""
import hashlib
import contextlib
import fcntl
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup
from account_history import redact
from desktop_core import atomic_json
from downloader import DownloadError, USER_AGENT
from wechat_page_data import assigned_string

API_PORT, PROXY_PORT = 2232, 2233


def resource_dir():
    return Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))


class WechatEngine:
    def __init__(self, data_dir, output_dir, notify=lambda: None, log=lambda text: None):
        self.data = Path(data_dir) / 'connection'
        self.data.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.binary = resource_dir() / 'vendor/wechat_engine/mp_article_batch_downloader'
        self.helper = resource_dir() / 'assets/trust_certificate'
        self.output = str(output_dir)
        self.config_path = self.data / 'config.json'
        self.cert = self.data / 'certs/root-ca.pem'
        self.process = None
        self.guard_process = None
        self.guard_connection = None
        self.generation = secrets.token_hex(16)
        self.connected = False
        self.state = '正在准备文章库…'
        self.notify, self.log = notify, log
        self.api_lock = threading.RLock()
        self.lifecycle = threading.RLock()
        self.session = requests.Session()
        self.session.trust_env = False
        self.recovering = set()
        self.recovered_at = {}
        self.traffic_at = 0
        self.article_at = 0
        self.close_event = threading.Event()
        token_file = self.data / 'local-token'
        if token_file.exists(): self.token = token_file.read_text().strip()
        else:
            self.token = secrets.token_urlsafe(32)
            token_file.write_text(self.token)
            token_file.chmod(0o600)

    def call(self, endpoint, body=None, timeout=18):
        try:
            with self.api_lock:
                response = self.session.request('POST' if body is not None else 'GET', f'http://127.0.0.1:{API_PORT}' + endpoint, json=body, timeout=timeout)
            response.raise_for_status()
            result = response.json()
        except (requests.RequestException, ValueError):
            raise DownloadError('本机连接服务暂未就绪，请稍后重试。') from None
        if result.get('code') != 0:
            raise DownloadError(redact(str(result.get('msg') or '本机服务未能完成请求。')))
        return result.get('data')

    @staticmethod
    def listening(port):
        with socket.socket() as sock:
            sock.settimeout(.3)
            return sock.connect_ex(('127.0.0.1', port)) == 0

    def start(self, connect=False):
        with self.lifecycle, self._network_lock():
            if self.process is None and (self.listening(API_PORT) or self.listening(PROXY_PORT)):
                raise DownloadError('下载助手已在运行，请使用已打开的窗口。')
            self._stop_process()
            if not self.binary.exists(): raise DownloadError('连接组件缺失，请重新打开完整的应用包。')
            if self.listening(API_PORT) or self.listening(PROXY_PORT):
                raise DownloadError('下载助手已在运行，请使用已打开的窗口。')
            if (self.data / 'proxy-snapshot.json').exists(): self._recover_network()
            config = {'api': {'hostname': '127.0.0.1', 'port': API_PORT, 'protocol': 'http'},
                'proxy': {'system': connect, 'hostname': '127.0.0.1', 'port': PROXY_PORT, 'skipInstallRootCert': True},
                'download': {'dir': self.output, 'playDoneAudio': False},
                'mp': {'disabled': False, 'refreshToken': self.token},
                'cert': {'name': 'Wechat Downloader Local CA', 'file': str(self.cert), 'key': str(self.cert.with_name('root-ca-key.pem'))}}
            atomic_json(self.config_path, config)
            generation_path = self.data / 'guard-generation'
            generation_path.write_text(self.generation)
            generation_path.chmod(0o600)
            if connect: self._start_guard()
            env = dict(os.environ, MP_ARCHIVE_DATA=str(self.data), MP_ARCHIVE_PARENT=str(os.getpid()),
                MP_ARTICLE_DOWNLOADER_CONFIG_FILEPATH=str(self.config_path))
            for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
                env.pop(key, None)
            self.process = subprocess.Popen([str(self.binary), '--config', str(self.config_path)], cwd=self.data,
                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, umask=0o077)
            threading.Thread(target=self._read_output, args=(self.process,), daemon=True).start()
            for _ in range(60):
                if self.process.poll() is not None: break
                try:
                    self.call('/api/desktop/info', timeout=.4)
                    # The API starts before the proxy. Do not announce a
                    # connected state while proxy activation is still pending.
                    if connect and (not (self.data / 'proxy-snapshot.json').exists() or not self.listening(PROXY_PORT)):
                        time.sleep(.15)
                        continue
                    self.connected = connect
                    self.state = '微信已连接 · 请在微信打开公众号文章' if connect else '文章库已就绪'
                    self.notify()
                    return
                except DownloadError: time.sleep(.15)
            self._stop_process()
            raise DownloadError('连接服务启动失败，请重试；如有其他下载器，请先退出。')

    def connect(self):
        if self.listening(2133):
            raise DownloadError('另一个公众号下载器正在连接微信，请先在原工具里断开连接或退出，再点击这里连接。')
        if not self.cert.exists(): self.start(False)
        check = subprocess.run(['/usr/bin/security', 'verify-cert', '-c', str(self.cert)], capture_output=True, timeout=15)
        if check.returncode:
            self.state = '请在系统提示中确认本机连接证书'
            self.notify()
            result = subprocess.run([str(self.helper), str(self.cert)], capture_output=True, text=True, timeout=120)
            if result.returncode: raise DownloadError('本机证书信任未完成。请再次点击连接，并在系统提示中确认。')
        self.start(True)

    def disconnect(self):
        self.start(False)

    def _stop_process(self):
        process = self.process
        if process and process.poll() is None:
            process.terminate()
            try: process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        self.process = None
        self.connected = False
        if (self.data / 'proxy-snapshot.json').exists(): self._recover_network()
        self._stop_guard()

    @contextlib.contextmanager
    def _network_lock(self):
        with (self.data / 'network.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _start_guard(self):
        path = self.data / ('guard-' + self.generation[:10] + '.sock')
        path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        path.chmod(0o600)
        server.listen(1)
        server.settimeout(15)
        command = [sys.executable]
        if not getattr(sys, 'frozen', False): command.append(str(resource_dir() / 'app.py'))
        command += ['--connection-guard', str(path), str(self.binary), str(self.config_path), str(self.data), self.generation]
        try:
            self.guard_process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT='1'), umask=0o077)
            self.guard_connection, _ = server.accept()
            self.guard_connection.settimeout(28)
            if self.guard_connection.recv(1) != b'R':
                raise DownloadError('网络恢复保护未能启动，请重开应用后重试。')
        except Exception:
            if self.guard_connection: self.guard_connection.close()
            self.guard_connection = None
            raise
        finally:
            server.close()
            path.unlink(missing_ok=True)

    def _stop_guard(self):
        if self.guard_connection is not None:
            self.guard_connection.sendall(b'S')
            self.guard_connection.shutdown(socket.SHUT_WR)
            reply = self.guard_connection.recv(1)
            self.guard_connection.close()
            self.guard_connection = None
            if reply != b'D':
                raise DownloadError('网络恢复保护未完成收尾，请稍后再退出。')
        if self.guard_process is not None:
            try: self.guard_process.wait(timeout=28)
            except subprocess.TimeoutExpired:
                raise DownloadError('网络恢复仍在进行，请稍候再退出。')
            self.guard_process = None

    def _recover_network(self):
        result = subprocess.run([str(self.binary), 'desktop-recover', '--config', str(self.config_path)],
            env=dict(os.environ, MP_ARCHIVE_DATA=str(self.data), MP_ARTICLE_DOWNLOADER_CONFIG_FILEPATH=str(self.config_path)), capture_output=True, timeout=20)
        if result.returncode:
            raise DownloadError('网络设置恢复未完成，请在设置中点击“恢复连接”。')

    def _read_output(self, process):
        # Raw engine requests include temporary credentials. Never persist them.
        for line in process.stdout:
            if process is not self.process or self.close_event.is_set(): break
            if '[mp inject]' in line and ' /s' in line:
                self.article_at = time.time()
            match = re.search(r'https://mp\.weixin\.qq\.com/[^\s)]+', line)
            if match:
                self.traffic_at = time.time()
                credential = self.credential_from_url(match.group())
                if credential:
                    biz = credential['biz']
                    if biz not in self.recovering and time.monotonic() - self.recovered_at.get(biz, 0) > 90:
                        self.recovering.add(biz)
                        threading.Thread(target=self._recover_cached_account, args=(credential,), daemon=True).start()
            if '"/api/mp/refresh' in line:
                self.notify()

    @staticmethod
    def credential_from_url(raw):
        parsed = urlsplit(raw)
        if parsed.scheme != 'https' or parsed.hostname != 'mp.weixin.qq.com': return None
        q = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        if not all(q.get(k) for k in ('__biz', 'uin', 'key')): return None
        fields = {'biz': q['__biz'], 'uin': q['uin'], 'key': q['key'], 'pass_ticket': q.get('pass_ticket', ''), 'appmsg_token': q.get('appmsg_token', '')}
        if q.get('author_id'): fields['author_id'] = q['author_id']
        return fields

    def _recover_cached_account(self, credential):
        """Cached article HTML still sends authenticated auxiliary requests.

        Register only after an authenticated profile request confirms its name.
        Both the raw request URL and the credentials remain off UI/log files.
        """
        biz = credential['biz']
        try:
            if self.close_event.wait(2): return
            accounts = self.accounts()
            existing = next((x for x in accounts if x['biz'] == biz), None)
            saved = self._credentials(biz)
            if existing and existing.get('is_effective') and saved.get('key') == credential['key']: return
            params = {k: credential[k] for k in ('uin', 'key', 'pass_ticket', 'appmsg_token') if credential.get(k)}
            params.update(__biz=biz, action='home', scene='124')
            with requests.Session() as session:
                session.trust_env = False
                response = session.get('https://mp.weixin.qq.com/mp/profile_ext', params=params, headers={'User-Agent': USER_AGENT}, timeout=15)
                response.raise_for_status()
                response.encoding = 'utf-8'
                source = response.text
            nickname = assigned_string(source, 'nickname')
            if not nickname: return
            credential.update(nickname=nickname, avatar_url=assigned_string(source, 'headimg'),
                refresh_uri='https://mp.weixin.qq.com/mp/profile_ext?' + urlencode({'action': 'home', '__biz': biz}))
            self.call('/api/mp/refresh?' + urlencode({'token': self.token}), credential)
            self.recovered_at[biz] = time.monotonic()
            self.log('已从微信页面请求识别公众号：' + nickname)
            self.notify()
        except Exception:
            # A failed fallback must not interrupt normal page injection.
            self.recovered_at[biz] = time.monotonic() - 70
        finally:
            self.recovering.discard(biz)

    def accounts(self):
        return (self.call('/api/mp/list?page_size=200') or {}).get('list') or []

    def scan(self, biz):
        return self.call('/api/desktop/scan?' + urlencode({'biz': biz}))

    def start_scan(self, biz, mode='all', limit=30, after=0, before=0, resume=False):
        return self.call('/api/desktop/scan', {'biz': biz, 'mode': mode, 'limit': limit, 'after': after, 'before': before, 'resume': resume})

    def pause_scan(self, biz):
        return self.call('/api/desktop/scan/pause', {'biz': biz})

    def authenticate(self, client, biz, url):
        account = self._credentials(biz)
        if not account: return url
        parsed = urlsplit(url)
        if parsed.hostname != 'mp.weixin.qq.com': return url
        q = {k:v[-1] for k,v in parse_qs(parsed.query).items()}
        for key in ('uin', 'key', 'pass_ticket', 'appmsg_token'):
            if account.get(key): q[key] = account[key]
        try:
            cookies = SimpleCookie(); cookies.load(account.get('cookie') or '')
            for name, morsel in cookies.items(): client.session.cookies.set(name, morsel.value, domain='mp.weixin.qq.com', secure=True)
        except Exception: pass
        return urlunsplit(parsed._replace(query=urlencode(q)))

    def _credentials(self, biz):
        # The public API deliberately omits credentials. Read only our own
        # engine's private session file, never another app's or a chat database.
        try:
            values = json.loads((self.data / 'mp.json').read_text())
            if isinstance(values, dict): return values.get(biz) or {}
        except (OSError, ValueError): pass
        return {}

    def close(self):
        self.close_event.set()
        with self.lifecycle, self._network_lock(): self._stop_process()
        self.session.close()
