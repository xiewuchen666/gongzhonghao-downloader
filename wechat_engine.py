"""Own the local WeChat connection; vendor engine is isolated from other tools.

The bundled engine is dingaiminGIT/wechat-article-batch-downloader v1.0.3.
See vendor/wechat_engine/LICENSE and THIRD_PARTY_NOTICES.md.
"""
import base64
import contextlib
import hashlib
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
from account_history import redact
from connection_guard import exclusive_lock
from desktop_core import atomic_json
from downloader import DownloadError, USER_AGENT
from wechat_page_data import assigned_string

API_PORT, PROXY_PORT = 2232, 2233
IS_WINDOWS = sys.platform == 'win32'


def resource_dir():
    return Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))


def _chmod_private(path: Path):
    if not IS_WINDOWS:
        path.chmod(0o600)


def _hidden_subprocess_kwargs():
    if IS_WINDOWS:
        return {'creationflags': subprocess.CREATE_NO_WINDOW}
    return {}


def _cert_sha1_thumbprint(cert_path: Path) -> str:
    """从 PEM 根证书计算 SHA1 指纹，用于 Windows 证书库精确校验。"""
    pem_text = cert_path.read_text(encoding='utf-8')
    body = ''.join(
        line.strip()
        for line in pem_text.splitlines()
        if line.strip() and not line.startswith('-----')
    )
    der = base64.b64decode(body)
    return hashlib.sha1(der).hexdigest()


