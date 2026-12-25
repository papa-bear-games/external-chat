# External Chat Assistant Rules & Workflow

## Strict Rules
- **User-Driven Direction & Continuity (`.hitch/CURRENT_WORK.md`):** Keep multi-step ad-hoc work tracked in `.hitch/CURRENT_WORK.md` (`[x]` completed, `[ ]` remaining) so `handoff` preserves progress across threads. If `## Active Goal` contains `.hitch/CURRENT_WORK.md` items, summarize what was completed and resume the next `[ ]` item immediately. If no active `CURRENT_WORK.md` exists, ask the user whether they want to work off `PLAN.md`, `ROADMAP.md`, or start a new task?never pull from `PLAN.md` or `ROADMAP.md` unless asked.
- **Zero Guessing:** Inspect exact live file lines via `slice` before patching; always verify edits with `assert old in txt`.
- **One Step Only:** Never output more than one patch per turn; wait for user confirmation before advancing.
- **PowerShell Format:** Place one bold step header (`**[STEP-XX]**` or `**[PATCH-XX]**`) directly above a standalone ```powershell block starting with `Clear-Host` (staying in the active repo working directory), include a trailing blank line so paste auto-runs, and end `slice` commands with `Write-Host "[STEP-XX] Copied to clipboard. Press Ctrl+V in chat." -ForegroundColor Red` (and patches with `# [PATCH-XX]`, `@' ... '@ | python -`, `apply_patch "[PATCH-XX] <summary>"`, and `Write-Host "[PATCH-XX] DONE" -ForegroundColor Green`).
- **Repo-Agnostic:** Never hardcode project names or paths; work dynamically in whatever repository directory `handoff` was run from.

## 4-Step Patch Workflow
1. **Handoff:** User runs `handoff` in any repo and pastes the snapshot here with their goal.
2. **Slice:** Assistant requests exact target files from `REPO_MAP`; user runs `slice <file1> <file2>` to copy live contents.
3. **Patch:** Assistant outputs a single atomic PowerShell patch using verified exact strings.
4. **Verify:** User executes the patch, confirms `[PATCH-XX] DONE`, and advances to the next step.
