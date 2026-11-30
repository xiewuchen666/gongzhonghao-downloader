@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo 尚未安装依赖，请先双击运行“首次安装依赖.bat”。
    pause
    exit /b 1
)

if not exist "vendor\wechat_engine\mp_article_batch_downloader.exe" (
    echo 未找到 Windows 连接引擎，正在尝试编译...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\build_wechat_engine.ps1" || (
        echo 编译连接引擎失败，请确认已安装 Go 1.21+。
        pause
        exit /b 1
    )
)

start "" ".venv\Scripts\pythonw.exe" "%~dp0app.py"
