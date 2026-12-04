# Build on macOS. PyInstaller packages the current interpreter architecture.
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_data_files

project = Path(SPECPATH)
if str(project) not in sys.path:
    sys.path.insert(0, str(project))
from app_version import APP_VERSION, BUILD_NUMBER

a = Analysis(
    [str(project / 'app.py')],
    pathex=[str(project)],
    binaries=[
        (str(project / 'vendor/wechat_engine/mp_article_batch_downloader'), 'vendor/wechat_engine'),
        (str(project / 'assets/trust_certificate'), 'assets'),
    ],
    datas=collect_data_files('customtkinter') + [
        (str(project / 'THIRD_PARTY_NOTICES.md'), '.'),
        (str(project / 'vendor/wechat_engine/LICENSE'), 'vendor/wechat_engine'),
    ],
    hiddenimports=['ui_kit', 'app_version', 'updater', 'openpyxl', 'et_xmlfile'],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name='公众号下载助手', debug=False, strip=False, upx=False,
    console=False, argv_emulation=False, target_arch=None,
    codesign_identity=None, entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='公众号下载助手')
app = BUNDLE(
    coll, name='公众号下载助手.app',
    icon=str(project / 'assets' / 'wechat_downloader.icns'),
    bundle_identifier='com.wechatdownloader.macos',
    info_plist={
        'CFBundleDisplayName': '公众号下载助手',
        'CFBundleShortVersionString': APP_VERSION,
        'CFBundleVersion': BUILD_NUMBER,
        'NSHighResolutionCapable': True,
        'NSRequiresAquaSystemAppearance': True,
    },
)
