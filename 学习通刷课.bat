@echo off
title 学习通刷课
rem 双击入口：转到本文件所在目录，再调用真正的启动脚本
rem 用 %~dp0 而不是写死绝对路径，这样换电脑/clone 到别处都能直接用
cd /d "%~dp0"
call "%~dp0一键启动.bat"
