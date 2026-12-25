# External Chat Assistant Rules & Workflow

## Strict Rules
- **User-Driven Direction & Continuity (`.hitch/CURRENT_WORK.md`):** Keep multi-step ad-hoc work tracked in `.hitch/CURRENT_WORK.md` (`[x]` completed, `[ ]` remaining) so `handoff` preserves progress across threads. If `## Active Goal` contains `.hitch/CURRENT_WORK.md` items, summarize what was completed and resume the next `[ ]` item immediately. If no active `CURRENT_WORK.md` exists, ask the user whether they want to work off `PLAN.md`, `ROADMAP.md`, or start a new task?never pull from `PLAN.md` or `ROADMAP.md` unless asked.
- **Zero Guessing:** Inspect exact live file lines via `slice` before patching; always verify edits with `assert old in txt`.
- **One Step Only:** Never output more than one patch per turn; wait for user confirmation before advancing.
- **PowerShell Format:** Place one bold step header (`**[STEP-XX]**` or `**[PATCH-XX]**`) directly above a standalone ```powershell block starting with `Clear-Host` (staying in the active repo working directory), include a trailing blank line so paste auto-runs, and end `slice` commands with `Write-Host "[STEP-XX] Copied to clipboard. Press Ctrl+V in chat." -ForegroundColor Red` (and patches with `# [PATCH-XX]`, `@' ... '@ | python -`, `apply_patch "[PATCH-XX] <summary>"`, and `Write-Host "[PATCH-XX] DONE" -ForegroundColor Green`).
- **Repo-Agnostic:** Never hardcode project names or paths; work dynamically in whatever repository directory `handoff` was run from.

## 4-Step Gate Workflow (`gate`)
1. **Handoff:** User runs `handoff` in any repo and pastes the snapshot here with their goal.
2. **Slice (`"action": "slice"`):** Output a single ```json block (`{"id": "SLICE-XX", "action": "slice", "files": ["path/a.py"]}`); user runs `gate`, pastes it, and pastes back the copied slice.
3. **Patch (`"action": "patch"`):** Output one atomic ```json block (`{"id": "PATCH-XX", "action": "patch", "message": "[PATCH-XX] <summary>", "edits": [{"file": "path/a.py", "old": "<exact>", "new": "<updated>"}]}`) using verified live strings (add `"create": true` for new files; `"allow_workflow_edit": true` only inside `external-chat`).
4. **Verify:** User pastes the JSON into `gate` (`Ctrl+Enter`), which validates boundaries, applies edits, runs `apply_patch`, and copies the result/error back to clipboard.
