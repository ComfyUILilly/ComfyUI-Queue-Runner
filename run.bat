@echo off
setlocal
chcp 65001 >nul

rem Python path is relative to this project folder.
set "PYTHON=%~dp0..\ComfyUI_windows_portable2\python_embeded\python.exe"
set "SCRIPT=%~dp0comfyui_queue_runner.py"

if not exist "%PYTHON%" (
    echo [오류] 지정한 Python을 찾을 수 없습니다.
    echo 경로: "%PYTHON%"
    echo.
    echo ComfyUI-Queue-Runner 폴더와 ComfyUI_windows_portable2 폴더의 위치를 확인하세요.
    pause
    exit /b 1
)

if not exist "%SCRIPT%" (
    echo [오류] Python 스크립트를 찾을 수 없습니다: "%SCRIPT%"
    pause
    exit /b 1
)

"%PYTHON%" "%SCRIPT%" %*
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo 작업이 오류 코드 %EXIT_CODE% 로 종료되었습니다.
) else (
    echo 작업이 완료되었습니다.
)
pause
exit /b %EXIT_CODE%
