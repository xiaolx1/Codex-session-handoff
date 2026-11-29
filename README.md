# Codex 会话交接 / Codex Session Handoff

<img src="codex-handoff/plugins/codex-handoff/assets/logo.svg" width="64" height="64" alt="Codex Session Handoff logo">

[中文](#中文) · [English](#english)

![会话交接浮窗示例，显示状态灯、上下文占用、压缩次数和交接按钮 / Windows overlay showing the indicator, context usage, compaction count, and handoff button](docs/overlay-preview.png)

*Windows 悬浮窗，使用示例数据 / Windows overlay with sample data.*

## 中文

这是一个 Windows 上的 Codex Desktop 本地插件。长任务要换窗时，原会话先保存六章 `handoff.md`，然后在同一项目里创建带版本号的新会话，例如 `项目 V1`。新会话从文件读取当前要求、进度、关键决定、运行环境、验证结果和下一步。

- **同一个任务一直用同一个文件。** 首次交接建档，后续读取并更新原文件。不同任务各有独立文件。
- **交接确认后归档原会话。** 插件核对交接指令已送达，并等待原会话当前回合结束。
- **可选输入栏浮窗。** 一眼查看上下文占用和压缩次数，点击「交接」打开确认框。

### 安装与使用

需要 Windows、Codex Desktop 和 Python 3.10 或以上。在仓库目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_codex.ps1
```

重载 Codex Desktop 后，在聊天里打开「会话交接」，或直接说「一键交接」。要启用输入栏浮窗，运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\overlay\start_overlay.ps1
```

浮窗使用 Windows 自带的 .NET Framework 4.x 编译器构建。交接文件保存在本机 Codex 数据目录下的 `session-handoff/tasks/`，保存时会脱敏常见密钥和令牌。交接前可以检查并修改预览。

## English

A local Windows plugin for continuing a Codex Desktop task in a new chat. Before opening a new chat in the same project, the plugin saves a six-section `handoff.md` with the current requirements, progress, decisions, environment, verification results, and next action. The new chat reads that file to resume the work.

- **One file per task.** The first handoff creates it. Later handoffs read and update it.
- **Automatic source-chat archiving.** The plugin verifies delivery and waits for the active turn in the source chat to finish.
- **Optional prompt-bar overlay.** See context usage and compaction count, then select **交接** to open the confirmation dialog.

### Install and use

Requires Windows, Codex Desktop, and Python 3.10+. From the checkout, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_codex.ps1
```

Reload Codex Desktop and open **会话交接** from a chat, or ask Codex for a handoff. To start the optional overlay, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\overlay\start_overlay.ps1
```

The overlay builds with the Windows .NET Framework 4.x compiler. Handoff files are stored locally under `session-handoff/tasks/` in the Codex data directory. The plugin redacts common credential patterns on save. You can review and edit the preview before handing off.

## Tests / 测试

```powershell
python -m unittest discover -s tests -v
```
