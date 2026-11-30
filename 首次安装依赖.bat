@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo 正在创建 Python 虚拟环境...
    python -m venv .venv || goto :fail
)

echo 正在安装运行依赖...
".venv\Scripts\python.exe" -m pip install --upgrade pip || goto :fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail

echo.
echo 依赖安装完成，请双击“启动工具.bat”运行。
pause
exit /b 0

:fail
echo.
echo 安装失败，请确认已安装 Python 3.10+ 且网络可用。
pause
exit /b 1
