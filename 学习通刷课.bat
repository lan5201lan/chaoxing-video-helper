@echo off
chcp 936 >nul
setlocal EnableDelayedExpansion
title 学习通刷课
cd /d "%~dp0"

echo ==============================================
echo        学习通刷课脚本 - 一键启动
echo ==============================================
echo.

rem ============================================================
rem  1) 找 Python
rem     顺序：python_path.txt -> 本目录 python\python.exe
rem           -> py 启动器 -> PATH 里的 python -> 常见安装目录
rem ============================================================
set "PY="

if exist "%~dp0python_path.txt" (
    set /p PY=<"%~dp0python_path.txt"
    if defined PY (
        if not exist "!PY!" (
            echo [提示] python_path.txt 里写的路径不存在，忽略它
            set "PY="
        )
    )
)

if not defined PY if exist "%~dp0python\python.exe" set "PY=%~dp0python\python.exe"

if not defined PY (
    for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do (
        if not defined PY set "PY=%%i"
    )
)

if not defined PY (
    for /f "delims=" %%i in ('where python 2^>nul') do (
        if not defined PY (
            "%%i" -c "import sys" >nul 2>&1
            if not errorlevel 1 set "PY=%%i"
        )
    )
)

if not defined PY if exist "%LOCALAPPDATA%\Programs\Python" for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python*") do if not defined PY if exist "%%~fD\python.exe" set "PY=%%~fD\python.exe"
if not defined PY if exist "%ProgramFiles%\Python" for /d %%D in ("%ProgramFiles%\Python*") do if not defined PY if exist "%%~fD\python.exe" set "PY=%%~fD\python.exe"
if not defined PY if exist "C:\" for /d %%D in ("C:\Python*") do if not defined PY if exist "%%~fD\python.exe" set "PY=%%~fD\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Python" for /d %%D in ("%LOCALAPPDATA%\Python\pythoncore-*") do if not defined PY if exist "%%~fD\python.exe" set "PY=%%~fD\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "PY=%LOCALAPPDATA%\Python\bin\python.exe"
rem Anaconda / Miniconda 里的 python 也能用
if not defined PY if exist "%USERPROFILE%\anaconda3\python.exe" set "PY=%USERPROFILE%\anaconda3\python.exe"
if not defined PY if exist "%USERPROFILE%\miniconda3\python.exe" set "PY=%USERPROFILE%\miniconda3\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\anaconda3\python.exe" set "PY=%LOCALAPPDATA%\anaconda3\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\miniconda3\python.exe" set "PY=%LOCALAPPDATA%\miniconda3\python.exe"
if not defined PY if exist "C://ProgramData//anaconda3//python.exe" set "PY=C://ProgramData//anaconda3//python.exe"
if not defined PY if exist "C://ProgramData//miniconda3//python.exe" set "PY=C://ProgramData//miniconda3//python.exe"
rem 绿色版 / scoop / 手动解压的 python 目录：本目录 python\python.exe 已经找过，再找 python3\
if not defined PY if exist "%~dp0python3\python.exe" set "PY=%~dp0python3\python.exe"

if not defined PY goto :no_python

echo [1/3] Python: %PY%
"%PY%" -c "import sys" >nul 2>&1
if errorlevel 1 goto :no_python

rem ============================================================
rem  2) 依赖（缺了就自动装）
rem ============================================================
echo [2/3] 检查依赖...
"%PY%" -c "import cv2, rapidocr_onnxruntime" >nul 2>&1
if errorlevel 1 (
    echo       缺少依赖，正在自动安装（首次约 1~3 分钟，请耐心等）...
    "%PY%" -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo.
        echo [错误] 依赖自动安装失败。请手动执行下面这行再重试：
        echo        "%PY%" -m pip install -r "%~dp0requirements.txt"
        pause
        exit /b 1
    )
    "%PY%" -c "import cv2, rapidocr_onnxruntime" >nul 2>&1
    if errorlevel 1 goto :nodeps
)
echo       依赖就绪

rem ============================================================
rem  3) adb 与手机
rem ============================================================
echo [3/3] 检查 adb 与手机连接...
"%PY%" -c "import sys,os,shutil;sys.path.insert(0,os.getcwd());import config;p=config.ADB_PATH;print(p);sys.exit(0 if (os.path.isfile(p) or shutil.which(p)) else 2)" >nul 2>&1
if errorlevel 2 goto :noadb

:check_device
"%PY%" -c "import sys,os;sys.path.insert(0,os.getcwd());import adb_utils;sys.exit(0 if adb_utils.get_devices() else 1)" >nul 2>&1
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
    ping -n 2 127.0.0.1 >nul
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

:no_python
echo.
echo [错误] 没有找到 Python（需要 3.10 或更高版本）。
echo.
echo 解决办法（二选一）：
echo   1. 安装 Python：https://www.python.org/downloads/windows/
echo      安装时务必勾选 "Add python.exe to PATH"
echo   2. 已经装过但这里找不到的：把 python.exe 的完整路径
echo      写进本目录的 python_path.txt（一行就行）
echo.
echo 装好后再双击本文件，依赖会自动安装。
echo.
pause
exit /b 1

:noadb
echo.
echo [错误] 没有找到 adb.exe（安卓调试工具）。
echo.
echo 解决办法（任选一种）：
echo   1. 把 adb.exe 复制到本文件夹（和 main.py 放一起）
echo   2. 在本文件夹新建 adb_path.txt，里面写 adb.exe 的完整路径
echo   3. 装过模拟器（MuMu、雷电、夜神等）的，adb.exe 一般在模拟器安装目录里
echo   4. 或下载 Android platform-tools 并把它所在目录加入 PATH
echo.
pause
exit /b 1

:nodeps
echo.
echo [错误] 依赖还是装不上。
echo 请手动执行：
echo    "%PY%" -m pip install -r "%~dp0requirements.txt"
echo.
pause
exit /b 1
