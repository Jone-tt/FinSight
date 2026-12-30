@echo off
setlocal
cd /d "%~dp0frontend"
call pnpm.cmd install --frozen-lockfile || goto :error
call pnpm.cmd run build || goto :error
cd /d "%~dp0backend"
echo FinSight - http://127.0.0.1:8787
uv run --frozen python -m app || goto :error
exit /b 0

:error
echo Startup failed. Check the messages above.
pause
exit /b 1
