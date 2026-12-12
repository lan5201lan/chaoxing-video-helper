@echo off
title 学习通刷课 - 一键启动
color 0A
cd /d "%~dp0"

echo ==============================================
echo        学习通刷课脚本 - 一键启动
echo ==============================================
echo.

rem ---- 找 Python：必须是装好 cv2 和 rapidocr 的那一个 ----
rem PATH 里的 python 可能是商店占位程序，所以按已知路径逐个找
set "PY="
if exist "%LOCALAPPDATA%\Pythonin\python.exe" set "PY=%LOCALAPPDATA%\Pythonin\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe" set "PY=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
if not defined PY if exist "%~dp0python_path.txt" set /p PY=<"%~dp0python_path.txt"

if not defined PY goto :nopython

"%PY%" -c "import cv2, rapidocr_onnxruntime" >nul 2>&1
if errorlevel 1 goto :nodeps

echo [1/2] Python 就绪
echo.

:check_device
echo [2/2] 检查手机连接...
"%PY%" -c "import adb_utils,sys;sys.exit(0 if adb_utils.get_devices() else 1)" >nul 2>&1
if errorlevel 1 (
    echo.
    echo ==============================================
    echo   [警告] 没检测到手机
    echo ==============================================
    echo   1. 数据线插好了吗（要能传文件的那种线）
    echo   2. 手机开了 USB 调试、并点了允许吗
    echo   3. 手机上的学习通停在【章节列表页】吗
    echo.
    echo   弄好后按任意键重新检测；按 Ctrl+C 退出。
    pause >nul
    echo.
    goto :check_device
)

echo.
echo 脚本运行期间请不要碰手机、不要拔数据线。
echo 要停止：关闭本窗口，或按 Ctrl+C。
echo ==============================================
echo.

rem Python 输出是 UTF-8，这里切一下控制台代码页，中文日志才不会乱码
chcp 65001 >nul
"%PY%" -u main.py
chcp 936 >nul

echo.
echo ==============================================
echo   脚本已停止
echo ==============================================
pause
exit /b 0

:nopython
echo [错误] 找不到 Python。
echo        请在本目录新建 python_path.txt，里面写一行 python.exe 的完整路径。
pause
exit /b 1

:nodeps
echo [错误] 这个 Python 缺少依赖：
echo        %PY%
echo.
echo 解决方法：执行
echo        "%PY%" -m pip install rapidocr_onnxruntime opencv-python numpy
pause
exit /b 1
