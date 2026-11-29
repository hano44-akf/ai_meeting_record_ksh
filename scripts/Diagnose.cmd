@echo off
setlocal
set "dest=%USERPROFILE%\AI-Meeting-Recorder-diagnostics.json"
start "" /wait "%~dp0AI-Meeting-Recorder.exe" --diagnose "%dest%"
if exist "%dest%" notepad.exe "%dest%"
