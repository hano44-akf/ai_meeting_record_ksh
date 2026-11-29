@echo off
setlocal
set "source=%~dp0AI-Meeting-Recorder"
set "target=%LOCALAPPDATA%\Programs\AI-Meeting-Recorder"
if not exist "%source%\AI-Meeting-Recorder.exe" (
    echo Extract all files before running Install.cmd.
    pause
    exit /b 1
)
if exist "%target%\AI-Meeting-Recorder.exe" (
    echo Close AI-Meeting-Recorder before installing the update.
    pause
)
robocopy "%source%" "%target%" /E /R:1 /W:1 /NFL /NDL /NJH /NJS /NC /NS /NP
if errorlevel 8 (
    echo Installation failed. Close the recorder and try again.
    pause
    exit /b 1
)
start "" "%target%\AI-Meeting-Recorder.exe"
