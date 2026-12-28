$Dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Content "$Dir\handoff.bat" "@echo off`r`nset `"PYTHONPATH=%~dp0.`"`r`npython -m external_chat.handoff %*" -Encoding ASCII
Set-Content "$Dir\slice.bat" "@echo off`r`nset `"PYTHONPATH=%~dp0.`"`r`npython -m external_chat.slice %*" -Encoding ASCII
Set-Content "$Dir\gate.bat" "@echo off`r`nset `"PYTHONPATH=%~dp0.`"`r`nif `"%~1`"==`"`" (start `"`" pythonw -m external_chat.ai_gate) else (python -m external_chat.ai_gate %*)" -Encoding ASCII
Set-Content "$Dir\apply_patch.bat" "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"%~dp0apply_patch.ps1`" %*" -Encoding ASCII
$p = [Environment]::GetEnvironmentVariable("Path", "User")
$parts = ($p -split ";") | Where-Object { $_ -and $_ -notlike "*local-ai-harness*" }
if ($parts -notcontains $Dir) { $parts += $Dir }
[Environment]::SetEnvironmentVariable("Path", ($parts -join ";"), "User")
Write-Host "Installed standalone external-chat to User PATH: $Dir" -ForegroundColor Green
