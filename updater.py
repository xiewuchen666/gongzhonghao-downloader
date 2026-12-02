"""GitHub Releases 检查更新与 macOS / Windows 应用内自动替换更新模块。"""
from __future__ import annotations

import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import requests

from app_version import (
    APP_NAME,
    APP_VERSION,
    GITHUB_RELEASES_API,
    GITHUB_RELEASES_PAGE,
)

_ALLOWED_DOWNLOAD_HOSTS = (
    'github.com',
    'objects.githubusercontent.com',
    'release-assets.githubusercontent.com',
)


class UpdateError(Exception):
    """检查更新或安装更新过程中可向用户展示的明确错误。"""


@dataclass(frozen=True)
class ReleaseInfo:
    current_version: str
    latest_version: str
    tag_name: str
    title: str
    notes: str
    published_at: str
    html_url: str
    has_update: bool
    asset_name: str = ''
    asset_url: str = ''
    asset_size: int = 0


def parse_version(raw: str) -> tuple[int, ...]:
    """将 'v2.6.0' / '2.6' 等版本号解析为可比较的整数元组。"""
    cleaned = str(raw or '').strip()
    if cleaned.lower().startswith('v'):
        cleaned = cleaned[1:]
    # 忽略 -beta.1 / +build 等后缀，优先提取主版本号数字段
    core = re.split(r'[-+]', cleaned, maxsplit=1)[0]
    parts = [int(seg) for seg in re.findall(r'\d+', core)]
    return tuple(parts) if parts else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """判断 latest 是否严格高于 current。"""
    lv = parse_version(latest)
    cv = parse_version(current)
    width = max(len(lv), len(cv))
    lv_padded = lv + (0,) * (width - len(lv))
    cv_padded = cv + (0,) * (width - len(cv))
    return lv_padded > cv_padded


def _is_local_wechat_proxy(proxy_url: str) -> bool:
    text = str(proxy_url or '').strip().lower()
    return any(marker in text for marker in ('127.0.0.1:2233', 'localhost:2233', '127.0.0.1:2232', 'localhost:2232'))


def _system_uses_wechat_proxy() -> bool:
    try:
        proxies = urllib.request.getproxies()
    except Exception:
        return False
    return any(_is_local_wechat_proxy(val) for val in proxies.values())


def _create_session(trust_env: bool) -> requests.Session:
    session = requests.Session()
    session.trust_env = trust_env
    session.headers.update(
        {
            'Accept': 'application/vnd.github+json',
            'User-Agent': f'gongzhonghao-downloader/{APP_VERSION}',
        }
    )
    return session


def _get_with_proxy_fallback(url: str, *, timeout: int = 15, stream: bool = False) -> tuple[requests.Session, requests.Response]:
    """优先沿用用户正常代理访问 GitHub；若正处于本机微信代理或代理报错则自动直连重试。"""
    prefer_env = not _system_uses_wechat_proxy()
    attempts = [prefer_env, False] if prefer_env else [False]
    last_exc: Optional[Exception] = None
    for trust_env in attempts:
        session = _create_session(trust_env=trust_env)
        try:
            response = session.get(url, timeout=timeout, stream=stream, allow_redirects=True)
            return session, response
        except (requests.exceptions.ProxyError, requests.exceptions.SSLError, requests.exceptions.ConnectionError) as exc:
            session.close()
            last_exc = exc
            continue
        except Exception:
            session.close()
            raise
    assert last_exc is not None
    raise last_exc


def _is_trusted_download_url(url: str) -> bool:
    parsed = urlparse(str(url or '').strip())
    if parsed.scheme != 'https':
        return False
    host = (parsed.hostname or '').lower()
    return any(host == allowed or host.endswith('.' + allowed) for allowed in _ALLOWED_DOWNLOAD_HOSTS)


