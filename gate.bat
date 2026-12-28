@echo off
set "PYTHONPATH=%~dp0."
if "%~1"=="" (start "" pythonw -m external_chat.ai_gate) else (python -m external_chat.ai_gate %*)
