@echo off
title Ollama Agent
echo Starting Ollama Agent...
echo.

:: Check if Python is available
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python is not found in your PATH.
    echo.
    echo Install from: https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during install.
    echo.
    echo After installing, restart this script.
    pause
    exit /b 1
)

:: Check if Ollama is installed
where ollama >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Ollama is not installed.
    echo   Install from: https://ollama.com/download/windows
    pause
    exit /b 1
)

:: Check if Ollama is running
echo [*] Checking if Ollama is running...
ollama list >nul 2>&1
if %errorlevel% neq 0 (
    echo [*] Ollama is not running. Starting Ollama in the background...
    start /B "" "ollama" serve >nul 2>&1

    echo [*] Waiting for Ollama to be ready...
    setlocal enabledelayedexpansion
    set RETRIES=0
    :WAIT_OLLAMA
    timeout /t 2 /nobreak >nul
    ollama list >nul 2>&1
    if !errorlevel! neq 0 (
        set /a RETRIES+=1
        if !RETRIES! lss 15 (
            goto WAIT_OLLAMA
        ) else (
            echo [ERROR] Ollama did not start within 30 seconds.
            echo   Check if another process is using port 11434.
            endlocal
            pause
            exit /b 1
        )
    )
    endlocal
    echo [*] Ollama is now running!
) else (
    echo [*] Ollama is running.
)
echo.

:: Run the Python agent
python "%~dp0agent.py" %*
set EXIT_CODE=%errorlevel%

if %EXIT_CODE% neq 0 (
    echo.
    echo ===============================================
    echo Agent exited with code: %EXIT_CODE%
    echo.
    echo Possible causes:
    echo   - Ollama may not have finished starting yet
    echo   - No models are pulled: try 'ollama pull llama3'
    echo   - Python script encountered an error
    echo ===============================================
    pause
)

exit /b %EXIT_CODE%