def select_release_asset(
    assets: list[dict],
    platform_name: Optional[str] = None,
    machine: Optional[str] = None,
) -> Optional[dict]:
    """按当前系统与架构选择最适合应用内更新的发布压缩包。"""
    plat = (platform_name or sys.platform).lower()
    arch = (machine or platform.machine() or '').lower()
    valid = [
        item for item in (assets or [])
        if isinstance(item, dict)
        and item.get('name')
        and _is_trusted_download_url(item.get('browser_download_url', ''))
    ]

    if plat == 'darwin':
        is_arm = any(token in arch for token in ('arm64', 'aarch64'))
        arch_tokens = ('arm64', 'aarch64', 'apple-silicon') if is_arm else ('x64', 'x86_64', 'intel')
        opposite_tokens = ('x64', 'x86_64', 'intel') if is_arm else ('arm64', 'aarch64', 'apple-silicon')

        def _arch_compatible(name: str) -> bool:
            low = name.lower()
            if any(tok in low for tok in ('universal', 'universal2')):
                return True
            return not any(tok in low for tok in opposite_tokens)

        mac_zips = [
            item for item in valid
            if item['name'].lower().endswith('.zip')
            and any(k in item['name'].lower() for k in ('mac', 'darwin', 'osx'))
            and _arch_compatible(item['name'])
        ]
        for item in mac_zips:
            if any(tok in item['name'].lower() for tok in arch_tokens):
                return item
        if mac_zips:
            return mac_zips[0]
        mac_dmgs = [
            item for item in valid
            if item['name'].lower().endswith('.dmg')
            and any(k in item['name'].lower() for k in ('mac', 'darwin', 'osx'))
            and _arch_compatible(item['name'])
        ]
        if mac_dmgs:
            return mac_dmgs[0]
        return None

    if plat == 'win32':
        win_zips = [
            item for item in valid
            if item['name'].lower().endswith('.zip')
            and any(k in item['name'].lower() for k in ('win', 'windows'))
        ]
        for item in win_zips:
            if any(tok in item['name'].lower() for tok in ('x64', 'amd64', 'win64')):
                return item
        if win_zips:
            return win_zips[0]
        return None

    return None


def check_for_updates(
    current_version: str = APP_VERSION,
    api_url: str = GITHUB_RELEASES_API,
    timeout: int = 15,
    platform_name: Optional[str] = None,
    machine: Optional[str] = None,
) -> ReleaseInfo:
    """查询 GitHub 最新 Release 并判断是否需要更新。"""
    session = None
    try:
        session, response = _get_with_proxy_fallback(api_url, timeout=timeout)
        if response.status_code == 404:
            raise UpdateError('GitHub 仓库尚未发布任何正式版本，请稍后再试。')
        if response.status_code == 403:
            raise UpdateError('GitHub 接口请求频率受限，请稍后再试或直接前往发布页查看。')
        response.raise_for_status()
        payload = response.json()
    except UpdateError:
        raise
    except requests.exceptions.Timeout as exc:
        raise UpdateError('连接 GitHub 超时，请检查网络连接或代理设置后重试。') from exc
    except requests.RequestException as exc:
        raise UpdateError(f'无法连接 GitHub 检查更新：{exc}') from exc
    except ValueError as exc:
        raise UpdateError('GitHub 返回的版本信息格式异常，请稍后重试。') from exc
    finally:
        if session is not None:
            session.close()

    tag_name = str(payload.get('tag_name') or '').strip()
    if not tag_name:
        raise UpdateError('未读取到最新版本号，请前往 GitHub Releases 查看。')
    latest_version = tag_name[1:] if tag_name.lower().startswith('v') else tag_name
    asset = select_release_asset(
        payload.get('assets') or [],
        platform_name=platform_name,
        machine=machine,
    )
    return ReleaseInfo(
        current_version=current_version,
        latest_version=latest_version,
        tag_name=tag_name,
        title=str(payload.get('name') or tag_name).strip(),
        notes=str(payload.get('body') or '').strip(),
        published_at=str(payload.get('published_at') or '').strip(),
        html_url=str(payload.get('html_url') or GITHUB_RELEASES_PAGE).strip(),
        has_update=is_newer_version(latest_version, current_version),
        asset_name=str(asset.get('name') or '') if asset else '',
        asset_url=str(asset.get('browser_download_url') or '') if asset else '',
        asset_size=int(asset.get('size') or 0) if asset else 0,
    )