class WechatEngine:
    def __init__(self, data_dir, output_dir, notify=lambda: None, log=lambda text: None):
        self.data = Path(data_dir) / 'connection'
        if IS_WINDOWS:
            self.data.mkdir(parents=True, exist_ok=True)
        else:
            self.data.mkdir(parents=True, exist_ok=True, mode=0o700)
        binary_name = 'mp_article_batch_downloader.exe' if IS_WINDOWS else 'mp_article_batch_downloader'
        self.binary = resource_dir() / 'vendor/wechat_engine' / binary_name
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
        self.web_download_token = secrets.token_urlsafe(32)
        token_file = self.data / 'local-token'
        if token_file.exists():
            self.token = token_file.read_text(encoding='utf-8').strip()
        else:
            self.token = secrets.token_urlsafe(32)
            token_file.write_text(self.token, encoding='utf-8')
            _chmod_private(token_file)

    def call(self, endpoint, body=None, timeout=18, headers=None):
        try:
            with self.api_lock:
                response = self.session.request(
                    'POST' if body is not None else 'GET',
                    f'http://127.0.0.1:{API_PORT}' + endpoint,
                    json=body,
                    timeout=timeout,
                    headers=headers,
                )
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
            if self.close_event.is_set():
                return
            if self.process is None and (self.listening(API_PORT) or self.listening(PROXY_PORT)):
                raise DownloadError('下载助手已在运行，请使用已打开的窗口。')
            self._stop_process()
            if not self.binary.exists():
                raise DownloadError('连接组件缺失，请重新打开完整的应用包。')
            if self.listening(API_PORT) or self.listening(PROXY_PORT):
                raise DownloadError('下载助手已在运行，请使用已打开的窗口。')
            if (self.data / 'proxy-snapshot.json').exists():
                self._recover_network()
            config = {
                'api': {'hostname': '127.0.0.1', 'port': API_PORT, 'protocol': 'http'},
                'proxy': {'system': connect, 'hostname': '127.0.0.1', 'port': PROXY_PORT, 'skipInstallRootCert': True},
                'download': {'dir': self.output, 'playDoneAudio': False},
                'mp': {'disabled': False, 'refreshToken': self.token},
                'cert': {
                    'name': 'Wechat Downloader Local CA',
                    'file': str(self.cert),
                    'key': str(self.cert.with_name('root-ca-key.pem')),
                },
            }
            atomic_json(self.config_path, config)
            generation_path = self.data / 'guard-generation'
            generation_path.write_text(self.generation, encoding='utf-8')
            _chmod_private(generation_path)
            if connect:
                self._start_guard()
            env = dict(
                os.environ,
                MP_ARCHIVE_DATA=str(self.data),
                MP_ARCHIVE_PARENT=str(os.getpid()),
                MP_ARCHIVE_WEB_DOWNLOAD_TOKEN=self.web_download_token,
                MP_ARTICLE_DOWNLOADER_CONFIG_FILEPATH=str(self.config_path),
            )
            for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
                env.pop(key, None)
            popen_kwargs = {
                'cwd': self.data,
                'env': env,
                'stdout': subprocess.PIPE,
                'stderr': subprocess.STDOUT,
                'text': True,
                'encoding': 'utf-8',
                'errors': 'replace',
                'bufsize': 1,
            }
            if IS_WINDOWS:
                popen_kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            else:
                popen_kwargs['umask'] = 0o077
            self.process = subprocess.Popen([str(self.binary), '--config', str(self.config_path)], **popen_kwargs)
            threading.Thread(target=self._read_output, args=(self.process,), daemon=True).start()
            for _ in range(60):
                if self.process.poll() is not None:
                    break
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
                except DownloadError:
                    time.sleep(.15)
            self._stop_process()
            raise DownloadError('连接服务启动失败，请重试；如有其他下载器，请先退出。')

    def _ensure_cert_trusted(self):
        if IS_WINDOWS:
            thumbprint = _cert_sha1_thumbprint(self.cert)
            check = subprocess.run(
                ['certutil', '-user', '-verifystore', 'Root', thumbprint],
                capture_output=True,
                timeout=15,
                **_hidden_subprocess_kwargs(),
            )
            if check.returncode != 0:
                self.state = '请在系统安全提示中点击“是”以信任本机连接证书'
                self.notify()
                result = subprocess.run(
                    ['certutil', '-user', '-addstore', 'Root', str(self.cert)],
                    capture_output=True,
                    timeout=120,
                    **_hidden_subprocess_kwargs(),
                )
                if result.returncode != 0:
                    raise DownloadError('本机证书信任未完成。请再次点击连接，并在系统安全提示中点击“是”。')
            return
        check = subprocess.run(['/usr/bin/security', 'verify-cert', '-c', str(self.cert)], capture_output=True, timeout=15)
        if check.returncode:
            self.state = '请在系统提示中确认本机连接证书'
            self.notify()
            result = subprocess.run([str(self.helper), str(self.cert)], capture_output=True, text=True, timeout=120)
            if result.returncode:
                raise DownloadError('本机证书信任未完成。请再次点击连接，并在系统提示中确认。')

    def connect(self):
        if self.listening(2133):
            raise DownloadError('另一个公众号下载器正在连接微信，请先在原工具里断开连接或退出，再点击这里连接。')
        if not self.cert.exists():
            self.start(False)
        self._ensure_cert_trusted()
        self.start(True)

    def disconnect(self):
        self.start(False)

    def _stop_process(self):
        process = self.process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        self.process = None
        self.connected = False
        if (self.data / 'proxy-snapshot.json').exists():
            self._recover_network()
        self._stop_guard()

    @contextlib.contextmanager
    def _network_lock(self):
        with exclusive_lock(self.data / 'network.lock'):
            yield

    def _start_guard(self):
        path = None
        if IS_WINDOWS:
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.bind(('127.0.0.1', 0))
            port = server.getsockname()[1]
            endpoint = f'tcp:127.0.0.1:{port}'
            expected = b'R' + self.generation.encode('ascii')
        else:
            path = self.data / ('guard-' + self.generation[:10] + '.sock')
            path.unlink(missing_ok=True)
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(path))
            path.chmod(0o600)
            endpoint = str(path)
            expected = b'R'
        server.listen(1)
        server.settimeout(15)
        command = [sys.executable]
        if not getattr(sys, 'frozen', False):
            command.append(str(resource_dir() / 'app.py'))
        command += ['--connection-guard', endpoint, str(self.binary), str(self.config_path), str(self.data), self.generation]
        popen_kwargs = {
            'stdin': subprocess.DEVNULL,
            'stdout': subprocess.DEVNULL,
            'stderr': subprocess.DEVNULL,
            'env': dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT='1'),
        }
        if IS_WINDOWS:
            # DETACHED_PROCESS 让守护进程脱离当前控制台且不创建新黑窗，主进程崩溃时可继续恢复代理。
            popen_kwargs['creationflags'] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs['start_new_session'] = True
            popen_kwargs['umask'] = 0o077
        try:
            self.guard_process = subprocess.Popen(command, **popen_kwargs)
            self.guard_connection, _ = server.accept()
            self.guard_connection.settimeout(28)
            handshake = b''
            while len(handshake) < len(expected):
                chunk = self.guard_connection.recv(len(expected) - len(handshake))
                if not chunk:
                    break
                handshake += chunk
            if handshake != expected:
                raise DownloadError('网络恢复保护未能启动，请重开应用后重试。')
        except Exception:
            if self.guard_connection:
                try:
                    self.guard_connection.close()
                except OSError:
                    pass
            self.guard_connection = None
            if self.guard_process is not None:
                try:
                    if self.guard_process.poll() is None:
                        self.guard_process.terminate()
                        self.guard_process.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        self.guard_process.kill()
                    except OSError:
                        pass
                self.guard_process = None
            raise
        finally:
            server.close()
            if path is not None:
                path.unlink(missing_ok=True)

    def _stop_guard(self):
        conn = self.guard_connection
        self.guard_connection = None
        guard_lost = False
        if conn is not None:
            reply = b''
            try:
                conn.sendall(b'S')
                conn.shutdown(socket.SHUT_WR)
                reply = conn.recv(1)
            except OSError:
                # 守护进程可能已提前退出或通道断开；主进程此时已自行恢复代理，继续清理句柄避免卡死退出。
                guard_lost = True
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
            if not guard_lost and reply != b'D':
                raise DownloadError('网络恢复保护未完成收尾，请稍后再退出。')
        proc = self.guard_process
        if proc is not None:
            try:
                proc.wait(timeout=28)
            except subprocess.TimeoutExpired:
                raise DownloadError('网络恢复仍在进行，请稍候再退出。')
            finally:
                if proc.poll() is not None or guard_lost:
                    self.guard_process = None

    def _recover_network(self):
        env = dict(
            os.environ,
            MP_ARCHIVE_DATA=str(self.data),
            MP_ARTICLE_DOWNLOADER_CONFIG_FILEPATH=str(self.config_path),
        )
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
            env.pop(key, None)
        result = subprocess.run(
            [str(self.binary), 'desktop-recover', '--config', str(self.config_path)],
            env=env,
            capture_output=True,
            timeout=20,
            **_hidden_subprocess_kwargs(),
        )
        if result.returncode:
            raise DownloadError('网络设置恢复未完成，请在设置中点击“恢复连接”。')

    def _read_output(self, process):
        # Raw engine requests include temporary credentials. Never persist them.
        for line in process.stdout:
            if process is not self.process or self.close_event.is_set():
                break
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
        if parsed.scheme != 'https' or parsed.hostname != 'mp.weixin.qq.com':
            return None
        q = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        if not all(q.get(k) for k in ('__biz', 'uin', 'key')):
            return None
        fields = {
            'biz': q['__biz'],
            'uin': q['uin'],
            'key': q['key'],
            'pass_ticket': q.get('pass_ticket', ''),
            'appmsg_token': q.get('appmsg_token', ''),
        }
        if q.get('author_id'):
            fields['author_id'] = q['author_id']
        return fields

    def _recover_cached_account(self, credential):
        """Cached article HTML still sends authenticated auxiliary requests.

        Register only after an authenticated profile request confirms its name.
        Both the raw request URL and the credentials remain off UI/log files.
        """
        biz = credential['biz']
        try:
            if self.close_event.wait(2):
                return
            accounts = self.accounts()
            existing = next((x for x in accounts if x['biz'] == biz), None)
            saved = self._credentials(biz)
            if existing and existing.get('is_effective') and saved.get('key') == credential['key']:
                return
            params = {k: credential[k] for k in ('uin', 'key', 'pass_ticket', 'appmsg_token') if credential.get(k)}
            params.update(__biz=biz, action='home', scene='124')
            with requests.Session() as session:
                session.trust_env = False
                response = session.get(
                    'https://mp.weixin.qq.com/mp/profile_ext',
                    params=params,
                    headers={'User-Agent': USER_AGENT},
                    timeout=15,
                )
                response.raise_for_status()
                response.encoding = 'utf-8'
                source = response.text
            nickname = assigned_string(source, 'nickname')
            if not nickname:
                return
            credential.update(
                nickname=nickname,
                avatar_url=assigned_string(source, 'headimg'),
                refresh_uri='https://mp.weixin.qq.com/mp/profile_ext?' + urlencode({'action': 'home', '__biz': biz}),
            )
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

    def sync_web_downloads(self, statuses):
        return self.call(
            '/api/desktop/web-download/sync',
            statuses,
            timeout=3,
            headers={'X-Desktop-Download-Token': self.web_download_token},
        ) or []

    def scan(self, biz):
        return self.call('/api/desktop/scan?' + urlencode({'biz': biz}))

    def start_scan(self, biz, mode='all', limit=30, after=0, before=0, resume=False):
        return self.call('/api/desktop/scan', {'biz': biz, 'mode': mode, 'limit': limit, 'after': after, 'before': before, 'resume': resume})

    def pause_scan(self, biz):
        return self.call('/api/desktop/scan/pause', {'biz': biz})

    def delete_account(self, biz):
        """从本机引擎内存与私有会话文件中移除指定公众号。"""
        if not biz:
            return
        try:
            self.pause_scan(biz)
        except DownloadError:
            pass
        try:
            self.call('/api/mp/delete?' + urlencode({'token': self.token}), {'biz': biz})
        except DownloadError:
            # 引擎未运行或接口返回异常时，兜底直接从私有会话文件移除，防止重开后复现。
            mp_file = self.data / 'mp.json'
            try:
                values = json.loads(mp_file.read_text(encoding='utf-8'))
                if isinstance(values, dict) and biz in values:
                    values.pop(biz, None)
                    atomic_json(mp_file, values)
            except (OSError, ValueError):
                pass
        self.recovered_at.pop(biz, None)

    def cached_extras(self, biz='', mid='', idx='1', comment_id=''):
        """查询 Go 引擎被动截获的阅读数据与评论缓存。"""
        params = {k: str(v) for k, v in (('biz', biz), ('mid', mid), ('idx', idx), ('comment_id', comment_id)) if v}
        if not params:
            return {}
        try:
            return self.call('/api/desktop/article-extras?' + urlencode(params), timeout=5) or {}
        except DownloadError:
            return {}

    def _build_auth_session(self, account):
        session = requests.Session()
        session.trust_env = False
        session.headers.update({'User-Agent': USER_AGENT})
        try:
            cookies = SimpleCookie()
            cookies.load(account.get('cookie') or '')
            for name, morsel in cookies.items():
                session.cookies.set(name, morsel.value, domain='mp.weixin.qq.com', secure=True)
        except Exception:
            pass
        return session

    def fetch_article_stats(self, biz, mid, idx, sn, article_url):
        """双通道获取文章阅读量/点赞/在看/留言数：优先被动截获，不足时主动拉取。"""
        cached = self.cached_extras(biz=biz, mid=mid, idx=idx or '1')
        if cached.get('stats'):
            return cached['stats']
        if not biz or not mid or not sn:
            raise DownloadError('文章缺少标识参数，无法获取文章数据。')
        account = self._credentials(biz)
        if not account or not (account.get('uin') and account.get('key')):
            raise DownloadError('缺少该公众号的微信会话，无法获取文章数据；请先连接微信并在微信中打开该文章（或该公众号任意文章）后重试。')
        query = {
            'f': 'json',
            'mock': '',
            'fasttmplajax': '1',
            'uin': account['uin'],
            'key': account['key'],
        }
        if account.get('pass_ticket'):
            query['pass_ticket'] = account['pass_ticket']
        if account.get('appmsg_token'):
            query['appmsg_token'] = account['appmsg_token']
        form = {
            '__biz': biz,
            'mid': str(mid),
            'sn': str(sn),
            'idx': str(idx or '1'),
            'is_only_read': '1',
            'is_temp_url': '0',
            'appmsg_type': '9',
        }
        with self._build_auth_session(account) as session:
            try:
                response = session.post(
                    'https://mp.weixin.qq.com/mp/getappmsgext',
                    params=query,
                    data=form,
                    headers={'Referer': article_url or 'https://mp.weixin.qq.com/'},
                    timeout=18,
                )
                response.raise_for_status()
                payload = response.json()
            except (requests.RequestException, ValueError):
                raise DownloadError('文章数据请求失败，请检查网络或刷新微信文章后重试。') from None
        stat = payload.get('appmsgstat') if isinstance(payload, dict) else None
        if not isinstance(stat, dict):
            raise DownloadError('微信会话已过期或未返回文章数据，请在微信中重新打开该公众号文章后重试。')
        read_num = int(stat.get('read_num') or stat.get('real_read_num') or 0)
        stats = {
            'read_num': read_num,
            'old_like_num': int(stat.get('old_like_num') or 0),
            'like_num': int(stat.get('like_num') or 0),
            'share_num': int(stat.get('share_num') or 0),
            'collect_num': int(stat.get('collect_num') or 0),
        }
        if 'comment_count' in payload and payload.get('comment_count') is not None:
            stats['comment_count'] = int(payload['comment_count'])
        return stats

    @staticmethod
    def _parse_comment_items(raw_list):
        parsed = []
        for raw in raw_list or []:
            if not isinstance(raw, dict):
                continue
            cid = str(raw.get('content_id') or '').strip()
            if not cid:
                cid = f"{raw.get('nick_name', '')}:{raw.get('content', '')}"
            ip_obj = raw.get('ip_wording') or {}
            ip_text = ''
            if isinstance(ip_obj, dict):
                ip_text = str(ip_obj.get('province_name') or ip_obj.get('country_name') or '').strip()
            replies = []
            reply_list = ((raw.get('reply_new') or {}).get('reply_list') or []) if isinstance(raw.get('reply_new'), dict) else []
            for rep in reply_list:
                if not isinstance(rep, dict) or not str(rep.get('content') or '').strip():
                    continue
                replies.append({
                    'content': str(rep.get('content') or ''),
                    'create_time': int(rep.get('create_time') or 0),
                    'like_num': int(rep.get('reply_like_num') or rep.get('like_num') or 0),
                    'is_from_author': rep.get('is_from') == 1 or not str(rep.get('nick_name') or '').strip(),
                    'nick_name': str(rep.get('nick_name') or ''),
                })
            parsed.append({
                'content_id': cid,
                'nick_name': str(raw.get('nick_name') or '匿名用户'),
                'content': str(raw.get('content') or ''),
                'create_time': int(raw.get('create_time') or 0),
                'like_num': int(raw.get('like_num') or 0),
                'is_top': bool(raw.get('is_top')),
                'ip_wording': ip_text,
                'replies': replies,
            })
        return parsed

    def fetch_article_comments(self, biz, comment_id, article_url, mid='', idx='1', max_pages=30):
        """双通道获取精选留言（含点赞数与回复）：主动分页拉取并与被动截获缓存合并。"""
        comment_id = str(comment_id or '').strip()
        if not comment_id or comment_id == '0':
            return {'enabled': False, 'total': 0, 'comments': []}
        cached = self.cached_extras(biz=biz, comment_id=comment_id)
        merged = {}
        order = []
        total = int(cached.get('comment_total') or 0)
        for item in cached.get('comments') or []:
            cid = str(item.get('content_id') or '')
            if cid and cid not in merged:
                order.append(cid)
            if cid:
                merged[cid] = item

        account = self._credentials(biz) if biz else {}
        if not account or not (account.get('uin') and account.get('key')):
            if order:
                return {'enabled': True, 'total': max(total, len(order)), 'comments': [merged[i] for i in order]}
            raise DownloadError('缺少该公众号的微信会话，无法下载留言；请先连接微信并在微信中打开该文章（或该公众号任意文章）后重试。')

        offset = 0
        limit = 100
        buffer_token = ''
        active_ok = False
        seen_active = set()
        with self._build_auth_session(account) as session:
            for page in range(max_pages):
                if self.close_event.is_set():
                    break
                params = {
                    'action': 'getcomment',
                    '__biz': biz,
                    'appmsgid': str(mid or ''),
                    'idx': str(idx or '1'),
                    'comment_id': comment_id,
                    'offset': offset,
                    'limit': limit,
                    'f': 'json',
                    'uin': account['uin'],
                    'key': account['key'],
                    'wxtoken': '777',
                    'x5': '0',
                    'scene': '0',
                }
                if account.get('pass_ticket'):
                    params['pass_ticket'] = account['pass_ticket']
                if account.get('appmsg_token'):
                    params['appmsg_token'] = account['appmsg_token']
                if buffer_token:
                    params['buffer'] = buffer_token
                try:
                    response = session.get(
                        'https://mp.weixin.qq.com/mp/appmsg_comment',
                        params=params,
                        headers={'Referer': article_url or 'https://mp.weixin.qq.com/'},
                        timeout=18,
                    )
                    response.raise_for_status()
                    payload = response.json()
                except (requests.RequestException, ValueError):
                    break
                if not isinstance(payload, dict) or (payload.get('base_resp') or {}).get('ret', -1) != 0:
                    break
                active_ok = True
                total = max(total, int(payload.get('elected_comment_total_cnt') or 0))
                rows = self._parse_comment_items(payload.get('elected_comment'))
                added_active = 0
                for item in rows:
                    cid = item['content_id']
                    if cid not in seen_active:
                        seen_active.add(cid)
                        added_active += 1
                    if cid not in merged:
                        order.append(cid)
                    merged[cid] = item
                next_buffer = str(payload.get('buffer') or '')
                continue_flag = payload.get('continue_flag')
                has_more_signal = bool(continue_flag) or (bool(next_buffer) and next_buffer != buffer_token)
                if (
                    continue_flag is False
                    or continue_flag == 0
                    or not rows
                    or added_active == 0
                    or (total and len(order) >= total)
                    or (not has_more_signal and len(rows) < limit)
                ):
                    break
                offset += len(rows)
                buffer_token = next_buffer
                if self.close_event.wait(1.5):
                    break

        if not active_ok and not order:
            raise DownloadError('留言获取失败，可能是微信会话已过期；请在微信中重新打开该文章后重试。')
        return {'enabled': True, 'total': max(total, len(order)), 'comments': [merged[i] for i in order]}

    def authenticate(self, client, biz, url):
        account = self._credentials(biz)
        if not account:
            return url
        parsed = urlsplit(url)
        if parsed.hostname != 'mp.weixin.qq.com':
            return url
        q = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        for key in ('uin', 'key', 'pass_ticket', 'appmsg_token'):
            if account.get(key):
                q[key] = account[key]
        try:
            cookies = SimpleCookie()
            cookies.load(account.get('cookie') or '')
            for name, morsel in cookies.items():
                client.session.cookies.set(name, morsel.value, domain='mp.weixin.qq.com', secure=True)
        except Exception:
            pass
        return urlunsplit(parsed._replace(query=urlencode(q)))

    def _credentials(self, biz):
        # The public API deliberately omits credentials. Read only our own
        # engine's private session file, never another app's or a chat database.
        try:
            values = json.loads((self.data / 'mp.json').read_text(encoding='utf-8'))
            if isinstance(values, dict):
                return values.get(biz) or {}
        except (OSError, ValueError):
            pass
        return {}

    def close(self):
        self.close_event.set()
        with self.lifecycle, self._network_lock():
            self._stop_process()
        self.session.close()
