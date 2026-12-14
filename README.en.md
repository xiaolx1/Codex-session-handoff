# Codex Session Handoff

[中文](README.md) · English

**Hand off a task from the overlay next to the Codex composer and continue in a new chat in the same project.** The overlay and the **会话交接** panel show the current step, elapsed time, and what the handoff is waiting for.

[Download for Windows x64 · v1.5.2](https://github.com/xiaolx1/Codex-session-handoff/releases/download/v1.5.2/Codex-session-handoff-v1.5.2-windows-x64.zip) · [Release notes](https://github.com/xiaolx1/Codex-session-handoff/releases/tag/v1.5.2)

| Progress in the overlay | Panel showing a longer wait |
| --- | --- |
| ![Overlay showing the active handoff step and elapsed time](docs/handoff-progress.png) | ![Handoff panel waiting for the new chat to acknowledge the handoff](docs/panel-progress.png) |

## Install or update

Requires Windows x64, Codex Desktop, and Python 3.10+ on PATH. The ZIP includes a prebuilt overlay. No Git required. Open Codex Desktop at least once before installing.

**Option 1 · Ask Codex to install it**

Send this prompt to Codex, approve the installation when prompted, then restart Codex Desktop.

> Please download the latest Windows x64 installer ZIP from https://github.com/xiaolx1/Codex-session-handoff/releases/latest, extract the entire archive, and run Install.cmd to install the plugin and launch the overlay.

**Option 2 · Run the one-click installer**

[Download the Windows x64 ZIP](https://github.com/xiaolx1/Codex-session-handoff/releases/download/v1.5.2/Codex-session-handoff-v1.5.2-windows-x64.zip), extract the entire archive, double-click `Install.cmd`, then restart Codex Desktop.

By default, the overlay starts when you sign in to Windows. Right-click the capsule and select **开机自启** to toggle this setting. To launch it manually, open **Codex Session Handoff** from the Start menu.

## Your first handoff

1. **Check context usage.** The capsule shows the percentage of context used and the number of compactions. Hover to see remaining context, the first reading after compaction, recent cache hit rate, and average uncached input. To flag a chat for later, right-click and select **标记待交接**. Select **取消待交接** to remove the reminder.
2. **Check the source.** Click **交接** and review the source chat and proposed title, such as “Report export V1”. If the overlay cannot read the active chat title or finds a duplicate, select the source by project folder and chat ID. Choose a regular handoff, a phase wrap-up, or an early stop to record failed attempts. Review the preview, then click **创建并交接** to create the chat.
3. **Follow progress.** The four steps are Prepare, Create, Acknowledge, and Wrap up (**整理 → 创建 → 接手 → 收尾**). The panel shows total elapsed time and time on the current step as they count up. After 30 seconds on one step, it displays **等待较久** to flag the longer wait. If progress is temporarily unavailable, use **刷新状态** at the top right of the panel. When **继续交接** appears, use it to resume the handoff in the same destination chat.
4. **Open the new chat.** The new chat confirms the goal, constraints, and next step, then waits for your instructions. To revisit the handoff, right-click the capsule and choose **查看上次交接**. Use **打开新会话** when the link is available.

You can also ask Codex to hand off the current task. In the **会话交接** panel, choose **交接到新会话**, review the details, then click **确认创建**. Expand **更多设置与预览** to add a note, edit the handoff, or choose a different model.

![Capsule and hover card showing context usage, compactions, and trends](docs/overlay-in-composer.png)

## How handoffs work

- **Keep current requirements in view.** Each task gets its own `handoff.md` on the first handoff. Later handoffs update the same file. Its six sections cover requirements, progress, decisions and failed attempts, environment, verification, and next steps. If the requested export format changes from CSV to XLSX, the brief keeps the current format and the supporting records preserve the original request.
- **Carry over your settings.** The new chat inherits the source model and reasoning effort by default. It uses lower effort to acknowledge the summary, then restores the working setting.
- **Archive after confirmation.** The plugin verifies the working folder, project, sidebar entry, and handoff files. It forwards late updates to the same destination. The source chat is archived only after the new chat acknowledges the handoff and any updates, and the source is idle.

Files stay under `session-handoff/tasks/` in your local Codex data directory. Each task folder holds supporting records in `evidence/`, handoff snapshots in `snapshots/`, and previous versions in `history/` as the file is updated. The plugin redacts common key and token patterns when saving.

<details>
<summary>Install from source and run tests</summary>

Run these PowerShell commands from the repository root. The overlay builds with the .NET Framework 4.x compiler included with Windows.

```powershell
powershell -ExecutionPolicy Bypass -File .\overlay\build.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\install_codex.ps1
powershell -ExecutionPolicy Bypass -File .\overlay\start_overlay.ps1
```

Restart Codex Desktop to use the plugin. To run the automated tests, use the following command.

```powershell
python -m unittest discover -s tests -v
```

</details>
