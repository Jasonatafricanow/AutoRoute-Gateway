@echo off
REM Inner launcher: starts the long-lived gateway in a NEW console process
REM and exits immediately. This breaks the stdio handle chain:
REM   RecoveryExecutor (Python pipe)
REM   -> restart-model-gateway.bat (cmd.exe)
REM   -> start_inner.bat (cmd.exe, exits fast)
REM   -> gateway python.exe (no inherited pipe, attached to its own console)
REM
REM Without this indirection, the gateway inherits the cmd.exe's stdio
REM handles, and the RecoveryExecutor's subprocess.run(..., capture_output=True)
REM never sees EOF on its pipe.

setlocal
if not defined GATEWAY_ROOT set "GATEWAY_ROOT=%~dp0"
if "%GATEWAY_ROOT:~-1%"=="\" set "GATEWAY_ROOT=%GATEWAY_ROOT:~0,-1%"
set "ROOT=%GATEWAY_ROOT%"
if defined GATEWAY_PYTHON (
    set "PYTHON=%GATEWAY_PYTHON%"
) else (
    set "PYTHON=%ROOT%\.venv\Scripts\python.exe"
)
if defined GATEWAY_CONFIG (
    set "CONFIG=%GATEWAY_CONFIG%"
) else (
    set "CONFIG=%ROOT%\gateway.yaml"
)
if defined GATEWAY_LOG (
    set "LOG=%GATEWAY_LOG%"
) else (
    set "LOG=%ROOT%\gateway.log"
)
cd /d "%ROOT%"
"%PYTHON%" -m tools.run_gateway --config "%CONFIG%" > "%LOG%" 2>&1
