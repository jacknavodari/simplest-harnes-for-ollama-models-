@echo off
:: OHP GUI launcher - opens only the window, no console stays behind.
:: pythonw = Python without a console window; start + exit means this
:: .bat window closes immediately instead of hanging in the background.
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "%~dp0ohp_gui.pyw" %*
) else (
    start "" python "%~dp0ohp_gui.pyw" %*
)
exit /b 0