def _is_dir_writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f'.wx_update_probe_{os.getpid()}'
        probe.write_text('ok', encoding='utf-8')
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def detect_install_target(
    platform_name: Optional[str] = None,
    frozen: Optional[bool] = None,
    executable: Optional[str] = None,
) -> tuple[bool, str, Optional[Path]]:
    """
    判断当前运行环境是否支持应用内自动替换安装。
    返回 (可自动更新, 不可自动更新时的提示, 安装目标路径)。
    """
    plat = (platform_name or sys.platform).lower()
    is_frozen = bool(getattr(sys, 'frozen', False)) if frozen is None else bool(frozen)
    exe_path = Path(executable or sys.executable).resolve()

    if not is_frozen:
        return (
            False,
            '当前以源码方式运行，不支持覆盖安装包；可直接前往发布页下载安装包，或在项目目录执行 git pull 更新。',
            None,
        )

    if plat == 'darwin':
        app_bundle = next((p for p in exe_path.parents if p.suffix == '.app'), None)
        if app_bundle is None or not (app_bundle / 'Contents' / 'MacOS').is_dir():
            return False, '未定位到当前 .app 应用包路径，请手动前往发布页下载更新。', None
        if str(app_bundle).startswith('/Volumes/'):
            return False, '当前应用正在只读磁盘镜像（DMG）中运行，请先拖入「应用程序」文件夹后再使用应用内更新。', None
        if not _is_dir_writable(app_bundle.parent):
            return False, f'当前应用所在目录（{app_bundle.parent}）没有写入权限，请手动下载新版覆盖。', None
        return True, '', app_bundle

    if plat == 'win32':
        install_dir = exe_path.parent
        if not _is_dir_writable(install_dir):
            return False, f'当前程序目录（{install_dir}）没有写入权限，请手动下载新版压缩包覆盖。', None
        return True, '', install_dir

    return False, '当前系统暂不支持应用内自动安装，请前往发布页手动下载。', None


def download_release_asset(
    release: ReleaseInfo,
    dest_dir: Path,
    progress_callback: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: int = 30,
) -> Path:
    """流式下载 Release 更新包，并回调已下载字节数与总字节数。"""
    if not release.asset_url or not _is_trusted_download_url(release.asset_url):
        raise UpdateError('未找到适用于当前系统的可信更新包下载地址，请前往发布页手动下载。')

    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(release.asset_name or 'update.zip').name
    target = dest_dir / safe_name
    part = dest_dir / (safe_name + '.part')

    session = None
    try:
        session, response = _get_with_proxy_fallback(release.asset_url, timeout=timeout, stream=True)
        response.raise_for_status()
        header_len = int(response.headers.get('Content-Length') or 0)
        total = header_len or int(release.asset_size or 0)
        downloaded = 0
        with part.open('wb') as stream:
            for chunk in response.iter_content(chunk_size=65536):
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateError('已取消下载更新。')
                if not chunk:
                    continue
                stream.write(chunk)
                downloaded += len(chunk)
                if progress_callback is not None:
                    progress_callback(downloaded, total)
        if downloaded <= 0:
            raise UpdateError('下载的更新包为空，请稍后重试。')
        if release.asset_size > 0 and downloaded != release.asset_size:
            raise UpdateError('更新包下载不完整，请检查网络后重试。')
        part.replace(target)
        return target
    except UpdateError:
        part.unlink(missing_ok=True)
        raise
    except requests.RequestException as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f'下载更新包失败：{exc}') from exc
    finally:
        if session is not None:
            session.close()


