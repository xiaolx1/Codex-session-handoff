# Codex Session Handoff

[中文](README.md) · English

**The overlay docks next to the Codex prompt box.** Check context usage and open the handoff card without leaving the composer.

![Handoff capsule and hover card beside the Codex prompt box (illustration)](docs/overlay-in-composer.png)

A local Windows plugin for continuing a Codex Desktop task in a new chat. Before opening a new chat in the same project, the plugin saves a six-section `handoff.md` with the current requirements, progress, decisions, environment, verification results, and next action. The new chat reads that file to resume the work.

- **One file per task.** The first handoff creates it. Later handoffs read and update it.
- **Automatic source-chat archiving.** The plugin verifies delivery and waits for the active turn in the source chat to finish.
- **Optional prompt-bar overlay.** See context usage and compaction count at a glance. The hover card shows context guidance, the post-compaction baseline, cache reuse, and uncached input. Select **交接** to preview the handoff and choose a mode before confirming.

### Install and use

Requires Windows x64, Codex Desktop, and Python 3.10+ on PATH.

**Option 1 — Install with AI.** Send the prompt below to Codex, approve any prompts, then restart Codex Desktop.

> Please download the latest Windows x64 ZIP from https://github.com/xiaolx1/Codex-session-handoff/releases/latest, extract the entire archive, and run Install.cmd to install the plugin and launch the overlay.

**Option 2 — One-click installer.** Download the Windows x64 ZIP from the [GitHub Release](https://github.com/xiaolx1/Codex-session-handoff/releases/latest), extract the entire archive, double-click `Install.cmd`, then restart Codex Desktop.

The ZIP includes the prebuilt overlay and requires no Git. After installation, the overlay starts automatically when the current user signs in to Windows. Turn it off in **Settings → Apps → Startup**, or reopen it manually from **Codex Session Handoff** in the Start menu. Use the overlay context menu to mark a chat for later handoff or remove the marker.

If you already have a source checkout, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_codex.ps1
```

Reload Codex Desktop and open **会话交接** from a chat, or ask Codex for a handoff. To start the optional overlay, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\overlay\start_overlay.ps1
```

The overlay builds with the Windows .NET Framework 4.x compiler. Handoff files are stored locally under `session-handoff/tasks/` in the Codex data directory. The plugin redacts common credential patterns on save. You can review and edit the preview before handing off.

## Tests

```powershell
python -m unittest discover -s tests -v
```
