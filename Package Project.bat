@echo off
where py >nul 2>&1
if errorlevel 1 (
    python "%~dp0package_project.py"
) else (
    py -3 "%~dp0package_project.py"
)
set "result=%errorlevel%"
pause
exit /b %result%
