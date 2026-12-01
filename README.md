# Codex 会话交接

中文 · [English](README.en.md)

**浮窗停靠在 Codex 输入框旁，一键完成会话交接。** 无需切换界面，写任务时就能看到上下文占用、打开交接卡。

![Codex 输入框旁的交接胶囊和悬停卡（示意图）](docs/overlay-in-composer.png)

这是一个 Windows 上的 Codex Desktop 本地插件。长任务要换窗时，原会话先保存六章 `handoff.md`，然后在同一项目里创建带版本号的新会话，例如 `项目 V1`。新会话从文件读取当前要求、进度、关键决定、运行环境、验证结果和下一步。

- **同一个任务一直用同一个文件。** 首次交接建档，后续读取并更新原文件。不同任务各有独立文件。
- **交接确认后归档原会话。** 插件核对交接指令已送达，并等待原会话当前回合结束。
- **可选输入栏浮窗。** 胶囊显示上下文占用和压缩次数。悬停卡显示水位建议、压后基线、缓存复用与新增输入。点击「交接」打开确认卡，可预览并选择常规、阶段收尾或提前止损。

### 安装与使用

需要 Windows x64、Codex Desktop 和已加入 PATH 的 Python 3.10 或以上。

**方式一：用 AI 安装。** 把下面这句话发给 Codex，按提示确认，然后重启 Codex Desktop。

> 请从 https://github.com/xiaolx1/Codex-session-handoff/releases/latest 下载最新的 Windows x64 ZIP，完整解压后运行 Install.cmd，帮我安装并启动浮窗。

**方式二：一键脚本安装。** 在 [GitHub Release](https://github.com/xiaolx1/Codex-session-handoff/releases/latest) 下载 Windows x64 ZIP，完整解压，双击 `Install.cmd`，然后重启 Codex Desktop。

下载版含编译好的浮窗，无需 Git。安装后，浮窗会在当前用户登录 Windows 时自动启动。可以在 Windows「设置 → 应用 → 启动」关闭自启动，也可以从开始菜单打开 **Codex Session Handoff** 手动启动。想稍后处理时，右键选择「标记待交接」，再点一次可撤销。

若你已克隆源码，也可以在仓库目录运行：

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
