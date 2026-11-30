@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo 正在创建 Python 虚拟环境...
    python -m venv .venv || goto :fail
)

echo 正在安装构建依赖...
".venv\Scripts\python.exe" -m pip install -r requirements-build.txt || goto :fail

echo 正在编译 Windows 连接引擎...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\build_wechat_engine.ps1" || goto :fail

set "PYINSTALLER_CONFIG_DIR=%~dp0build\pyinstaller-cache"
echo 正在打包 Windows 应用...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --distpath dist --workpath build Windows.spec || goto :fail

echo.
echo 打包完成：%CD%\dist\公众号下载助手\公众号下载助手.exe
explorer "%CD%\dist\公众号下载助手"
pause
exit /b 0

:fail
echo.
echo 打包失败，请检查上面的报错信息。
pause
exit /b 1
