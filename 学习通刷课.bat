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
rem     原则：优先选「依赖已经装好」的那个；都没有就退回第一个
rem     能跑的（再去自动装依赖）。
rem     版本按 3.14 / 3.13 / 3.12 / 3.11 / 3.10 顺序探测，
rem     不让 py -3 先抓到 onnxruntime 还不支持的 3.15+
rem ============================================================
set "PY="
set "PY_FIRST="

:find_python
if exist "%~dp0python_path.txt" (
    set /p "PYCFG="<"%~dp0python_path.txt"
    if defined PYCFG set "PYCFG=!PYCFG:"=!"
    if defined PYCFG call :consider "!PYCFG!"
)

call :consider "%~dp0python\python.exe"
call :consider "%~dp0python3\python.exe"

for %%V in (3.14 3.13 3.12 3.11 3.10) do if not defined PY (
    for /f "delims=" %%i in ('py -%%V -c "import sys;print(sys.executable)" 2^>nul') do if not defined PY call :consider "%%i"
)
if not defined PY (
    for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do if not defined PY call :consider "%%i"
)
if not defined PY (
    for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY call :consider "%%i"
)

rem 常见安装目录
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python" for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python*") do if not defined PY call :consider "%%~fD\python.exe"
if not defined PY if exist "%ProgramFiles%\Python" for /d %%D in ("%ProgramFiles%\Python*") do if not defined PY call :consider "%%~fD\python.exe"
if not defined PY if exist "C:\" for /d %%D in ("C:\Python*") do if not defined PY call :consider "%%~fD\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Python" for /d %%D in ("%LOCALAPPDATA%\Python\pythoncore-*") do if not defined PY call :consider "%%~fD\python.exe"
if not defined PY call :consider "%LOCALAPPDATA%\Python\bin\python.exe"
if not defined PY call :consider "%USERPROFILE%\anaconda3\python.exe"
if not defined PY call :consider "%USERPROFILE%\miniconda3\python.exe"
if not defined PY call :consider "%LOCALAPPDATA%\anaconda3\python.exe"
if not defined PY call :consider "%LOCALAPPDATA%\miniconda3\python.exe"
if not defined PY call :consider "C:\ProgramData\anaconda3\python.exe"
if not defined PY call :consider "C:\ProgramData\miniconda3\python.exe"

if not defined PY if defined PY_FIRST set "PY=%PY_FIRST%"
if not defined PY goto :no_python

echo [1/3] Python: %PY%

rem ============================================================
rem  2) 依赖（缺了就自动装）
rem ============================================================
echo [2/3] 检查依赖...
"%PY%" -c "import cv2, rapidocr_onnxruntime" >nul 2>&1
if not errorlevel 1 goto :deps_ok

rem 检查 Python 是不是 3.15+（onnxruntime 目前还没有 3.15 的安装包）
"%PY%" -c "import sys;sys.exit(0 if sys.version_info[1] >= 15 else 1)" >nul 2>&1
if not errorlevel 1 goto :newpython

:try_install
echo       缺少依赖，正在自动安装（首次约 1~3 分钟，请耐心等）...
"%PY%" -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 goto :pipfail
"%PY%" -c "import cv2, rapidocr_onnxruntime" >nul 2>&1
if errorlevel 1 goto :pipfail

:deps_ok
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

rem ============================================================
rem  子程序：试一个 Python 候选（路径）
rem    能用（import sys 成功）→ 记到 PY_FIRST；
rem    且依赖齐全（cv2 + rapidocr）→ 直接用 PY 选中。
rem ============================================================
:consider
if defined PY exit /b 0
set "CAND=%~1"
if not defined CAND exit /b 1
if not exist "%CAND%" exit /b 1
"%CAND%" -c "import sys" >nul 2>&1
if errorlevel 1 exit /b 1
if not defined PY_FIRST set "PY_FIRST=%CAND%"
"%CAND%" -c "import cv2, rapidocr_onnxruntime" >nul 2>&1
if not errorlevel 1 set "PY=%CAND%"
exit /b 0

:no_python
echo.
echo [错误] 没有找到 Python（需要 3.10 ~ 3.14 版本）。
echo.
echo 解决办法（二选一）：
echo   1. 安装 Python：https://www.python.org/downloads/windows/
echo      选 3.14 或 3.12 的 Windows installer (64-bit)，
echo      安装时务必勾选 "Add python.exe to PATH"
echo   2. 已经装过但这里找不到的：把 python.exe 的完整路径
echo      写进本目录的 python_path.txt（一行就行）
echo.
echo 装好后再双击本文件，依赖会自动安装。
echo.
pause
exit /b 1

:newpython
if defined TRIED314 goto :newpython_manual
echo.
echo [提示] 当前 Python 版本太新了：视频识别要用的 onnxruntime
echo        还没有这个版本的安装包（目前只支持到 Python 3.14）。
echo        正在自动安装 Python 3.14（需联网，约 1 分钟）...
set "TRIED314=1"
py install 3.14
if errorlevel 1 goto :newpython_manual
set "PY="
set "PY_FIRST="
goto :find_python

:newpython_manual
echo.
echo [错误] 自动安装 Python 3.14 没有成功。
echo 请手动安装：按 Win+R 输入 cmd 回车，在黑窗口里执行下面这行：
echo        py install 3.14
echo 装好后再双击 学习通刷课.bat。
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

:pipfail
echo.
echo [错误] 依赖自动安装失败。
echo 请手动执行（在 cmd 里）：
echo    "%PY%" -m pip install -r "%~dp0requirements.txt"
echo 若提示找不到 onnxruntime 的安装包，多半是 Python 版本太新，
echo 请换装 Python 3.14 或 3.12（安装时勾选 Add python.exe to PATH）。
echo.
pause
exit /b 1
