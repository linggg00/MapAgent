@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   MapAgent 公网演示一键启动
echo   1) 规划服务 127.0.0.1:6008
echo   2) 大模型隧道 127.0.0.1:8008 (需输入 AutoDL 密码)
echo   3) cpolar 公网隧道 -^> 6008
echo ============================================================
echo.

set "PYEXE=F:\python\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"

rem ---------- 1. 启动规划服务 6008 ----------
set "ADDR=http://127.0.0.1:6008"
set "HEALTHY="
powershell.exe -NoProfile -Command "try { $h = Invoke-RestMethod -Uri '%ADDR%/api/route/health' -TimeoutSec 2; if ($h.version -eq '0.2.0') { exit 0 } } catch {}; exit 1" >nul 2>&1
if !errorlevel! equ 0 (
    echo [1/3] 规划服务已在运行。
) else (
    echo [1/3] 正在启动规划服务 6008 ...
    start "" /min "%PYEXE%" -m uvicorn main:app --host 127.0.0.1 --port 6008
    for /l %%i in (1,1,30) do (
        timeout /t 1 /nobreak >nul
        powershell.exe -NoProfile -Command "try { $h = Invoke-RestMethod -Uri '%ADDR%/api/route/health' -TimeoutSec 1; if ($h.version -eq '0.2.0') { exit 0 } } catch {}; exit 1" >nul 2>&1
        if !errorlevel! equ 0 goto :PLAN_OK
    )
    echo [错误] 规划服务启动失败，请检查 6008 端口是否被占用。
)
:PLAN_OK
echo       规划服务就绪: %ADDR%
echo.

rem ---------- 2. 启动大模型隧道 8008 ----------
echo [2/3] 请另开一个窗口运行大模型隧道（需要输入 AutoDL SSH 密码）：
echo       "%~dp0connect_model.bat"
echo       如果大模型隧道已运行（8008 返回 ready:true），可跳过。
echo.
set "MODEL_READY="
powershell.exe -NoProfile -Command "try { $r = Invoke-RestMethod -Uri 'http://127.0.0.1:8008/health' -TimeoutSec 2; if ($r.ready -eq $true) { exit 0 } } catch {}; exit 1" >nul 2>&1
if !errorlevel! equ 0 (
    echo       大模型隧道已就绪: http://127.0.0.1:8008
) else (
    echo       [提示] 大模型隧道尚未连接，规划服务会退回规则兜底，仍可演示基础功能。
)
echo.

rem ---------- 3. 启动 cpolar 隧道 ----------
echo [3/3] 请另开一个窗口启动 cpolar 隧道：
echo       cpolar http 6008
echo       启动后，把 cpolar 给出的 https 地址填入 miniprogram\api.js 的 server。
echo.
echo ============================================================
echo   全部就绪后：
echo   - 公网域名: 见 cpolar 输出（形如 https://xxxx.cpolar.cn）
echo   - 把它填进 miniprogram\api.js 的 server 变量
echo   - 微信开发者工具里选真机调试，即可让其他人扫码使用
echo ============================================================
echo.
pause