def _safe_extract_zip(archive_path: Path, extract_dir: Path) -> None:
    """安全解压 ZIP（防止路径穿越）。"""
    extract_root = extract_dir.resolve()
    with zipfile.ZipFile(archive_path, 'r') as zf:
        for member in zf.infolist():
            member_path = (extract_root / member.filename).resolve()
            if extract_root != member_path and extract_root not in member_path.parents:
                raise UpdateError('更新压缩包包含非法路径，已中止安装。')
        zf.extractall(extract_root)


def _find_extracted_macos_app(extract_dir: Path) -> Path:
    candidates = sorted(
        (p for p in extract_dir.rglob('*.app') if (p / 'Contents' / 'MacOS').is_dir()),
        key=lambda p: (0 if p.name == f'{APP_NAME}.app' else 1, len(p.parts)),
    )
    if not candidates:
        raise UpdateError('更新包中未找到有效的 .app 应用包。')
    return candidates[0]


def _find_extracted_windows_dir(extract_dir: Path, exe_name: str = f'{APP_NAME}.exe') -> Path:
    direct = extract_dir / exe_name
    if direct.is_file():
        return extract_dir
    for candidate in sorted(extract_dir.rglob(exe_name), key=lambda p: len(p.parts)):
        if candidate.is_file():
            return candidate.parent
    # 兜底查找任意顶层包含 .exe 的目录
    for candidate in sorted(extract_dir.rglob('*.exe'), key=lambda p: len(p.parts)):
        if candidate.is_file() and 'wechat_engine' not in str(candidate).lower():
            return candidate.parent
    raise UpdateError('更新包中未找到有效的 Windows 主程序文件。')


