# Codex 会话交接

<img src="codex-handoff/plugins/codex-handoff/assets/logo.svg" width="64" height="64" alt="Codex Session Handoff logo">

中文 · [English](README.en.md)

**浮窗停靠在 Codex 输入框旁。** 无需切换界面，写任务时就能看到上下文占用、打开交接卡。

![Codex 输入框旁的交接胶囊和悬停卡（示意图）](docs/overlay-in-composer.png)

![新版悬停卡、确认卡和胶囊（示例数据）](docs/overlay-preview.png)

这是一个 Windows 上的 Codex Desktop 本地插件。长任务要换窗时，原会话先保存六章 `handoff.md`，然后在同一项目里创建带版本号的新会话，例如 `项目 V1`。新会话从文件读取当前要求、进度、关键决定、运行环境、验证结果和下一步。

- **同一个任务一直用同一个文件。** 首次交接建档，后续读取并更新原文件。不同任务各有独立文件。
- **交接确认后归档原会话。** 插件核对交接指令已送达，并等待原会话当前回合结束。
- **可选输入栏浮窗。** 胶囊显示上下文占用和压缩次数。悬停卡显示水位建议、压后基线、缓存复用与新增输入。点击「交接」打开确认卡，可预览并选择常规、阶段收尾或提前止损。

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

## 测试

```powershell
python -m unittest discover -s tests -v
```
