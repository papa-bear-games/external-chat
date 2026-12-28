@echo off
set "PYTHONPATH=%~dp0."
python -m external_chat.handoff %*
