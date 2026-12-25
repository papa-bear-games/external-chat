# External Chat Package (`external_chat/`)

A standalone, repo-agnostic workflow toolset (`handoff`, `slice`, `gate`, `apply_patch`) that keeps external AI chats synchronized with your local repository while enforcing strict JSON gatekeeping, zero-guessing, and atomic commits.

## Global Setup
Run `.\install.ps1` once inside `external-chat`. It generates `handoff.bat`, `slice.bat`, `gate.bat`, and `apply_patch.bat` and adds this directory to your Windows User `PATH`.

## The 4-Step Gate Workflow
1. **Handoff (`handoff`):** Syncs `EXTERNAL_CHAT_MEMORY.md` to `~/.external_chat/`, writes `HANDOFF.md` (`<= 105` lines with Git status, last 5 commits, `.hitch/CURRENT_WORK.md`, and `REPO_MAP`), and copies it to clipboard.
2. **Slice (`gate` + `"action": "slice"`):** Paste the AI's slice JSON into `gate` (`Ctrl+Enter`) to copy line-numbered live file contents to clipboard.
3. **Patch (`gate` + `"action": "patch"`):** Paste the AI's patch JSON into `gate`; it validates repo boundaries, applies exact string replacements atomically (with rollback on error), runs `apply_patch`, and copies the result to clipboard.
4. **Verify:** Paste the clipboard confirmation (or rejection error) back into chat and advance to the next step.
