param(
    [string]$Msg = "Apply patch",
    [switch]$AllowWorkflowEdit
)
$ErrorActionPreference = "Stop"
$wfDir = $PSScriptRoot
$callerDir = (Get-Location).Path
$repoName = Split-Path -Leaf $callerDir

if (($callerDir -eq $wfDir) -and -not $AllowWorkflowEdit) {
    $changed = @(git status --porcelain | ForEach-Object { $_.Substring(3).Trim() })
    if ($changed.Count -gt 0) {
        $err = "BLOCKED: Protected external-chat workflow files modified without -AllowWorkflowEdit: $($changed -join ', ')"
        $err | Set-Clipboard
        Write-Host $err -ForegroundColor Red
        exit 1
    }
}

if ((Test-Path (Join-Path $callerDir "pyproject.toml")) -or (Test-Path (Join-Path $callerDir "tests"))) {
    $ErrorActionPreference = "Continue"
    $out = $(ruff check --fix . 2>&1; python -m pytest -q --ignore-glob="tests/test_step_*.py" 2>&1) | Out-String
    $ErrorActionPreference = "Stop"
    if ($LASTEXITCODE -ne 0) {
        $out | Set-Clipboard
        Write-Output $out
        Write-Host "FAILED - error copied to clipboard! Just press Ctrl+V." -ForegroundColor Red
        exit 1
    }
}

$logFile = Join-Path $wfDir "session_log.md"
$ts = Get-Date -Format "yyyy-MM-dd HH:mm"
Add-Content -Path $logFile -Value "- $ts [$repoName]: $Msg" -Encoding UTF8

git add -A
git commit -m $Msg
