@echo off
setlocal DisableDelayedExpansion

rem Resolve paths from this BAT file, not from the current working directory.
set "PROJECT_DIR=%~dp0"
set "PYTHON=%PROJECT_DIR%..\ComfyUI_windows_portable2\python_embeded\python.exe"
set "SCRIPT=%PROJECT_DIR%comfyui_queue_runner.py"

if not exist "%PYTHON%" goto :python_not_found
if not exist "%SCRIPT%" goto :script_not_found

rem Make relative workflow arguments resolve from the project root.
pushd "%PROJECT_DIR%" >nul
if errorlevel 1 goto :project_dir_error

:run
"%PYTHON%" "%SCRIPT%" %*
set "RUNNER_EXIT_CODE=%ERRORLEVEL%"
popd

if "%RUNNER_EXIT_CODE%"=="130" goto :stopped
if "%RUNNER_EXIT_CODE%"=="0" goto :success

echo.
echo [ERROR] Runner exited with code %RUNNER_EXIT_CODE%.
set "FINAL_EXIT_CODE=%RUNNER_EXIT_CODE%"
goto :pause_exit

:stopped
echo.
echo Runner stopped by user.
set "FINAL_EXIT_CODE=0"
goto :pause_exit

:success
echo.
echo Runner completed.
set "FINAL_EXIT_CODE=0"
goto :pause_exit

:python_not_found
echo [ERROR] Python executable was not found:
echo "%PYTHON%"
echo.
echo Expected layout:
echo Parent folder
echo   ComfyUI_windows_portable2\python_embeded\python.exe
echo   ComfyUI-Queue-Runner\run.bat
set "FINAL_EXIT_CODE=1"
goto :pause_exit

:script_not_found
echo [ERROR] Python script was not found:
echo "%SCRIPT%"
set "FINAL_EXIT_CODE=1"
goto :pause_exit

:project_dir_error
echo [ERROR] Could not enter project directory:
echo "%PROJECT_DIR%"
set "FINAL_EXIT_CODE=1"

:pause_exit
echo.
pause
goto :run
exit /b %FINAL_EXIT_CODE%
