@echo off
rem Launch Jarvis: voice + "Hey Jarvis" wake word + the web HUD (opens in your browser).
rem Other options:  Start-Jarvis.cmd --wake --overlay     (voice + floating orb, no web)
rem                 Start-Jarvis.cmd --web --no-voice     (web HUD, typing only)
cd /d "%~dp0"
set HF_HUB_OFFLINE=1
call :now START
if "%~1"=="" (
  ".venv\Scripts\jarvis.exe" --web
) else (
  ".venv\Scripts\jarvis.exe" %*
)
set RC=%errorlevel%
call :now END
set /a RAN=END-START
if %RAN% LSS 0 set /a RAN+=86400
rem Close the window when Jarvis stops. Only a failure right at startup (an error
rem within 30 s, e.g. a bad config) keeps it open so the message can be read;
rem being stopped later (restart, Task Manager, "shut down") just closes it.
if not "%RC%"=="0" if %RAN% LSS 30 (
  echo.
  echo Jarvis stopped with an error during startup ^(exit code %RC%^). See the messages above and jarvis.log.
  pause
)
exit /b %RC%

:now
rem seconds since midnight (handles the 24-hour wrap well enough for a 30 s check)
for /f "tokens=1-3 delims=:.," %%a in ("%time: =0%") do set /a %1=(1%%a-100)*3600+(1%%b-100)*60+(1%%c-100)
exit /b
