"""Independent local-socket watchdog for the connection's proxy snapshot.

The app sends STOP only after it restored its network. EOF without STOP means a
crash. A generation marker and file lock prevent an old guard from restoring a
new connection. Sockets also survive windowed bootloader descriptor rules.
"""
import contextlib
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

if os.name == 'nt':
    import msvcrt
else:
    import fcntl


@contextlib.contextmanager
def exclusive_lock(lock_path, timeout=60.0):
    """跨平台独占文件锁，避免主进程与守护进程并发恢复网络代理。"""
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        with path.open('a+b') as lock:
            if lock.tell() == 0:
                lock.write(b'0')
                lock.flush()
            deadline = time.monotonic() + float(timeout)
            acquired = False
            while True:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            try:
                yield
            finally:
                if acquired:
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        with path.open('a', encoding='utf-8') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield


def _subprocess_kwargs():
    if os.name == 'nt':
        return {'creationflags': subprocess.CREATE_NO_WINDOW}
    return {}


def recover(binary, config, directory, generation):
    directory = Path(directory)
    with exclusive_lock(directory / 'network.lock'):
        try:
            if (directory / 'guard-generation').read_text(encoding='utf-8') != generation:
                return 0
        except OSError:
            return 0
        if not (directory / 'proxy-snapshot.json').exists():
            return 0
        env = dict(os.environ, MP_ARCHIVE_DATA=str(directory), MP_ARTICLE_DOWNLOADER_CONFIG_FILEPATH=str(config))
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
            env.pop(key, None)
        try:
            result = subprocess.run(
                [str(binary), 'desktop-recover', '--config', str(config)],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=25,
                **_subprocess_kwargs(),
            )
            return result.returncode
        except (OSError, subprocess.TimeoutExpired):
            return 1


def _connect_endpoint(endpoint):
    if endpoint.startswith('tcp:'):
        host, port = endpoint[4:].rsplit(':', 1)
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client.settimeout(12)
        client.connect((host, int(port)))
        return client
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(12)
    client.connect(endpoint)
    return client


def run(endpoint, binary, config, directory, generation):
    client = _connect_endpoint(endpoint)
    handshake = b'R' + (generation.encode('ascii') if endpoint.startswith('tcp:') else b'')
    client.sendall(handshake)
    client.settimeout(None)
    normal = False
    while True:
        data = client.recv(32)
        if not data:
            break
        if b'S' in data:
            normal = True
    result = 0 if normal else recover(binary, config, directory, generation)
    try:
        client.sendall(b'D' if result == 0 else b'E')
    except OSError:
        pass
    client.close()
    return result


if __name__ == '__main__':
    raise SystemExit(run(*sys.argv[1:]))
