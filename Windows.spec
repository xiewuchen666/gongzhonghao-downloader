# Build on Windows. PyInstaller packages the current interpreter architecture.
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

project = Path(SPECPATH)
a = Analysis(
    [str(project / 'app.py')],
    pathex=[str(project)],
    binaries=[
        (str(project / 'vendor/wechat_engine/mp_article_batch_downloader.exe'), 'vendor/wechat_engine'),
    ],
    datas=collect_data_files('customtkinter') + [
        (str(project / 'THIRD_PARTY_NOTICES.md'), '.'),
        (str(project / 'vendor/wechat_engine/LICENSE'), 'vendor/wechat_engine'),
        (str(project / 'assets/wechat_downloader.ico'), 'assets'),
    ],
    hiddenimports=['ui_kit', 'app_version', 'updater', 'openpyxl', 'et_xmlfile'],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='公众号下载助手',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(project / 'assets' / 'wechat_downloader.ico'),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='公众号下载助手',
)
