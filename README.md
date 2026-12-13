# Codex 会话交接

中文 · [English](README.en.md)

**浮窗停靠在 Codex 输入框旁，一键完成会话交接。** 长任务需要换窗时，点「交接」并核对来源，新会话就能在原项目里接着做。

[下载 Windows x64 安装包 · v1.5.1](https://github.com/xiaolx1/Codex-session-handoff/releases/download/v1.5.1/Codex-session-handoff-v1.5.1-windows-x64.zip) · [查看发行说明](https://github.com/xiaolx1/Codex-session-handoff/releases/tag/v1.5.1)

![交接胶囊和悬停卡（示例数据）](docs/overlay-in-composer.png)

## 安装或更新

需要 Windows x64、Codex Desktop 和已加入 PATH 的 Python 3.10 或以上版本。安装包自带编译好的浮窗，无需 Git。请先打开一次 Codex Desktop。

**方式一 · 让 AI 安装**

把下面这段话发给 Codex，按提示确认，安装后重启 Codex Desktop。

> 请从 https://github.com/xiaolx1/Codex-session-handoff/releases/latest 下载最新的 Windows x64 安装包，完整解压后运行 Install.cmd，帮我安装插件并启动浮窗。

**方式二 · 一键脚本安装**

[下载 Windows x64 ZIP](https://github.com/xiaolx1/Codex-session-handoff/releases/download/v1.5.1/Codex-session-handoff-v1.5.1-windows-x64.zip)，完整解压，双击 `Install.cmd`，然后重启 Codex Desktop。

安装后，浮窗默认在当前用户登录 Windows 时启动。右键点击胶囊，选择「开机自启」即可切换。要手动启动，请在开始菜单打开 **Codex Session Handoff**。

## 第一次交接

1. **查看状态。** 胶囊显示上下文占用百分比和累计压缩次数。悬停可查看剩余上下文、压缩后首次读数、近期缓存命中率和未缓存输入均值。想稍后处理，可以右键选择「标记待交接」，随时可用「取消待交接」撤销提醒。
2. **确认来源。** 点「交接」，核对原会话和新标题，例如「报表导出 V1」。如果浮窗读不到标题或发现重名，按项目目录和会话编号选择原会话。按需选择「常规」「阶段收尾」或「提前止损」，核对预览后点「创建并交接」。
3. **继续工作。** 新会话先简短确认任务目标、硬约束和下一步，等待你的指令。要回看进度，右键选择「查看上次交接」。如果出现「继续交接」，点它即可在同一新会话续办。

也可以直接在聊天里说「一键交接」。想补充备注、编辑交接正文或单独指定模型时，打开「会话交接」面板，展开「更多设置与预览」。

## 交接如何完成

- **保留当前要求。** 每项任务有独立的 `handoff.md`，首次创建，之后沿用。六章分别记录有效要求、停止位置、关键决定与失败记录、环境、验证状态和下一步。比如导出格式从 CSV 改为 XLSX，正文保留当前格式，原始要求可在详细记录中追溯。
- **沿用工作设置。** 默认继承原会话的模型和推理强度。首轮用较低推理强度确认摘要，继续工作时恢复工作档位。
- **确认后归档。** 插件核对工作目录、项目和侧栏中的新会话，验证交接文件并等待新会话确认接手。若原会话又有补充，会发给同一个新会话。确认送达且原会话空闲后才自动归档。

交接文件保存在本机 Codex 数据目录下的 `session-handoff/tasks/`。每个任务目录还包含详细依据 `evidence/`、交接快照 `snapshots/` 和后续更新时保存的历史版本 `history/`。保存时会自动脱敏常见密钥和令牌。

<details>
<summary>从源码安装与运行测试</summary>

在仓库根目录用 PowerShell 运行以下命令。源码版浮窗使用 Windows 自带的 .NET Framework 4.x 编译器构建。

```powershell
powershell -ExecutionPolicy Bypass -File .\overlay\build.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\install_codex.ps1
powershell -ExecutionPolicy Bypass -File .\overlay\start_overlay.ps1
```

重启 Codex Desktop 即可使用插件。运行自动化测试请使用以下命令。

```powershell
python -m unittest discover -s tests -v
```

</details>
