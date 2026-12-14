# Codex 会话交接

中文 · [English](README.en.md)

**从 Codex 输入框旁的浮窗发起交接，在原项目的新会话里继续工作。** 浮窗和「会话交接」面板都会显示当前步骤、已用时间和等待原因。

[下载 Windows x64 安装包 · v1.5.4](https://github.com/xiaolx1/Codex-session-handoff/releases/download/v1.5.4/Codex-session-handoff-v1.5.4-windows-x64.zip) · [查看发行说明](https://github.com/xiaolx1/Codex-session-handoff/releases/tag/v1.5.4)

| 首页浮窗 | 确认交接 |
| --- | --- |
| ![首页浮窗](docs/overlay-in-composer.png) | ![确认交接](docs/handoff-confirmation.png) |

## 安装或更新

需要 Windows x64、Codex Desktop 和已加入 PATH 的 Python 3.10 或以上版本。安装包自带编译好的浮窗，无需 Git。请先打开一次 Codex Desktop。

**方式一 · 让 AI 安装**

把下面这段话发给 Codex，按提示确认，安装后重启 Codex Desktop。

> 请从 https://github.com/xiaolx1/Codex-session-handoff/releases/latest 下载最新的 Windows x64 安装包，完整解压后运行 Install.cmd，帮我安装插件并启动浮窗。

**方式二 · 一键脚本安装**

[下载 Windows x64 ZIP](https://github.com/xiaolx1/Codex-session-handoff/releases/download/v1.5.4/Codex-session-handoff-v1.5.4-windows-x64.zip)，完整解压，双击 `Install.cmd`，然后重启 Codex Desktop。

安装后，浮窗默认在当前用户登录 Windows 时启动。右键点击胶囊，选择「开机自启」即可切换。要手动启动，请在开始菜单打开 **Codex Session Handoff**。

## 当前会话的子代理

将鼠标移到胶囊上，悬停卡片中的「子代理」开关只影响当前会话。开启后，由当前主模型规划和复核，Sol 6.1 中档子代理负责执行。关闭后，由当前模型独立处理。切换聊天后显示对应会话的设置。未设置时沿用该会话已明确的分工，没有则关闭。另开的新会话独立设置。

首次使用或更新后，如需授权，请在 Codex 的 **设置 → Hooks（Settings → Hooks）** 中审核插件的 `UserPromptSubmit` hook。规则会在下一次提交消息时提供给模型，不会强制切换当前主模型。用户当次指令优先。模型或档位不可用时应明确提示。无法唯一确认当前会话时，开关不可用。可以在聊天里说「开启子代理」或「关闭子代理」。

交接页的「由 Sol 执行」可单独决定接手新会话的分工，不修改原会话或其他会话。开关和来源按会话保存在本机。hook 不保存提示正文，不联网，也不自行发送消息。

## 第一次交接

1. **查看状态。** 胶囊显示上下文占用百分比和累计压缩次数。悬停可查看剩余上下文、压缩后首次读数、近期缓存命中率和未缓存输入均值。想稍后处理，可以右键选择「标记待交接」，随时可用「取消待交接」撤销提醒。
2. **确认来源和分工。** 点「交接」，核对原会话和新标题，例如「报表导出 V1」。如果浮窗读不到标题或发现重名，按项目目录和会话编号选择原会话。按需选择「常规」「阶段收尾」或「提前止损」。「由 Sol 执行」沿用原会话的有效设置，手动切换只影响本次交接。开启后，会把 Astra 规划与复核、Sol 6.1 中档执行的规则写入交接，新会话按规则请求执行。模型不可用时会停止创建并提示。核对预览后点「创建并交接」。
3. **查看进度。** 「整理 → 创建 → 接手 → 收尾」会随处理结果更新。面板实时显示总耗时和当前步骤用时。同一步等待满 30 秒时，会提示「等待较久」。若暂时读不到进度，可用面板右上角的「刷新状态」再查一次。出现「继续交接」时，可在同一新会话续办。
4. **打开新会话。** 新会话先确认任务目标、硬约束和下一步，再等待你的指令。要回看交接，右键胶囊选择「查看上次交接」。链接可用时可点「打开新会话」。

也可以在聊天里说「一键交接」。在「会话交接」面板中，点「交接到新会话」，核对后点「确认创建」。要补充备注、编辑交接正文或指定模型，展开「更多设置与预览」。

![交接进度浮卡等待新会话确认接手](docs/handoff-progress.png)

## 查看用量

将鼠标移到绿灯左侧跳动的四根柱，或右键选择「用量详情」。概览可查看当前会话、当前额度周期和历史周期，点击某项后查看输入、缓存输入、输出、模型明细与有样本的输出速度。「历史累计」可查看已有本地记录的累计用量。

统计按需读取本机 Codex 记录，包含归档会话和子智能体。输入已包含缓存，缓存不会重复相加。周期、日期与历史累计排除自动审批，本会话按当前线程记录展示。缺少日志或速度样本时显示「—」，本机覆盖不全会提示。额度周期来自本机记录中的额度更新时间，用量不等同于账单或服务端计费。派生数字缓存保存在本机，不含对话正文。输出速度来自可见文字样本，不能据此判断账号是否降额。

![用量浮卡显示合成数据的概览和累计明细](docs/usage-overview.png)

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
