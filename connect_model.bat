@echo off
setlocal
echo Keep this window open while using the remote model.
if exist "F:\python\python.exe" (
    "F:\python\python.exe" "%~dp0server\model_tunnel.py"
) else (
    python "%~dp0server\model_tunnel.py"
)
if errorlevel 1 pause