def stage_and_launch_update(
    archive_path: Path,
    target_path: Path,
    *,
    pid: Optional[int] = None,
    platform_name: Optional[str] = None,
) -> Path:
    """
    解压更新包并启动独立更新脚本：等待主程序退出 -> 替换旧版本 -> 重新启动新版本。
    返回启动的更新脚本路径。
    """
    plat = (platform_name or sys.platform).lower()
    archive_path = Path(archive_path).resolve()
    target_path = Path(target_path).resolve()
    current_pid = int(pid if pid is not None else os.getpid())

    if not archive_path.is_file():
        raise UpdateError('未找到已下载的更新包文件。')
    if archive_path.suffix.lower() != '.zip':
        raise UpdateError('当前更新包不是 ZIP 压缩包，无法自动替换，请手动打开安装。')

    staging_root = Path(tempfile.mkdtemp(prefix='wx_downloader_update_'))
    extract_dir = staging_root / 'extracted'
    extract_dir.mkdir(parents=True, exist_ok=True)

    if plat == 'darwin':
        try:
            result = subprocess.run(
                ['/usr/bin/ditto', '-xk', str(archive_path), str(extract_dir)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if result.returncode != 0:
                raise UpdateError(f'解压 macOS 更新包失败：{result.stderr.strip() or "请重试"}')
            new_app = _find_extracted_macos_app(extract_dir)
            subprocess.run(['/usr/bin/xattr', '-cr', str(new_app)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            shutil.rmtree(staging_root, ignore_errors=True)
            raise

        backup_path = target_path.with_name(f'{target_path.name}.old.{current_pid}')
        script_path = staging_root / 'apply_update.sh'
        script_body = f"""#!/bin/bash
set -e
PID={current_pid}
TARGET={shlex.quote(str(target_path))}
SOURCE={shlex.quote(str(new_app))}
BACKUP={shlex.quote(str(backup_path))}
STAGING={shlex.quote(str(staging_root))}
ARCHIVE={shlex.quote(str(archive_path))}
ARCHIVE_DIR={shlex.quote(str(archive_path.parent))}

EXITED=0
for _ in $(seq 1 400); do
  if ! kill -0 "$PID" 2>/dev/null; then
    EXITED=1
    break
  fi
  sleep 0.3
done
if [ "$EXITED" -ne 1 ]; then
  rm -rf "$STAGING" 2>/dev/null || true
  exit 1
fi
sleep 0.5

rm -rf "$BACKUP"
if [ -e "$TARGET" ]; then
  mv "$TARGET" "$BACKUP"
fi

if mv "$SOURCE" "$TARGET"; then
  rm -rf "$BACKUP"
  /usr/bin/xattr -cr "$TARGET" 2>/dev/null || true
  open -n "$TARGET"
else
  if [ -e "$BACKUP" ] && [ ! -e "$TARGET" ]; then
    mv "$BACKUP" "$TARGET"
  fi
  exit 1
fi

rm -f "$ARCHIVE" 2>/dev/null || true
rmdir "$ARCHIVE_DIR" 2>/dev/null || true
rm -rf "$STAGING" 2>/dev/null || true
"""
        script_path.write_text(script_body, encoding='utf-8')
        os.chmod(script_path, 0o700)
        subprocess.Popen(
            ['/bin/bash', str(script_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return script_path

    if plat == 'win32':
        try:
            _safe_extract_zip(archive_path, extract_dir)
            exe_name = Path(sys.executable).name if getattr(sys, 'frozen', False) else f'{APP_NAME}.exe'
            source_dir = _find_extracted_windows_dir(extract_dir, exe_name=exe_name)
        except Exception as exc:
            shutil.rmtree(staging_root, ignore_errors=True)
            if isinstance(exc, UpdateError):
                raise
            raise UpdateError(f'解压 Windows 更新包失败：{exc}') from exc

        launch_exe = target_path / exe_name

        def _ps_quote(value: str) -> str:
            return "'" + value.replace("'", "''") + "'"

        script_path = staging_root / 'apply_update.ps1'
        script_body = f"""$ErrorActionPreference = 'Stop'
$AppPid = {current_pid}
$SourceDir = {_ps_quote(str(source_dir))}
$TargetDir = {_ps_quote(str(target_path))}
$LaunchExe = {_ps_quote(str(launch_exe))}
$StagingDir = {_ps_quote(str(staging_root))}
$ArchivePath = {_ps_quote(str(archive_path))}
$ArchiveDir = {_ps_quote(str(archive_path.parent))}

$Exited = $false
for ($i = 0; $i -lt 400; $i++) {{
    if (-not (Get-Process -Id $AppPid -ErrorAction SilentlyContinue)) {{
        $Exited = $true
        break
    }}
    Start-Sleep -Milliseconds 300
}}
if (-not $Exited) {{
    Remove-Item -LiteralPath $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}}
Start-Sleep -Milliseconds 800

# 使用 /E 仅覆盖和新增更新包文件，严禁使用 /MIR 避免误删用户放在同目录的其他个人文件或下载目录
& robocopy $SourceDir $TargetDir /E /R:5 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
$rc = $LASTEXITCODE
if ($rc -ge 8) {{
    exit $rc
}}

if (Test-Path $LaunchExe) {{
    Start-Process -FilePath $LaunchExe -WorkingDirectory $TargetDir
}}

Remove-Item -LiteralPath $ArchivePath -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $ArchiveDir -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
"""
        # UTF-8 BOM 确保 Windows PowerShell 5.1 正确识别中文路径
        script_path.write_text(script_body, encoding='utf-8-sig')
        creationflags = (
            getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
            | getattr(subprocess, 'DETACHED_PROCESS', 0)
            | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        )
        subprocess.Popen(
            [
                'powershell.exe',
                '-NoProfile',
                '-ExecutionPolicy',
                'Bypass',
                '-WindowStyle',
                'Hidden',
                '-File',
                str(script_path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        return script_path

    shutil.rmtree(staging_root, ignore_errors=True)
    raise UpdateError('当前系统暂不支持应用内自动安装。')
