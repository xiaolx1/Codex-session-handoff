# Codex Session Handoff

A Windows plugin for continuing a Codex Desktop task in a new conversation. The source chat saves a six-section handoff.md before the plugin creates a versioned target chat in the same project. Further handoffs update the same task file and keep previous versions locally.

## Install

Requires Windows, Codex Desktop and Python 3.10+. From a local checkout, run:

    powershell -ExecutionPolicy Bypass -File .\scripts\install_codex.ps1

Reload Codex Desktop and open 会话交接 from a chat. You can also ask Codex to do a handoff in chat.

To use the optional Windows prompt-bar overlay, run:

    powershell -ExecutionPolicy Bypass -File .\overlay\start_overlay.ps1

The overlay builds with the Windows .NET Framework 4.x compiler. It shows context usage and the number of compactions. Click 交接, check the handoff and confirm.

## How it works

- The new chat receives the path to the task's handoff.md. Task IDs follow the chat lineage so unrelated work in the same project uses separate files.
- The plugin keeps files beneath the local Codex data directory in session-handoff/tasks. It redacts common secret formats before saving. Review the preview when logs contain private project information.
- Codex's own interfaces create, name and archive chats. The old chat is archived after delivery is verified and its active turn ends.
- Tests run with Python's standard library:

      python -m unittest discover -s tests -v
