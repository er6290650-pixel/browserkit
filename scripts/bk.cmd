@echo off
chcp 65001 >nul
pushd "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
set PYTHONWARNINGS=ignore
if not defined BK_IDLE_TTL set BK_IDLE_TTL=1800
".venv\Scripts\python.exe" -W ignore -m browserkit %*
popd
