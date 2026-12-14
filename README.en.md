# Codex Session Handoff

[中文](README.md) · English

**Hand off a task from the overlay next to the Codex composer and continue in a new chat in the same project.** The overlay and the **会话交接** panel show the current step, elapsed time, and what the handoff is waiting for.

[Download for Windows x64 · v1.5.4](https://github.com/xiaolx1/Codex-session-handoff/releases/download/v1.5.4/Codex-session-handoff-v1.5.4-windows-x64.zip) · [Release notes](https://github.com/xiaolx1/Codex-session-handoff/releases/tag/v1.5.4)

| Home overlay | Confirm a handoff |
| --- | --- |
| ![Home overlay](docs/overlay-in-composer.png) | ![Confirm a handoff](docs/handoff-confirmation.png) |

## Install or update

Requires Windows x64, Codex Desktop, and Python 3.10+ on PATH. The ZIP includes a prebuilt overlay. No Git required. Open Codex Desktop at least once before installing.

**Option 1 · Ask Codex to install it**

Send this prompt to Codex, approve the installation when prompted, then restart Codex Desktop.

> Please download the latest Windows x64 installer ZIP from https://github.com/xiaolx1/Codex-session-handoff/releases/latest, extract the entire archive, and run Install.cmd to install the plugin and launch the overlay.

**Option 2 · Run the one-click installer**

[Download the Windows x64 ZIP](https://github.com/xiaolx1/Codex-session-handoff/releases/download/v1.5.4/Codex-session-handoff-v1.5.4-windows-x64.zip), extract the entire archive, double-click `Install.cmd`, then restart Codex Desktop.

By default, the overlay starts when you sign in to Windows. Right-click the capsule and select **开机自启** to toggle this setting. To launch it manually, open **Codex Session Handoff** from the Start menu.

## Subagents for the current chat

Hover over the capsule to find the **子代理** switch. It applies only to the current chat. When on, your current main model plans and reviews, while Sol 6.1 at medium effort executes. When off, the current model works independently. Switching chats loads that chat's setting. An unset chat keeps its explicit delegation choice, or defaults to off. A new chat opened separately has its own setting.

On first use or after an update, review the plugin's `UserPromptSubmit` hook under **Settings → Hooks** in Codex if approval is needed. The rule reaches the model on your next message submission. It does not force a change of your current main model. Your instructions for the current task take priority. If the requested model or effort is unavailable, the assistant should tell you. The switch stays disabled when the current chat cannot be identified uniquely. You can also say “开启子代理” (enable subagents) or “关闭子代理” (disable subagents) in the chat.

The **由 Sol 执行** choice on the handoff confirmation page applies to the destination chat. Changing it affects only that handoff, leaving the source and other chats unchanged. Settings and their origins stay on your computer, per chat. The hook does not save prompt text, access the network, or send messages on its own.

## Your first handoff

1. **Check context usage.** The capsule shows the percentage of context used and the number of compactions. Hover to see remaining context, the first reading after compaction, recent cache hit rate, and average uncached input. To flag a chat for later, right-click and select **标记待交接**. Select **取消待交接** to remove the reminder.
2. **Check the source and delegation.** Click **交接** and review the source chat and proposed title, such as “Report export V1”. If the overlay cannot read the active chat title or finds a duplicate, select the source by project folder and chat ID. Choose a regular handoff, a phase wrap-up, or an early stop to record failed attempts. The **由 Sol 执行** switch inherits the source chat's active setting. Changing it affects only this handoff. When enabled, the handoff records a rule for Astra to plan and review and for Sol 6.1 at medium effort to execute. The new chat uses this rule when requesting execution. Creation stops with a message if the required model is unavailable. Review the preview, then click **创建并交接** to create the chat.
3. **Follow progress.** The four steps are Prepare, Create, Acknowledge, and Wrap up (**整理 → 创建 → 接手 → 收尾**). The panel shows total elapsed time and time on the current step as they count up. After 30 seconds on one step, it displays **等待较久** to flag the longer wait. If progress is temporarily unavailable, use **刷新状态** at the top right of the panel. When **继续交接** appears, use it to resume the handoff in the same destination chat.
4. **Open the new chat.** The new chat confirms the goal, constraints, and next step, then waits for your instructions. To revisit the handoff, right-click the capsule and choose **查看上次交接**. Use **打开新会话** when the link is available.

You can also ask Codex to hand off the current task. In the **会话交接** panel, choose **交接到新会话**, review the details, then click **确认创建**. Expand **更多设置与预览** to add a note, edit the handoff, or choose a different model.

![Progress card waiting for the new chat to acknowledge](docs/handoff-progress.png)

## View usage

Hover over the four moving bars to the left of the green light, or right-click and choose **用量详情**. The overview shows the current chat, current quota period, and earlier periods. Open a row for input, cached input, output, model details, and output speed where samples exist. **历史累计** shows totals from the available local records.

Statistics read local Codex records on demand, including archived chats and subagents. Input already includes cached input. Period, date, and lifetime totals exclude automatic approval activity. The current-chat row uses that thread’s records. Missing logs or speed samples display a dash, and incomplete local coverage is marked. Quota windows use reset timestamps in local records; these figures are not billing totals. The local cache stores derived numbers without conversation text. Output speed uses visible-text samples and cannot establish whether an account has been throttled.

![Usage card showing an overview and lifetime details with synthetic data](docs/usage-overview.png)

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
