"""Independent local-socket watchdog for the connection's proxy snapshot.

The app sends STOP only after it restored its network. EOF without STOP means a
crash. A generation marker and file lock prevent an old guard from restoring a
new connection. Sockets also survive macOS windowed bootloader descriptor rules.
"""
import fcntl
import os
import socket
import subprocess
import sys
from pathlib import Path


def recover(binary, config, directory, generation):
    directory=Path(directory)
    with (directory/'network.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        try:
            if (directory/'guard-generation').read_text()!=generation:return 0
        except OSError:return 0
        if not (directory/'proxy-snapshot.json').exists():return 0
        env=dict(os.environ,MP_ARCHIVE_DATA=str(directory),MP_ARTICLE_DOWNLOADER_CONFIG_FILEPATH=str(config))
        for key in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy'):
            env.pop(key,None)
        try:
            result=subprocess.run([str(binary),'desktop-recover','--config',str(config)],env=env,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25)
            return result.returncode
        except (OSError,subprocess.TimeoutExpired):return 1


def run(socket_path,binary,config,directory,generation):
    client=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    client.settimeout(12)
    client.connect(socket_path)
    client.sendall(b'R')
    client.settimeout(None)
    normal=False
    while True:
        data=client.recv(32)
        if not data:break
        if b'S' in data:normal=True
    result=0 if normal else recover(binary,config,directory,generation)
    try:client.sendall(b'D' if result==0 else b'E')
    except OSError:pass
    client.close()
    return result


if __name__=='__main__':raise SystemExit(run(*sys.argv[1:]))
