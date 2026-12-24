# External Chat Package (`external_chat/`)

A portable, self-contained workflow helper that keeps external AI chat assistants synchronized with your active local repository while enforcing strict zero-guessing and atomic 1-step patches.

## Global Setup
Run `.\install.ps1` once inside `local-ai-harness`. It places `hitch`, `ai`, `handoff`, and `slice` on your Windows User `PATH` so you can run them from any project folder.

## The 4-Step Workflow
1. **Handoff (`handoff`):** Run `handoff` in any active project directory. It syncs `EXTERNAL_CHAT_MEMORY.md` to `~/.hitch/`, builds a compact (`<= 65` line) snapshot (`HANDOFF.md`) with your Git status, last 5 commits, active goal, and `REPO_MAP`, and copies it to your clipboard. Paste it into your external chat.
2. **Slice (`slice <file1> <file2>`):** When the assistant asks to inspect target files before editing, run `slice path/to/file1 path/to/file2` to copy exact line-numbered live file contents to your clipboard and paste them back.
3. **Patch (`[PATCH-XX]`):** The assistant outputs a single, self-contained PowerShell patch verified against your exact live lines.
4. **Verify:** Run the PowerShell block, confirm `[PATCH-XX] DONE`, and advance to the next step.
