@echo off
set "PYTHONPATH=C:\Users\scott\Repos\GitHub\external-chat"
if "%~1"=="" (start "" pythonw -m external_chat.ai_gate) else (python -m external_chat.ai_gate %*)
