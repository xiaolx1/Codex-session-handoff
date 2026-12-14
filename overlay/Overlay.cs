using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

internal sealed class Overlay : FloatingCard
{
    private const int SidebarRowFound = 10;
    private readonly Bridge bridge;
    private readonly System.Windows.Forms.Timer timer;
    private readonly EventWaitHandle restartRequest;
    private readonly ContextMenuStrip menu;
    private readonly ContextMenuStrip sources = new ContextMenuStrip();
    private readonly CapsuleActionButton action;
    private readonly ToolTip notices = new ToolTip();
    private Dock dock;
    private DateTime anchorAt, nextProbe, nextStatus, confirmOpenedAt, hoverAt, nextLampPaint, nextArchiveSweep;
    private bool probing, fetching, hovering, checkingSource, changingMarker, sweepingArchives, selecting;
    private bool awaitingStableTitle;
    private IntPtr hostWindow;
    private long chatRevision;
    private Dictionary<string, object> snapshot;
    private HoverCard hover;
    private HoverCard fadingHover;
    private UsageCard usage;
    private string usageId;
    private long usageVersion;
    private DateTime usageHoverAt, usageOpenedAt, usageLeaveAt;
    private bool usageDirect, usageVisited, usageIconHovered;
    private Task<Dictionary<string, object>> usageRequest;
    private string usageRequestId;
    private readonly Dictionary<string, Dictionary<string, object>> usageCache = new Dictionary<string, Dictionary<string, object>>();
    private readonly Dictionary<string, DateTime> usageCacheAt = new Dictionary<string, DateTime>();
    private ConfirmCard confirm;
    private Dictionary<string, object> lastHandoff;
    private bool dailyKnown, dailyConfirmed, dailyDesired, dailyWriting;
    private long dailyRevision, dailySnapshotRevision;
    private TaskCompletionSource<bool> dailyIdle;
    private string dailyHook = "pending", dailyHint = "正在读取当前会话设置";
    private string dailyId = "", dailyToken = "";
    private bool dailyEligible;
    private long dailyGeneration;


    private Overlay(Bridge bridge) : base(true)
    {
        this.bridge = bridge;
        restartRequest = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\SessionHandoffOverlay_Restart");
        DoubleBuffered = true;
        menu = new ContextMenuStrip();
        menu.Items.Add("立即刷新状态", null, delegate { nextStatus = DateTime.MinValue; });
        ToolStripItem mark = menu.Items.Add("标记待交接", null, async delegate { await DeferHandoff(); });
        menu.Items.Add("阶段收尾交接", null, delegate { OpenConfirm("phase_close", false); });
        menu.Items.Add("提前止损交接", null, delegate { OpenConfirm("early_stop", false); });
        menu.Items.Add("预览交接文档", null, delegate { OpenConfirm("regular", true); });
        ToolStripItem usageItem = menu.Items.Add("用量详情", null, delegate { OpenUsage(true); });
        ToolStripItem last = menu.Items.Add("查看上次交接进度", null, delegate { OpenLastHandoff(); });
        ToolStripItem autostart = menu.Items.Add("开机自启", null, async delegate
        {
            ToolStripMenuItem item = (ToolStripMenuItem)menu.Items["autostart"];
            item.Enabled = false;
            try { item.Checked = await Task.Run(delegate { return RunAutostart(""); }); }
            catch (Exception) { if (!IsDisposed && Visible) notices.Show("无法更改开机自启", this, 3000); }
            finally { if (!IsDisposed) item.Enabled = true; }
        });
        autostart.Name = "autostart";
        ToolStripItem exit = menu.Items.Add("退出浮窗", null, delegate { Application.ExitThread(); });
        menu.Opening += async delegate
        {
            mark.Text = ManualPending ? "取消待交接" : "标记待交接";
            for (int index = 1; index <= 4; index++)
                menu.Items[index].Visible = CanExecute && OverlayAppearance.Map(snapshot, "delivery") == null;
            exit.Enabled = confirm == null || !confirm.Creating;
            usageItem.Visible = dock != null;
            usageItem.Enabled = dock != null && !awaitingStableTitle;
            var item = (ToolStripMenuItem)autostart;
            item.Enabled = false;
            try
            {
                bool enabled = await Task.Run(delegate { return RunAutostart("-Status"); });
                if (!IsDisposed)
                {
                    item.Checked = enabled;
                    item.ToolTipText = "";
                    item.Enabled = true;
                }
            }
            catch (Exception) { if (!IsDisposed) item.ToolTipText = "无法读取开机自启状态"; }
            if (IsDisposed) return;
            last.Visible = lastHandoff != null && dock != null;
        };
        action = new CapsuleActionButton();
        Controls.Add(action);
        MouseEnter += EnterCapsule;
        MouseMove += delegate(object sender, MouseEventArgs args) { RouteHover(PointToScreen(args.Location)); };
        MouseUp += delegate(object sender, MouseEventArgs args)
        {
            if (args.Button == MouseButtons.Left && OverUsageIcon(Cursor.Position)) OpenUsage(true);
            else if (args.Button == MouseButtons.Right) { HideHover(); menu.Show(Cursor.Position); }
        };
        action.MouseEnter += EnterCapsule;
        action.Click += delegate { OpenConfirm("regular", false); };
        action.MouseUp += delegate(object sender, MouseEventArgs args)
        {
            if (args.Button != MouseButtons.Right) return;
            HideHover();
            menu.Show(Cursor.Position);
        };
        timer = new System.Windows.Forms.Timer { Interval = 90 };
        timer.Tick += Tick;
        Shown += async delegate { StartArchiveSweep(); await RestoreLastHandoff(); };
        timer.Start();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        // Legacy builds use 0 for a chat title in the main pane. Only 10 proves a project row check.
        if (args.Length == 3 && args[0] == "--verify-project-sidebar")
            return HostSignal.ProjectShowsChat(args[1], args[2]) ? SidebarRowFound : 1;
        if (args.Length == 2 && args[0] == "--verify-recent-sidebar")
            return HostSignal.ProjectShowsChat(null, args[1]) ? SidebarRowFound : 1;
        if (args.Length == 4 && (args[0] == "--archive-project-chat" || args[0] == "--archive-project-chat-silent"))
            return HostSignal.ArchiveProjectChat(args[1], args[2], args[3], args[0] == "--archive-project-chat") ? SidebarRowFound : 1;

        bool created;
        using (Mutex single = new Mutex(true, @"Local\SessionHandoffOverlay_SingleInstance", out created))
        {
            if (!created) return 0;
            if (args.Length != 4 || args[0] != "--python" || args[2] != "--bridge" ||
                !File.Exists(args[1]) || !File.Exists(args[3])) return 2;
            try
            {
                if (!Native.SetProcessDpiAwarenessContext(new IntPtr(-4))) Native.SetProcessDPIAware();
            }
            catch (EntryPointNotFoundException) { Native.SetProcessDPIAware(); }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
            Application.ThreadException += delegate(object s, ThreadExceptionEventArgs ev) { WriteDiag(null, null, ev.Exception == null ? "ThreadException" : ev.Exception.GetType().Name); };
            using (Bridge bridge = new Bridge(args[1], args[3]))
            using (Overlay overlay = new Overlay(bridge))
            {
                // Materialize the handle without showing an unanchored window.
                IntPtr handle = overlay.Handle;
                Application.Run();
            }
            return 0;
        }
    }

    private void AnimateUsageIcon()
    {
        if (!Visible || dock == null || dock.UsageInset == 0 || Native.IsIconic(hostWindow)) return;
        Invalidate(OverlayAppearance.UsageBounds(ClientSize, dock.Scale));
    }

    private async void Tick(object sender, EventArgs args)
    {
        if ((confirm == null || !confirm.Creating) && !changingMarker && !dailyWriting && restartRequest.WaitOne(0))
        {
            Application.ExitThread();
            return;
        }
        // Animate before menu/confirmation early returns, without requesting data.
        AnimateUsageIcon();
        IntPtr foreground = Native.GetForegroundWindow();
        if (menu.Visible || sources.Visible || selecting) return;
        if (dock != null && !sweepingArchives && DateTime.UtcNow >= nextArchiveSweep)
            StartArchiveSweep();
        if (confirm != null && !confirm.Visible && !confirm.Creating) confirm.Close();
        if (confirm != null && confirm.Visible)
        {
            bool pastGrace = DateTime.UtcNow - confirmOpenedAt > TimeSpan.FromMilliseconds(350);
            bool clickedOutside = pastGrace && MouseDownNow() && !confirm.HasPoint(Cursor.Position) && !Bounds.Contains(Cursor.Position);
            if (confirm.HasFocusWindow(foreground))
            {
                if (Native.IsIconic(hostWindow) || clickedOutside)
                {
                    if (confirm.Creating) confirm.Hide();
                    else confirm.Close();
                }
                return;
            }
            if (foreground == hostWindow)
            {
                if (Native.IsIconic(hostWindow) || clickedOutside)
                {
                    if (confirm.Creating) confirm.Hide();
                    else confirm.Close();
                }
                return;
            }
            if (confirm.Creating) confirm.Hide();
            else confirm.Close();
        }
        if (foreground != hostWindow)
        {
            hostWindow = foreground;
            ClearDock();
            nextProbe = DateTime.MinValue;
        }

        if (dock != null && (Native.IsIconic(hostWindow) || Native.ClientBounds(hostWindow) != dock.Host.Client))
            ClearDock();
        if (dock != null && DateTime.UtcNow - anchorAt > TimeSpan.FromSeconds(3)) ClearDock();
        RouteHover(Cursor.Position);
        if (Visible && DateTime.UtcNow >= nextLampPaint &&
            OverlayAppearance.PulseLamp(OverlayAppearance.CompressionState(OverlayAppearance.Map(snapshot, "health"))))
        {
            nextLampPaint = DateTime.UtcNow.AddMilliseconds(175);
            Invalidate();
        }
        if (!probing && DateTime.UtcNow >= nextProbe)
        {
            nextProbe = DateTime.UtcNow.AddMilliseconds(550);
            probing = true;
            Dock candidate = null;
            try
            {
                candidate = await Task.Run(delegate
                {
                    try
                    {
                        HostSignal host = HostSignal.FromWindow(foreground);
                        Dock found = host == null ? null : global::Dock.Probe(host);
                        WriteDiag(host, found, null);
                        return found;
                    }
                    catch (Exception ex) { WriteDiag(null, null, ex.GetType().Name); return null; }
                });
            }
            finally { probing = false; }
            if (IsDisposed || foreground != hostWindow || (foreground != Native.GetForegroundWindow() && confirm == null)) return;
            if (candidate != null && candidate.Host.Client == Native.ClientBounds(foreground) && AcceptTitleProbe(candidate.Host))
            {
                if (dock == null || !dock.Host.SameChat(candidate.Host))
                {
                    chatRevision++;
                    HideHover();
                    UpdateStatus(null);
                    nextStatus = DateTime.MinValue;
                    if (confirm != null && !confirm.Creating && !confirm.KeepOpenOnSwitch) confirm.Close();
                }
                dock = candidate;
                anchorAt = DateTime.UtcNow;
                if (Bounds != dock.Bounds || Region == null)
                {
                    Bounds = dock.Bounds;
                    OverlayAppearance.Shape(this, Height);
                    action.Place(OverlayAppearance.ActionBounds(ClientSize, dock.Scale, dock.UsageInset), dock.Scale);
                    HideHover();
                    Invalidate();
                }
                if (!Visible) { Show(); Invalidate(); }
            }
        }
        if (dock != null && !awaitingStableTitle && !fetching && DateTime.UtcNow >= nextStatus) RefreshStatus();
    }

    private bool AcceptTitleProbe(HostSignal candidate)
    {
        // Wait one more probe before replacing a known title with an empty navigation sample.
        if (!awaitingStableTitle && dock != null && candidate.Kind == "codex" &&
            string.IsNullOrEmpty(candidate.Title) && !string.IsNullOrEmpty(dock.Host.Title))
        {
            awaitingStableTitle = true;
            chatRevision++;
            HideHover();
            nextStatus = DateTime.MinValue;
            return false;
        }
        awaitingStableTitle = false;
        return true;
    }

    private static string lastDiagText;
    private static void WriteDiag(HostSignal host, Dock found, string err)
    {
        try
        {
            string line = string.Format("host={0} dock={1} bounds={2} err={3}",
                host == null ? "none" : host.Kind,
                found == null ? "null" : (found.Compact ? "compact" : "wide"),
                found == null ? "-" : found.Bounds.ToString(), err ?? "-");
            if (line == lastDiagText) return;
            lastDiagText = line;
            File.WriteAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "last_dock.log"),
                DateTime.Now.ToString("HH:mm:ss") + " " + line);
        }
        catch { }
    }

    private static bool MouseDownNow()
    {
        return (Native.GetAsyncKeyState(1) & 0x8000) != 0 || (Native.GetAsyncKeyState(2) & 0x8000) != 0;
    }

    private void ClearDock()
    {
        chatRevision++;
        ResetDaily();
        awaitingStableTitle = false;
        dock = null;
        snapshot = null;
        HideHover();
        Hide();
        if (confirm != null && !confirm.Creating) confirm.Close();
    }

    private bool CanExecute { get { return OverlayAppearance.Text(snapshot, "can_execute") == "True"; } }
    private bool ManualPending { get { return OverlayAppearance.Text(OverlayAppearance.Map(snapshot, "health"), "manual_pending") == "True"; } }

    private async Task DeferHandoff()
    {
        string id = OverlayAppearance.Text(snapshot, "id");
        if (dock == null || awaitingStableTitle || !CanExecute || changingMarker || selecting || id.Length == 0) return;
        HostSignal source = dock.Host;
        string sourceToken = OverlayAppearance.Text(snapshot, "source_token");
        if (sourceToken.Length == 0) return;
        changingMarker = true;
        long revision = chatRevision;
        string command = ManualPending ? "undefer" : "defer";
        var arguments = new List<string> { command, "--host", source.Kind, "--id=" + id,
            "--source-token=" + sourceToken };
        Bridge.AddTitleArguments(arguments, source, snapshot);
        Dictionary<string, object> result;
        try
        {
            bool unchanged = await Task.Run(delegate { return source.StillShowingChat(); });
            if (!unchanged || !CurrentChat(source, revision))
            {
                nextStatus = DateTime.MinValue;
                return;
            }
            result = await Task.Run(delegate
            {
                var status = bridge.Command(arguments);
                return source.StillShowingChat() ? status : null;
            });
        }
        catch (Exception)
        {
            result = new Dictionary<string, object> { { "message", "无法保存待交接状态，可从右键菜单重试" } };
        }
        finally { changingMarker = false; }
        if (result == null || !CurrentChat(source, revision)) return;
        if (OverlayAppearance.Text(result, "ok") == "True") UpdateStatus(result);
        else if (snapshot != null)
        {
            var updated = new Dictionary<string, object>(snapshot);
            updated["message"] = OverlayAppearance.Text(result, "message");
            UpdateStatus(updated);
        }
        nextStatus = DateTime.MinValue;
    }

    private bool CurrentChat(HostSignal source, long revision)
    {
        return !IsDisposed && dock != null && !awaitingStableTitle && chatRevision == revision && dock.Host.SameChat(source);
    }

    private async void RefreshStatus()
    {
        if (dock == null || awaitingStableTitle) return;
        fetching = true;
        nextStatus = DateTime.UtcNow.AddSeconds(5);
        HostSignal source = dock.Host;
        long revision = chatRevision;
        var previous = snapshot;
        long defaultRevision = dailyRevision;
        bool defaultWasWriting = dailyWriting;
        try
        {
            Dictionary<string, object> result = await Task.Run(delegate
            {
                var status = bridge.Status(source);
                return source.StillShowingChat() ? status : null;
            });
            if (!CurrentChat(source, revision)) return;
            if (result == null) nextStatus = DateTime.MinValue;
            else if (ReferenceEquals(previous, snapshot))
            {
                if (source.Kind == "codex" && !defaultWasWriting) AcceptDailyStatus(result, defaultRevision);
                UpdateStatus(result);
            }
        }
        catch (Exception)
        {
            if (CurrentChat(source, revision))
            {
                if (source.Kind == "codex" && !dailyKnown && !dailyWriting && defaultRevision == dailyRevision)
                {
                    dailyHint = "未能确认当前会话，可在聊天里说“开启子代理”";
                    UpdateDailyCard();
                }
                if (ReferenceEquals(previous, snapshot))
                    UpdateStatus(new Dictionary<string, object> { { "message", "无法读取会话状态，右键可刷新" } });
            }
        }
        finally { fetching = false; }
    }

    private static bool RunAutostart(string option)
    {
        string script = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "toggle_autostart.ps1");
        string arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File " + Bridge.Quote(script);
        if (option.Length != 0) arguments += " " + option;
        using (Process process = Process.Start(new ProcessStartInfo("powershell.exe", arguments)
        {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true
        }))
        {
            if (!process.WaitForExit(5000)) { process.Kill(); throw new IOException("Autostart timed out"); }
            string result = process.StandardOutput.ReadToEnd().Trim();
            if (process.ExitCode != 0 || (result != "ENABLED" && result != "DISABLED"))
                throw new IOException("Autostart command failed");
            return result == "ENABLED";
        }
    }

    private void ResetDaily()
    {
        dailyGeneration++;
        dailyRevision++;
        dailySnapshotRevision = dailyRevision;
        dailyId = dailyToken = "";
        dailyKnown = dailyConfirmed = dailyDesired = dailyWriting = dailyEligible = false;
        dailyHook = "pending";
        dailyHint = "未能确认当前会话，可在聊天里说“开启子代理”";
        if (dailyIdle != null) dailyIdle.TrySetResult(false);
        UpdateDailyCard();
    }

    private void AcceptDailyStatus(Dictionary<string, object> result, long revision)
    {
        if (revision != dailyRevision || dailyWriting || result == null) return;
        string id = OverlayAppearance.Text(result, "id"), token = OverlayAppearance.Text(result, "source_token");
        if (id != dailyId || token != dailyToken) ResetDaily();
        dailyId = id;
        dailyToken = token;
        dailyEligible = dock != null && dock.Host.Kind == "codex" && id.Length > 0 && token.Length > 0
            && OverlayAppearance.Text(result, "resolution") == "title"
            && OverlayAppearance.Text(result, "source_confirmed") == "True";
        if (!dailyEligible || !result.ContainsKey("delegation") || !(result["delegation"] is bool))
        {
            dailyKnown = dailyEligible = false;
            dailyHint = "未能确认当前会话，可在聊天里说“开启子代理”";
            UpdateDailyCard();
            return;
        }
        dailyKnown = true;
        dailySnapshotRevision = dailyRevision;
        dailyConfirmed = dailyDesired = (bool)result["delegation"];
        dailyHook = OverlayAppearance.Text(result, "delegation_hook");
        dailyHint = OverlayAppearance.Text(result, "delegation_error").Length > 0 ? "会话设置读取异常，可在聊天里设置子代理" : "";
        if (dailyHint.Length > 0) dailyKnown = false;
        UpdateDailyCard();
    }

    private void UpdateDailyCard()
    {
        foreach (HoverCard card in new[] { hover, fadingHover })
            if (card != null && !card.IsDisposed)
                card.UpdateDailyDefault(dailyDesired, dailyKnown, dailyWriting, dailyHint.Length > 0 ? dailyHint :
                dailyHook == "active" ? "仅对当前会话生效，交接时可单独改" :
                "若未生效，请在设置 → Hooks 中检查授权", dailyEligible);
    }

    private async void SetDailyDefault(bool value)
    {
        if (!dailyEligible || dock == null || awaitingStableTitle || dailyId != OverlayAppearance.Text(snapshot, "id")
            || dailyToken != OverlayAppearance.Text(snapshot, "source_token")) { UpdateDailyCard(); return; }
        dailyDesired = value;
        dailyRevision++;
        dailyHint = "正在保存当前会话设置…";
        UpdateDailyCard();
        if (dailyWriting) return;
        dailyWriting = true;
        dailyIdle = new TaskCompletionSource<bool>();
        TaskCompletionSource<bool> idle = dailyIdle;
        long generation = dailyGeneration, chat = chatRevision;
        HostSignal host = dock.Host;
        string id = dailyId, token = dailyToken;
        var titleSource = new Dictionary<string, object>(snapshot);
        titleSource["resolution"] = "title";
        try
        {
            while (!IsDisposed && generation == dailyGeneration && CurrentChat(host, chat))
            {
                long revision = dailyRevision;
                bool requested = dailyDesired;
                bool success = false;
                try
                {
                    var arguments = new List<string> { "delegation-session", "--host", "codex", "--id=" + id,
                        "--source-token=" + token, "--value", requested ? "on" : "off" };
                    Bridge.AddTitleArguments(arguments, host, titleSource);
                    var result = await Task.Run(delegate
                    {
                        if (!host.StillShowingChat()) return null;
                        return bridge.Command(arguments);
                    });
                    success = OverlayAppearance.Text(result, "ok") == "True"
                        && OverlayAppearance.Text(result, "id") == id
                        && OverlayAppearance.Text(result, "delegation_source") == "session"
                        && OverlayAppearance.Text(result, "delegation") == (requested ? "True" : "False");
                    if (generation != dailyGeneration || !CurrentChat(host, chat)) return;
                    if (success) dailyHook = OverlayAppearance.Text(result, "delegation_hook");
                }
                catch (Exception) { }
                if (IsDisposed || generation != dailyGeneration || !CurrentChat(host, chat)) return;
                if (success) { dailyConfirmed = requested; dailyKnown = true; }
                if (revision != dailyRevision) continue;
                if (success) dailyHint = "";
                else
                {
                    dailyDesired = dailyConfirmed;
                    dailyHint = "保存失败，请重试";
                }
                break;
            }
        }
        finally
        {
            if (generation == dailyGeneration)
            {
                dailyWriting = false;
                if (!IsDisposed) UpdateDailyCard();
            }
            idle.TrySetResult(true);
        }
    }

    private void UpdateStatus(Dictionary<string, object> result)
    {
        if (result == null || dailyId.Length > 0 && OverlayAppearance.Text(result, "id") != dailyId) ResetDaily();
        var previous = OverlayAppearance.Map(snapshot, "health");
        var current = OverlayAppearance.Map(result, "health");
        bool changed = OverlayAppearance.CompressionState(previous) != OverlayAppearance.CompressionState(current)
            || OverlayAppearance.ContextPercent(previous) != OverlayAppearance.ContextPercent(current)
            || OverlayAppearance.CompressionTitle(previous) != OverlayAppearance.CompressionTitle(current);
        if (hover != null)
        {
            var serializer = new JavaScriptSerializer();
            if (serializer.Serialize(snapshot) != serializer.Serialize(result)) hover.UpdateSnapshot(result);
        }
        snapshot = result;
        if (usage != null && usageId != OverlayAppearance.Text(snapshot, "id"))
        {
            bool direct = usageDirect;
            HideHover();
            OpenUsage(direct);
        }
        if (changed) Invalidate();
    }

    protected override void OnPaint(PaintEventArgs args)
    {
        if (dock != null) OverlayAppearance.PaintCapsule(args.Graphics, ClientSize, dock,
            OverlayAppearance.Map(snapshot, "health"), hovering, usageIconHovered,
            dock.UsageInset != 0 && OverlayAppearance.UsageBounds(ClientSize, dock.Scale).Contains(args.ClipRectangle));
    }

    private void EnterCapsule(object sender, EventArgs args)
    {
        RouteHover(Cursor.Position);
    }

    private bool OverUsageIcon(Point cursor)
    {
        return dock != null && dock.UsageInset != 0 && Bounds.Contains(cursor) &&
            OverlayAppearance.UsageBounds(ClientSize, dock.Scale).Contains(PointToClient(cursor));
    }

    private bool OverHoverArea(Point cursor, Form cardForm)
    {
        if (Bounds.Contains(cursor) || cardForm.Bounds.Contains(cursor)) return true;
        // Bridge the gap while moving from the capsule to the card's action button.
        Rectangle card = cardForm.Bounds;
        int left = Math.Max(Bounds.Left, card.Left);
        int right = Math.Min(Bounds.Right, card.Right);
        int top = Math.Min(Bounds.Bottom, card.Bottom);
        int bottom = Math.Max(Bounds.Top, card.Top);
        return right > left && bottom > top && Rectangle.FromLTRB(left, top, right, bottom).Contains(cursor);
    }

    private void HideHover(bool animate = false)
    {
        if (hovering) Invalidate();
        hovering = false;
        if (!animate && fadingHover != null) fadingHover.Dispose();
        if (!animate) fadingHover = null;
        usageHoverAt = DateTime.MinValue;
        usageLeaveAt = DateTime.MinValue;
        usageIconHovered = false;
        usageVersion++;
        if (usage != null) { usage.Dispose(); usage = null; }
        if (hover == null) return;
        if (animate)
        {
            fadingHover = hover;
            fadingHover.Dismiss();
        }
        else hover.Dispose();
        hover = null;
    }

    private void UpdateHover(Point cursor)
    {
        if (dock == null || confirm != null || menu.Visible || sources.Visible || selecting || !Bounds.Contains(cursor)) return;
        hover = fadingHover != null && !fadingHover.IsDisposed ? fadingHover
            : new HoverCard(dock, snapshot, delegate { OpenConfirm("regular", false); }, SetDailyDefault);
        fadingHover = null;
        hover.UpdateSnapshot(snapshot);
        UpdateDailyCard();
        hover.Reveal();
    }

    private void RouteHover(Point cursor)
    {
        if (!Visible || dock == null || awaitingStableTitle || confirm != null || menu.Visible || sources.Visible || selecting) return;
        bool overIcon = OverUsageIcon(cursor);
        if (usageIconHovered != overIcon)
        {
            usageIconHovered = overIcon;
            Invalidate(OverlayAppearance.UsageBounds(ClientSize, dock.Scale));
        }
        if (Bounds.Contains(cursor))
        {
            if (!hovering) { hovering = true; hoverAt = DateTime.UtcNow.AddMilliseconds(90); Invalidate(); }
            if (overIcon)
            {
                if (usage != null) { usageVisited = true; usageLeaveAt = DateTime.MinValue; return; }
                if (hover != null) { hover.Dispose(); hover = null; }
                if (fadingHover != null) { fadingHover.Dispose(); fadingHover = null; }
                if (usageHoverAt == DateTime.MinValue) usageHoverAt = DateTime.UtcNow;
                if (DateTime.UtcNow - usageHoverAt >= TimeSpan.FromMilliseconds(220)) OpenUsage(false);
            }
            else
            {
                if (usage != null)
                {
                    if (usageLeaveAt == DateTime.MinValue) usageLeaveAt = DateTime.UtcNow;
                    if (DateTime.UtcNow - usageLeaveAt < TimeSpan.FromMilliseconds(110)) return;
                    usage.Dispose(); usage = null; usageVersion++;
                }
                usageHoverAt = DateTime.MinValue;
                if (hover == null && DateTime.UtcNow >= hoverAt) UpdateHover(cursor);
            }
            return;
        }
        usageHoverAt = DateTime.MinValue;
        if (usage != null)
        {
            if (OverHoverArea(cursor, usage)) { usageVisited = true; usageLeaveAt = DateTime.MinValue; return; }
            if (usageDirect && !usageVisited && DateTime.UtcNow - usageOpenedAt < TimeSpan.FromSeconds(3) &&
                !(MouseDownNow() && DateTime.UtcNow - usageOpenedAt > TimeSpan.FromMilliseconds(350))) return;
            HideHover();
        }
        else if (hover != null && !OverHoverArea(cursor, hover)) HideHover(true);
        else if (hover == null && hovering) HideHover();
    }

    private void OpenUsage(bool direct)
    {
        if (dock == null || dock.Host.Kind != "codex" || awaitingStableTitle || confirm != null || selecting) return;
        if (usage != null) { if (direct) usageDirect = true; return; }
        HideHover();
        usageId = OverlayAppearance.Text(snapshot, "id");
        usageDirect = direct;
        usageVisited = !direct;
        usageOpenedAt = DateTime.UtcNow;
        usage = new UsageCard(dock, delegate { LoadUsage(true); });
        usage.ShowUsage(null, true, "");
        usage.Show();
        LoadUsage(false);
    }

    private bool CurrentUsage(UsageCard card, string id, long version)
    {
        return !IsDisposed && usage == card && usageVersion == version && dock != null &&
            dock.Host.Kind == "codex" && !awaitingStableTitle && OverlayAppearance.Text(snapshot, "id") == id;
    }

    private async void LoadUsage(bool refresh)
    {
        UsageCard card = usage;
        string id = usageId;
        long version = usageVersion;
        if (card == null) return;
        Dictionary<string, object> data;
        DateTime at = DateTime.MinValue;
        Dictionary<string, object> cachedData;
        bool cached = usageCache.TryGetValue(id, out cachedData) && usageCacheAt.TryGetValue(id, out at);
        if (!refresh && cached && DateTime.UtcNow - at < TimeSpan.FromSeconds(15))
        {
            card.ShowUsage(cachedData, false, "");
            return;
        }
        card.ShowUsage(cached && DateTime.UtcNow - at < TimeSpan.FromMinutes(5) ? cachedData : null, true, "");
        try
        {
            // Different sessions wait for the one running process; closed cards never enqueue another.
            while (usageRequest != null && usageRequestId != id)
            {
                var previousRequest = usageRequest;
                try { await previousRequest; } catch (Exception) { }
                if (ReferenceEquals(usageRequest, previousRequest)) usageRequest = null;
                if (!CurrentUsage(card, id, version)) return;
            }
            Task<Dictionary<string, object>> request = usageRequest;
            if (request == null)
            {
                usageRequestId = id;
                request = Task.Run(delegate { return bridge.Command(new[] { "usage", "--host", "codex", "--id=" + id }); });
                usageRequest = request;
            }
            Dictionary<string, object> result;
            try { result = await request; }
            finally { if (ReferenceEquals(usageRequest, request)) usageRequest = null; }
            data = OverlayAppearance.Map(result, "usage");
            if (data == null || OverlayAppearance.Text(result, "ok") == "False")
                throw new IOException("用量暂时不可用，请稍后重试。");
            if (id.Length == 0)
            {
                data = new Dictionary<string, object>(data);
                System.Collections.IList periods = OverlayAppearance.List(data, "periods");
                if (periods != null)
                {
                    var filtered = new List<object>();
                    foreach (object entry in periods)
                        if (OverlayAppearance.Text(entry as Dictionary<string, object>, "key") != "session") filtered.Add(entry);
                    data["periods"] = filtered;
                }
            }
            if (usageCache.Count >= 8 && !usageCache.ContainsKey(id)) { usageCache.Clear(); usageCacheAt.Clear(); }
            usageCache[id] = data;
            usageCacheAt[id] = DateTime.UtcNow;
            if (CurrentUsage(card, id, version)) card.ShowUsage(data, false, "");
        }
        catch (Exception)
        {
            if (CurrentUsage(card, id, version)) card.ShowUsage(null, false, "用量暂时不可用，请稍后重试。");
        }
    }

    private async void StartArchiveSweep()
    {
        if (sweepingArchives) return;
        sweepingArchives = true;
        nextArchiveSweep = DateTime.UtcNow.AddMinutes(1);
        try
        {
            await Task.Run(delegate { bridge.Command(new[] { "sweep-archives", "--host", "codex" }); });
        }
        catch (Exception) { }
        finally { sweepingArchives = false; }
    }

    private async Task RestoreLastHandoff()
    {
        try
        {
            Dictionary<string, object> result = await Task.Run(delegate
            {
                return bridge.Command(new[] { "progress", "--host", "codex" });
            });
            string id = OverlayAppearance.Text(result, "source_id");
            if (!IsDisposed && lastHandoff == null && id.Length != 0)
                lastHandoff = new Dictionary<string, object> {
                    { "id", id }, { "title", OverlayAppearance.Text(result, "source_title") }, { "delivery", result },
                    { "next_title", OverlayAppearance.Text(result, "title") }
                };
        }
        catch (Exception) { }
    }

    private void OpenLastHandoff()
    {
        if (dock == null || dock.Host.Kind != "codex" || confirm != null || lastHandoff == null) return;
        ShowConfirmation(lastHandoff, "regular", false);
    }

    private async void OpenConfirm(string mode, bool preview)
    {
        await OpenConfirmAndWait(mode, preview);
    }

    private async Task OpenConfirmAndWait(string mode, bool preview)
    {
        if (confirm != null)
        {
            if (dock != null && confirm.IsAnchoredTo(dock.Host) && (confirm.ClosingVisually || !confirm.Visible))
                confirm.Reveal();
            else if (confirm.Visible && !confirm.Creating) confirm.Dismiss();
            return;
        }
        if (dock == null || awaitingStableTitle || selecting || checkingSource || changingMarker) return;
        if (dock.Host.Kind == "codex" && OverlayAppearance.Text(snapshot, "resolution") == "choose")
        {
            PickSource(mode, preview);
            return;
        }
        if (!CanExecute)
        {
            nextStatus = DateTime.MinValue;
            if (!fetching) RefreshStatus();
            return;
        }
        HostSignal original = dock.Host;
        long originalRevision = chatRevision;
        checkingSource = true;
        try
        {
            if (dailyWriting && dailyIdle != null) await dailyIdle.Task;
            if (!CurrentChat(original, originalRevision)) return;
            if (dailySnapshotRevision != dailyRevision)
            {
                long preferenceRevision = dailyRevision;
                var fresh = await Task.Run(delegate
                {
                    var status = bridge.Status(original);
                    return original.StillShowingChat() ? status : null;
                });
                if (!CurrentChat(original, originalRevision) || Native.GetForegroundWindow() != original.Window) return;
                if (fresh == null || OverlayAppearance.Text(fresh, "ok") != "True")
                {
                    notices.Show("无法读取最新交接设置，请重试。", this, 3000);
                    return;
                }
                AcceptDailyStatus(fresh, preferenceRevision);
                UpdateStatus(fresh);
            }
            if (!await Task.Run(delegate { return original.StillShowingChat(); }) ||
                !CurrentChat(original, originalRevision) || Native.GetForegroundWindow() != original.Window)
            {
                nextProbe = DateTime.MinValue;
                return;
            }
        }
        catch (Exception) { return; }
        finally { checkingSource = false; }
        if (!CanExecute || confirm != null) return;
        string id = OverlayAppearance.Text(snapshot, "id");
        var cached = OverlayAppearance.Map(lastHandoff, "delivery");
        if (!preview && mode == "regular" && dock.Host.Kind == "codex" &&
            OverlayAppearance.Text(cached, "source_id") == id &&
            OverlayAppearance.Text(cached, "ok") == "True" &&
            OverlayAppearance.Text(cached, "ready") == "False")
        {
            HostSignal host = dock.Host;
            long revision = chatRevision;
            selecting = true;
            Dictionary<string, object> progress = null;
            bool unchanged = false;
            bool progressFailed = false;
            try
            {
                progress = await Task.Run(delegate
                {
                    try { return bridge.Command(new[] { "progress", "--host", "codex" }); }
                    finally { unchanged = host.StillShowingChat(); }
                });
            }
            catch (Exception) { progressFailed = true; }
            finally { selecting = false; }
            if (!CurrentChat(host, revision) || confirm != null || Native.GetForegroundWindow() != host.Window ||
                OverlayAppearance.Text(snapshot, "id") != id) return;
            if (progressFailed || OverlayAppearance.Text(progress, "ok") != "True")
            {
                notices.Show("暂时读不到交接进度，请稍后重试。", this, 3000);
                return;
            }
            if (!unchanged) return;
            if (OverlayAppearance.Text(progress, "ok") == "True" &&
                OverlayAppearance.Text(progress, "source_id") == id)
            {
                var recovered = new Dictionary<string, object>(snapshot);
                recovered["delivery"] = progress;
                lastHandoff = recovered;
                if (OverlayAppearance.Text(progress, "ready") == "False")
                {
                    ShowConfirmation(recovered, mode, false);
                    return;
                }
            }
        }
        ShowConfirmation(snapshot, mode, preview);
    }

    private void PickSource(string mode, bool preview)
    {
        System.Collections.IList rows = OverlayAppearance.List(snapshot, "candidates");
        if (rows == null || rows.Count == 0) return;
        HideHover();
        foreach (ToolStripItem old in sources.Items.Cast<ToolStripItem>().ToArray()) old.Dispose();
        sources.Items.Add("选择原会话（请核对目录）").Enabled = false;
        sources.Items.Add(new ToolStripSeparator());
        HostSignal host = dock.Host;
        long revision = chatRevision;
        foreach (object entry in rows)
        {
            var candidate = entry as Dictionary<string, object>;
            string id = OverlayAppearance.Text(candidate, "id");
            if (id.Length == 0) continue;
            string cwd = OverlayAppearance.Text(candidate, "cwd");
            string name = OverlayAppearance.Text(candidate, "display_title");
            string suffix = id.Substring(Math.Max(0, id.Length - 8));
            long updated;
            string stamp = "";
            if (long.TryParse(OverlayAppearance.Text(candidate, "updated_at"), out updated) && updated > 0 && updated < 10000000000L)
                stamp = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddSeconds(updated).ToLocalTime().ToString("MM-dd HH:mm") + "  ·  ";
            string label = name.Length > 28 ? name.Substring(0, 27) + "…" : name;
            string path = cwd.Length > 36 ? "…" + cwd.Substring(cwd.Length - 35) : cwd;
            if (label.Length == 0) label = "未命名会话";
            if (path.Length == 0) path = "目录未知";
            var item = sources.Items.Add((label + "  ·  " + path + "  ·  " + stamp + suffix).Replace("&", "&&"));
            item.ToolTipText = name + "\n" + cwd + "\n" + id;
            item.Click += async delegate
            {
                selecting = true;
                try
                {
                    var result = await Task.Run(delegate
                    {
                        var status = bridge.Command(new[] { "status", "--host", "codex", "--id=" + id });
                        return host.StillShowingChat() ? status : null;
                    });
                    if (result == null || !CurrentChat(host, revision) || Native.GetForegroundWindow() != host.Window) return;
                    if (OverlayAppearance.Text(result, "id") != id || OverlayAppearance.Text(result, "cwd") != cwd ||
                        OverlayAppearance.Text(result, "project_id") != OverlayAppearance.Text(candidate, "project_id") ||
                        OverlayAppearance.Text(result, "title") != name)
                    {
                        notices.Show("原会话已变化，请重新选择。", this, 3000);
                        nextStatus = DateTime.MinValue;
                        return;
                    }
                    ShowConfirmation(result, mode, preview);
                }
                catch (Exception) { if (!IsDisposed && Visible) notices.Show("无法核对原会话，请重试。", this, 3000); }
                finally { selecting = false; }
            };
        }
        sources.Show(Cursor.Position);
    }

    private void ShowConfirmation(Dictionary<string, object> data, string mode, bool preview)
    {
        HideHover();
        confirmOpenedAt = DateTime.UtcNow;
        confirm = new ConfirmCard(dock, data, bridge, mode);
        confirm.DeliveryResult += delegate(Dictionary<string, object> result)
        {
            lastHandoff = new Dictionary<string, object>(data);
            lastHandoff["delivery"] = result;
        };
        confirm.FormClosed += delegate { confirm = null; nextStatus = DateTime.MinValue; };
        confirm.Reveal();
        confirm.Activate();
        Native.SetForegroundWindow(confirm.Handle);
        if (preview) confirm.BeginPreview();
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            timer.Dispose();
            restartRequest.Dispose();
            menu.Dispose();
            sources.Dispose();
            notices.Dispose();
            HideHover();
            if (confirm != null) confirm.Dispose();
        }
        base.Dispose(disposing);
    }
}

internal sealed class Bridge : IDisposable
{
    private const string ProgressPrefix = "HANDOFF_PROGRESS ";
    private readonly string python, script;
    private readonly object gate = new object();
    private Process statusProcess;
    private bool disposed;

    internal Bridge(string python, string script) { this.python = python; this.script = script; }

    internal static string Quote(string value)
    {
        StringBuilder quoted = new StringBuilder("\"");
        int slashes = 0;
        foreach (char character in value)
        {
            if (character == '\\') { slashes++; continue; }
            quoted.Append('\\', character == '"' ? slashes * 2 + 1 : slashes);
            quoted.Append(character);
            slashes = 0;
        }
        quoted.Append('\\', slashes * 2).Append('"');
        return quoted.ToString();
    }

    private Process Start(IEnumerable<string> args, bool input, Action<Dictionary<string, object>> progress = null,
                          TaskCompletionSource<bool> stderrClosed = null)
    {
        string arguments = "-B -X utf8 " + Quote(script) + " " + string.Join(" ", args.Select(Quote));
        ProcessStartInfo info = new ProcessStartInfo(python, arguments) {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true,
            RedirectStandardError = true, RedirectStandardInput = input, StandardOutputEncoding = Encoding.UTF8
        };
        info.EnvironmentVariables["CODEX_HANDOFF_SIDEBAR_PROBE"] = Application.ExecutablePath;
        Process process = Process.Start(info);
        process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs entry)
        {
            if (entry.Data == null)
            {
                if (stderrClosed != null) stderrClosed.TrySetResult(true);
                return;
            }
            if (progress == null || !entry.Data.StartsWith(ProgressPrefix, StringComparison.Ordinal)) return;
            try
            {
                var update = Parse(entry.Data.Substring(ProgressPrefix.Length));
                if (update != null) progress(update);
            }
            catch (ArgumentException) { }
            catch (InvalidOperationException) { }
        }; // Drain diagnostics without logging private chat data.
        process.BeginErrorReadLine();
        return process;
    }

    private static Dictionary<string, object> Parse(string json)
    {
        if (string.IsNullOrEmpty(json)) throw new IOException("Bridge returned no JSON");
        return new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json);
    }

    internal Dictionary<string, object> Status(HostSignal host)
    {
        lock (gate)
        {
            if (disposed) throw new ObjectDisposedException("Bridge");
            try
            {
                if (statusProcess == null || statusProcess.HasExited)
                {
                    StopStatus();
                    statusProcess = Start(new[] { "serve-status" }, true);
                }
                var requestData = new Dictionary<string, object> { { "host", host.Kind }, { "title", host.Title } };
                if (host.Kind == "codex") requestData.Add("chat_header", host.ChatHeader);
                string request = new JavaScriptSerializer().Serialize(requestData);
                // Stream ASCII JSON so redirected stdin is independent of the Windows code page.
                StringBuilder ascii = new StringBuilder();
                foreach (char c in request) ascii.Append(c > 127 ? string.Format("\\u{0:x4}", (int)c) : c.ToString());
                statusProcess.StandardInput.WriteLine(ascii.ToString());
                statusProcess.StandardInput.Flush();
                Task<string> read = statusProcess.StandardOutput.ReadLineAsync();
                if (!read.Wait(25000)) throw new TimeoutException();
                return Parse(read.Result);
            }
            catch { StopStatus(); throw; }
        }
    }

    internal static void AddTitleArguments(List<string> args, HostSignal host, Dictionary<string, object> source)
    {
        if (host.Kind != "codex" || OverlayAppearance.Text(source, "resolution") != "title") return;
        args.Add("--host-title=" + host.Title);
        if (host.ChatHeader) args.Add("--chat-header");
    }

    internal Dictionary<string, object> Command(IEnumerable<string> args, Action<Dictionary<string, object>> progress = null)
    {
        var stderrClosed = progress == null ? null : new TaskCompletionSource<bool>();
        using (Process process = Start(args, false, progress, stderrClosed))
        {
            Task<string> read = process.StandardOutput.ReadToEndAsync();
            if (!process.WaitForExit(150000) || !read.Wait(3000))
            {
                if (!process.HasExited) process.Kill();
                throw new TimeoutException();
            }
            if (stderrClosed != null) stderrClosed.Task.Wait(1000);
            return Parse(read.Result);
        }
    }

    private void StopStatus()
    {
        if (statusProcess == null) return;
        try { if (!statusProcess.HasExited) statusProcess.Kill(); }
        catch (InvalidOperationException) { }
        statusProcess.Dispose();
        statusProcess = null;
    }

    public void Dispose()
    {
        lock (gate) { disposed = true; StopStatus(); }
    }
}

internal sealed class UsageCard : HandoffCard
{
    private const int CardWidth = 392, CardHeight = 450;
    private readonly EventHandler refresh;
    private Dictionary<string, object> data;
    private readonly List<Dictionary<string, object>> periods = new List<Dictionary<string, object>>();
    private readonly List<KeyValuePair<RectangleF, Action>> hits = new List<KeyValuePair<RectangleF, Action>>();
    private string selected = "", selectedRange = "", error = "";
    private bool loading;
    private int detailPage, modelIndex, periodPage, notePage;
    private PointF hoverPoint = new PointF(-1, -1);
    internal UsageCard(Dock dock, EventHandler refresh) : base(dock, true, CardHeight, CardWidth)
    {
        this.refresh = refresh;
        Text = AccessibleName = "Token 用量";
        Place(dock, CardWidth, CardHeight, CardScale, 14);
    }
    internal void ShowUsage(Dictionary<string, object> usage, bool loading, string error)
    {
        this.loading = loading; this.error = error ?? "";
        if (usage != null)
        {
            string modelName = ""; var oldModels = Models(Find(selected));
            if (modelIndex >= 0 && modelIndex < oldModels.Count) modelName = T(oldModels[modelIndex], "model");
            data = usage; periods.Clear();
            var rows = OverlayAppearance.List(usage, "periods");
            if (rows != null) foreach (object value in rows)
            {
                var row = value as Dictionary<string, object>;
                if (row != null) periods.Add(row);
            }
            var retained = Find(selected);
            // Historic keys rotate: never silently show another date under the selected key.
            bool historical = selected.StartsWith("previous", StringComparison.Ordinal) || (selected != "all_time" && T(retained, "label").Contains("历史")) || T(retained, "label").Contains("上个额度");
            if (retained == null || selected == "all_time" && T(retained, "has_data") == "False" || historical && T(retained, "range") != selectedRange) selected = "";
            var newModels = Models(Find(selected));
            int retainedModel = newModels.FindIndex(delegate(Dictionary<string, object> model) { return T(model, "model") == modelName; });
            modelIndex = retainedModel >= 0 ? retainedModel : 0;
            modelIndex = Math.Min(modelIndex, Math.Max(0, Models(Find(selected)).Count - 1));
            int displayedCount = periods.Count(delegate(Dictionary<string, object> row) { return T(row, "key") != "all_time"; }) + (Find("session") == null ? 1 : 0);
            periodPage = Math.Min(periodPage, Math.Max(0, (displayedCount - 1) / 5));
        }
        Invalidate();
    }
    private static string T(Dictionary<string, object> item, string key) { return OverlayAppearance.Text(item, key); }
    private static double? N(Dictionary<string, object> item, string key) { return OverlayAppearance.Number(item, key); }
    private static string Metric(Dictionary<string, object> item, string key, string suffix = "")
    {
        if (key != "tps" && key != "used_percent")
        {
            decimal exact;
            if (decimal.TryParse(T(item, key), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out exact))
                return exact.ToString("N0", System.Globalization.CultureInfo.InvariantCulture) + suffix;
        }
        double? n = N(item, key);
        return n.HasValue ? n.Value.ToString(key == "tps" || key == "used_percent" ? "0.#" : "N0", System.Globalization.CultureInfo.InvariantCulture) + suffix : "—";
    }
    private static string Compact(double? n)
    {
        if (!n.HasValue) return "—";
        double value = n.Value; string suffix = "";
        if (Math.Abs(value) >= 1000000000) { value /= 1000000000; suffix = "B"; }
        else if (Math.Abs(value) >= 1000000) { value /= 1000000; suffix = "M"; }
        else if (Math.Abs(value) >= 1000) { value /= 1000; suffix = "K"; }
        return value.ToString(suffix.Length > 0 ? "0.##" : "N0", System.Globalization.CultureInfo.InvariantCulture) + suffix;
    }
    private static string Rate(Dictionary<string, object> item) { return N(item, "samples") > 0 ? Metric(item, "tps") : "—"; }
    private Dictionary<string, object> Find(string key) { return periods.Find(delegate(Dictionary<string, object> row) { return T(row, "key") == key; }); }
    private static List<Dictionary<string, object>> Models(Dictionary<string, object> item)
    {
        var result = new List<Dictionary<string, object>>(); var rows = OverlayAppearance.List(item, "models");
        if (rows != null) foreach (object value in rows) { var row = value as Dictionary<string, object>; if (row != null) result.Add(row); }
        return result;
    }
    private static string Label(Dictionary<string, object> item)
    {
        if (T(item, "key") == "all_time") return "历史累计";
        string label = T(item, "label").Replace("（仅本线程）", "").Replace("当前额度周期", "本周期").Trim();
        if (T(item, "key").StartsWith("previous", StringComparison.Ordinal) || label.Contains("历史") || label.Contains("上个额度"))
        {
            var date = System.Text.RegularExpressions.Regex.Match(T(item, "range"), @"\d{2}-\d{2}");
            if (date.Success) return "历史 · " + date.Value;
        }
        return label;
    }
    private void Hit(RectangleF area, Action action) { hits.Add(new KeyValuePair<RectangleF, Action>(area, action)); }
    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e); PointF p = new PointF(e.X / CardScale, e.Y / CardScale);
        hoverPoint = p;
        Cursor = hits.Exists(delegate(KeyValuePair<RectangleF, Action> hit) { return hit.Key.Contains(p); }) ? Cursors.Hand : Cursors.Default;
        Invalidate();
    }
    protected override void OnMouseLeave(EventArgs e) { base.OnMouseLeave(e); hoverPoint = new PointF(-1, -1); Invalidate(); }
    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e); if (e.Button != MouseButtons.Left) return;
        PointF p = new PointF(e.X / CardScale, e.Y / CardScale);
        foreach (var hit in hits.ToArray()) if (hit.Key.Contains(p)) { hit.Value(); break; }
    }
    private static void Line(Graphics g, float y)
    {
        using (Pen pen = new Pen(OverlayAppearance.CardOutline, .75f)) g.DrawLine(pen, 16, y, CardWidth - 16, y);
    }
    private static void TextAt(Graphics g, string text, float x, float y, float width, float height = 20, float size = 12, bool bold = false, bool muted = false, bool right = false)
    {
        OverlayAppearance.CardLabel(g, text, new RectangleF(x, y, width, height), size,
            muted ? OverlayAppearance.CardMuted : OverlayAppearance.Ink,
            bold ? FontStyle.Bold : FontStyle.Regular, right ? StringAlignment.Far : StringAlignment.Near);
    }
    private static void NumberAt(Graphics g, string text, RectangleF area, float size)
    {
        using (Font font = new Font("Microsoft YaHei UI", size, FontStyle.Bold, GraphicsUnit.Pixel))
        {
            float measured = g.MeasureString(text, font, int.MaxValue, StringFormat.GenericTypographic).Width;
            OverlayAppearance.CardLabel(g, text, area, measured > area.Width ? Math.Max(8, size * area.Width / measured) : size, OverlayAppearance.Ink, FontStyle.Bold, StringAlignment.Far);
        }
    }
    private void Link(Graphics g, string text, RectangleF box, Action action, bool active = false)
    {
        if (active) OverlayAppearance.CardBox(g, box, 6, OverlayAppearance.CardTile, OverlayAppearance.CardOutline);
        OverlayAppearance.CardLabel(g, text, box, 12, active ? OverlayAppearance.Ink : OverlayAppearance.CardMuted,
            active ? FontStyle.Bold : FontStyle.Regular, StringAlignment.Center); Hit(box, action);
    }
    private static void Pair(Graphics g, string label, string value, int y)
    {
        TextAt(g, label, 16, y, 140, 24, muted: true);
        NumberAt(g, value, new RectangleF(158, y, 218, 24), 13);
    }
    private static void Wrap(Graphics g, string text, RectangleF area, float size = 12)
    {
        using (Font font = new Font("Microsoft YaHei UI", size, FontStyle.Regular, GraphicsUnit.Pixel))
        using (Brush brush = new SolidBrush(OverlayAppearance.CardMuted))
        using (StringFormat format = new StringFormat()) g.DrawString(text, font, brush, area, format);
    }
    protected override void OnPaint(PaintEventArgs e)
    {
        base.OnPaint(e); Graphics g = e.Graphics; g.ScaleTransform(CardScale, CardScale); hits.Clear();
        using (Pen pen = new Pen(OverlayAppearance.FocusInk, 1.4f))
        { g.DrawLine(pen, 17, 29, 17, 22); g.DrawLine(pen, 22, 29, 22, 17); g.DrawLine(pen, 27, 29, 27, 20); }
        TextAt(g, "Token 用量", 36, 12, 176, 23, 15, true);
        if (!loading) Link(g, error.Length > 0 ? "重试 ↻" : "刷新 ↻", new RectangleF(310, 12, 66, 26), delegate { if (refresh != null) refresh(this, EventArgs.Empty); });
        else TextAt(g, "读取中…", 300, 14, 76, 20, muted: true, right: true);
        string stamp = data == null ? "本机统计 · 账户额度快照" : "更新于 " + T(data, "as_of");
        TextAt(g, error.Length > 0 ? "读取失败 · " + (data == null ? "请重试" : "仍显示上次记录") : loading && data != null ? "正在重新读取 · 保留上次记录" : stamp, 16, 39, 360, 19, 11, muted: true);
        if (data == null || periods.Count == 0)
        {
            Line(g, 69);
            TextAt(g, loading ? "正在读取本机用量…" : error.Length > 0 ? "暂时读不到用量" : "暂无本机用量记录", 16, 88, 360, 25, 14, true);
            Wrap(g, loading ? "首次读取可能需要一点时间。" : error.Length > 0 ? "请点右上角重试。" : "有可用统计后，这里会显示周期与输出速度。", new RectangleF(16, 122, 360, 48));
            TextAt(g, "统计范围", 16, 194, 110, 24, muted: true); TextAt(g, "Token", 144, 194, 100, 24, muted: true, right: true); TextAt(g, "tok/s", 300, 194, 76, 24, muted: true, right: true);
            string[] emptyRows = { "本会话", "今天", "本周期", "历史周期" };
            for (int i = 0; i < emptyRows.Length; i++) { int y = 228 + i * 43; Line(g, y - 3); TextAt(g, emptyRows[i], 16, y, 120, 30, muted: true); TextAt(g, "—", 144, y, 100, 30, muted: true, right: true); TextAt(g, "—", 300, y, 76, 30, muted: true, right: true); }
            return;
        }
        if (selected.Length > 0 && Find(selected) != null) { DrawDetail(g, Find(selected)); return; }
        var lifetime = Find("all_time");
        bool recorded = lifetime != null && T(lifetime, "has_data") != "False" && N(lifetime, "total").HasValue;
        RectangleF lifetimeArea = new RectangleF(16, 65, 360, 66);
        OverlayAppearance.CardBox(g, lifetimeArea, 8, recorded && lifetimeArea.Contains(hoverPoint) ? Color.FromArgb(38, 44, 54) : OverlayAppearance.CardTile, Color.Empty);
        TextAt(g, recorded ? "历史累计 ›" : "历史累计", 27, 71, 96, 20, 12, true);
        TextAt(g, lifetime == null ? "尚未提供" : T(lifetime, "range"), 124, 71, 241, 20, 11, muted: true, right: true);
        NumberAt(g, recorded ? Metric(lifetime, "total") : "—", new RectangleF(27, 93, 289, 30), 19);
        TextAt(g, "Token", 324, 96, 41, 26, 12, muted: true, right: true);
        if (recorded) Hit(lifetimeArea, delegate { selected = "all_time"; selectedRange = T(lifetime, "range"); detailPage = modelIndex = notePage = 0; Invalidate(); });
        var current = Find("current");
        TextAt(g, "当前额度周期", 16, 139, 200, 22, 12, true);
        TextAt(g, Metric(current, "used_percent", "%") + (N(current, "used_percent").HasValue ? " 已用" : ""), 224, 138, 152, 24, 15, true, right: true);
        TextAt(g, current == null || T(current, "range").Length == 0 ? "额度周期暂未提供" : T(current, "range"), 16, 160, 360, 19, 11, muted: true);
        OverlayAppearance.CardBox(g, new RectangleF(16, 182, 360, 4), 2f, OverlayAppearance.CardTile, Color.Empty);
        double? percent = N(current, "used_percent");
        if (percent.HasValue && percent.Value > 0)
        {
            float fill = (float)(360 * Math.Max(0, Math.Min(100, percent.Value)) / 100);
            Color color = percent.Value >= 95 ? Color.FromArgb(239, 118, 91) : percent.Value >= 80 ? Color.FromArgb(228, 162, 22) : OverlayAppearance.CardBlue;
            OverlayAppearance.CardBox(g, new RectangleF(16, 182, Math.Max(1, fill), 4), Math.Min(2f, fill / 2), color, Color.Empty);
        }
        TextAt(g, "统计范围", 16, 189, 108, 22, 12, muted: true);
        TextAt(g, "Token", 128, 189, 102, 22, 12, muted: true, right: true);
        TextAt(g, "额度已用", 232, 189, 70, 22, 12, muted: true, right: true);
        TextAt(g, "tok/s", 310, 189, 66, 22, 12, muted: true, right: true);
        var ordered = new List<Dictionary<string, object>>();
        foreach (string key in new[] { "session", "today", "current" }) { var row = Find(key); if (row != null) ordered.Add(row); else if (key == "session") ordered.Add(new Dictionary<string, object> { { "key", "session" }, { "label", "本会话" } }); }
        ordered.AddRange(periods.Where(delegate(Dictionary<string, object> row) { return !new[] { "session", "today", "current", "all_time" }.Contains(T(row, "key")); }));
        int start = periodPage * 5;
        for (int i = start; i < Math.Min(start + 5, ordered.Count); i++)
        {
            var row = ordered[i]; int y = 214 + (i - start) * 36;
            RectangleF rowArea = new RectangleF(16, y, 360, 34);
            bool available = Find(T(row, "key")) != null;
            if (available && rowArea.Contains(hoverPoint)) OverlayAppearance.CardBox(g, rowArea, 6, OverlayAppearance.CardTile, Color.Empty);
            Line(g, y - 2);
            TextAt(g, Label(row), 16, y, 110, 32, 12, true);
            NumberAt(g, Compact(N(row, "total")), new RectangleF(128, y, 102, 32), 14);
            TextAt(g, Metric(row, "used_percent", "%"), 238, y, 64, 32, 12, right: true);
            TextAt(g, Rate(row), 310, y, 66, 32, 12, right: true);
            if (available) Hit(rowArea, delegate { selected = T(row, "key"); selectedRange = T(row, "range"); detailPage = modelIndex = notePage = 0; Invalidate(); });
        }
        int pages = Math.Max(1, (ordered.Count + 4) / 5);
        if (periodPage > 0) Link(g, "‹ 上一页", new RectangleF(16, 408, 88, 28), delegate { periodPage--; Invalidate(); });
        OverlayAppearance.CardLabel(g, (periodPage + 1) + " / " + pages, new RectangleF(148, 408, 96, 28), 12, OverlayAppearance.CardMuted, FontStyle.Regular, StringAlignment.Center);
        if (periodPage + 1 < pages) Link(g, "更多周期 ›", new RectangleF(274, 408, 102, 28), delegate { periodPage++; Invalidate(); });
    }
    private static List<string> NotePages(string note)
    {
        var pages = new List<string>(); string part = "";
        foreach (string sentence in System.Text.RegularExpressions.Regex.Split(note, @"(?<=[。；])"))
        {
            if (part.Length > 0 && part.Length + sentence.Length > 100) { pages.Add(part); part = ""; }
            part += sentence;
        }
        if (part.Length > 0) pages.Add(part);
        if (pages.Count == 0) pages.Add("");
        return pages;
    }
    private void DrawDetail(Graphics g, Dictionary<string, object> item)
    {
        Link(g, "‹ 概览", new RectangleF(16, 67, 66, 26), delegate { selected = ""; Invalidate(); });
        TextAt(g, Label(item), 94, 67, 282, 26, 14, true);
        TextAt(g, T(item, "range"), 16, 100, 360, 22, 12, muted: true);
        Line(g, 135);
        Link(g, "用量", new RectangleF(16, 145, 70, 28), delegate { detailPage = 0; Invalidate(); }, detailPage == 0);
        Link(g, "模型", new RectangleF(92, 145, 70, 28), delegate { detailPage = 1; Invalidate(); }, detailPage == 1);
        Link(g, T(item, "key") == "all_time" ? "统计说明" : "额度与说明", new RectangleF(168, 145, 108, 28), delegate { detailPage = 2; Invalidate(); }, detailPage == 2);
        if (detailPage == 2)
        {
            if (T(item, "key") == "all_time")
            {
                TextAt(g, "本机历史记录", 16, 188, 360, 25, 13, true);
                TextAt(g, "有效读数  " + Metric(item, "record_count") + " 条", 16, 222, 360, 24, 12, muted: true);
                TextAt(g, "统计起始  " + T(item, "range").Replace(" 至今", ""), 16, 252, 360, 24, 12, muted: true);
            }
            else
            {
                TextAt(g, "额度已用  " + Metric(item, "used_percent", "%"), 16, 188, 360, 25, 13, true);
                TextAt(g, "快照  " + (T(item, "snapshot").Length > 0 ? T(item, "snapshot") : "未提供"), 16, 222, 360, 24, 12, muted: true);
                TextAt(g, "重置  " + (T(item, "reset").Length > 0 ? T(item, "reset") : "不适用 / 未提供"), 16, 252, 360, 24, 12, muted: true);
            }
            Line(g, 289);
            string note = T(item, "key") == "all_time" ? "统计本机主会话、子会话和归档中的有效记录，已去重并排除自动审批。输入含缓存，输出含推理。输出速度取自有计时的样本。早期记录缺失或截断时，累计可能偏低。" : T(data, "note"); if (note.Length == 0) note = "本机 Token 来自已有记录；账户额度为日志快照。没有速度样本时显示 —。";
            var notes = NotePages(note); int pages = notes.Count; notePage = Math.Min(notePage, pages - 1);
            Wrap(g, notes[notePage], new RectangleF(16, 306, 360, 91), 12);
            if (notePage > 0) Link(g, "‹", new RectangleF(272, 408, 28, 26), delegate { notePage--; Invalidate(); });
            TextAt(g, (notePage + 1) + "/" + pages, 305, 408, 32, 26, 12, muted: true, right: true);
            if (notePage + 1 < pages) Link(g, "›", new RectangleF(348, 408, 28, 26), delegate { notePage++; Invalidate(); });
            return;
        }
        Dictionary<string, object> metrics = item;
        if (detailPage == 1)
        {
            var models = Models(item);
            if (models.Count == 0) { TextAt(g, "暂无模型样本", 16, 194, 360, 26, 13, muted: true); return; }
            modelIndex = Math.Max(0, Math.Min(modelIndex, models.Count - 1)); metrics = models[modelIndex];
            TextAt(g, T(metrics, "model"), 16, 186, 266, 28, 13, true);
            TextAt(g, (modelIndex + 1) + "/" + models.Count, 285, 186, 43, 28, 12, muted: true, right: true);
            if (modelIndex > 0) Link(g, "‹", new RectangleF(332, 186, 20, 28), delegate { modelIndex--; Invalidate(); });
            if (modelIndex + 1 < models.Count) Link(g, "›", new RectangleF(356, 186, 20, 28), delegate { modelIndex++; Invalidate(); });
        }
        else TextAt(g, "本机统计", 16, 186, 360, 28, 13, true);
        Pair(g, "合计 Token", Metric(metrics, "total"), 226);
        Pair(g, "输入（含缓存）", Metric(metrics, "input"), 260);
        Pair(g, "其中缓存", Metric(metrics, "cached"), 294);
        Pair(g, "输出（含推理）", Metric(metrics, "output"), 328);
        Pair(g, "输出 tok/s", Rate(metrics), 362);
        Pair(g, "速度样本", Metric(metrics, "samples"), 396);
    }
}

internal sealed class ConfirmCard : HandoffCard
{
    private int ContentWidth { get { return anchor.Host.Kind == "codex" ? UnifiedContentWidth : 348; } }
    private bool Large { get { return anchor.Host.Kind == "codex"; } }
    private readonly CheckBox delegation;
    private readonly Label delegationHint;
    private bool delegationManual;
    private readonly Dock anchor;
    private readonly Dictionary<string, object> source;
    private readonly Bridge bridge;
    private readonly Label evidenceLabel, feedback, titleLabel, modeLabel, targetLabel, originLabel, pathLabel;
    private readonly ToolTip details = new ToolTip();
    private readonly TextBox title, evidence;
    private readonly Panel evidenceFrame, modes;
    private readonly CardButton execute, preview, cancel, retry, regularMode, phaseMode, earlyMode;
    private readonly LinkLabel link, copyLink;
    private Form previewWindow;
    private readonly System.Windows.Forms.Timer progressTimer;
    private readonly System.Windows.Forms.Timer clockTimer;
    private readonly Stopwatch handoffClock = new Stopwatch();
    private string progressStage = "", progressStatus = "";
    private double? elapsedBeforeOpening;
    private double stageStartedAt;
    private int progressRow, progressOperation;
    private bool showProgress, stageAgeEstimated, receivedProgressMessage;
    private int ProgressHeight { get { return Large ? (progressStatus == "done" ? 64 : 88) : (progressStatus == "done" ? 72 : 104); } }
    private bool checkingProgress, progressComplete, openOnDelivery;
    internal event Action<Dictionary<string, object>> DeliveryResult;
    private string mode, url;
    private bool delivered, submitting;
    internal bool Busy { get; private set; }
    internal bool Creating { get { return submitting; } }
    internal bool IsAnchoredTo(HostSignal host) { return anchor.Host.SameChat(host); }
    internal bool KeepOpenOnSwitch { get { return delivered && !progressComplete; } }

    internal ConfirmCard(Dock anchor, Dictionary<string, object> source, Bridge bridge, string mode) : base(anchor, false, 486)
    {
        this.anchor = anchor;
        this.source = source;
        this.bridge = bridge;
        if (Large) Font = new Font("Microsoft YaHei UI", BodyText * CardScale, FontStyle.Regular, GraphicsUnit.Pixel);
        AutoScroll = true;
        string origin = OverlayAppearance.Text(source, "title");
        string path = OverlayAppearance.Text(source, "cwd");
        string resolution = OverlayAppearance.Text(source, "resolution");
        string originHint = resolution == "id" ? "手选 · " : resolution == "recent" ? "最近活跃 · " : "";
        originLabel = ReadableLabel("原会话　" + originHint + (origin.Length > 0 ? origin : "标题未知"));
        pathLabel = ReadableLabel("目录　　" + (path.Length > 0 ? path : "未提供"));
        details.SetToolTip(originLabel, origin);
        details.SetToolTip(pathLabel, path);
        titleLabel = ReadableLabel("新会话标题");
        modeLabel = ReadableLabel("交接方式");
        targetLabel = ReadableLabel("");
        targetLabel.ForeColor = OverlayAppearance.Ink;
        targetLabel.Font = new Font(Font, Large ? FontStyle.Regular : FontStyle.Bold);
        targetLabel.Visible = false;
        Panel titleFrame = InputFrame(OverlayAppearance.Text(source, "next_title"), titleLabel.Text, false, out title);
        Controls.AddRange(new Control[] { originLabel, pathLabel, titleLabel, titleFrame, modeLabel, targetLabel });
        Arrange(originLabel, 16, 43, ContentWidth, 22);
        Arrange(pathLabel, 16, 65, ContentWidth, 22);
        string tail = path;
        int pathWidth = Dip(ContentWidth) - 8;
        if (Large)
            using (Graphics measure = CreateGraphics())
                while (tail.Length > 1 && measure.MeasureString("目录　　…" + tail, pathLabel.Font, int.MaxValue, StringFormat.GenericTypographic).Width > pathWidth)
                    tail = tail.Substring(char.IsSurrogatePair(tail, 0) ? 2 : 1);
        else
            while (tail.Length > 1 && TextRenderer.MeasureText("目录　　…" + tail, pathLabel.Font).Width > pathWidth)
                tail = tail.Substring(char.IsSurrogatePair(tail, 0) ? 2 : 1);
        if (tail.Length < path.Length) pathLabel.Text = "目录　　…" + tail;
        Arrange(titleLabel, 16, 98, ContentWidth, 20);
        Arrange(titleFrame, 16, 121, ContentWidth, 33);
        Arrange(modeLabel, 16, 165, ContentWidth, 20);

        modes = new Panel { BackColor = OverlayAppearance.CardSurface };
        Controls.Add(modes);
        Arrange(modes, 16, 188, ContentWidth, 32);
        regularMode = Action("常规", delegate { SetMode("regular"); }, segment: true);
        phaseMode = Action("阶段收尾", delegate { SetMode("phase_close"); }, segment: true);
        earlyMode = Action("提前止损", delegate { SetMode("early_stop"); }, segment: true);
        modes.Controls.AddRange(new Control[] { regularMode, phaseMode, earlyMode });
        Arrange(regularMode, 0, 0, 112, 32);
        Arrange(phaseMode, 118, 0, 112, 32);
        Arrange(earlyMode, 236, 0, 112, 32);

        delegation = new DelegationSwitch(CardScale) { Text = "由 Sol 执行", ForeColor = OverlayAppearance.Ink,
            Checked = OverlayAppearance.Text(source, "delegation") == "True", Visible = Large };
        delegationHint = ReadableLabel("");
        if (Large) { ((ConfirmText)delegationHint).Wrap = true; ((ConfirmText)delegationHint).TextDip = SecondaryText; }
        delegationHint.Visible = Large;
        UpdateDelegationHint(false);
        delegation.CheckedChanged += delegate { delegationManual = true; UpdateDelegationHint(true); ResizeCard(); };
        Controls.AddRange(new Control[] { delegation, delegationHint });
        if (Large)
        {
            LayoutInputs();
            using (System.Drawing.Drawing2D.GraphicsPath shape = OverlayAppearance.Rounded(new RectangleF(0, 0, modes.Width, modes.Height), Dip(10)))
                modes.Region = new Region(shape);
            modes.Paint += delegate(object sender, PaintEventArgs e)
            {
                e.Graphics.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
                OverlayAppearance.CardBox(e.Graphics, new RectangleF(.5f, .5f, modes.Width - 1, modes.Height - 1), Dip(5), OverlayAppearance.CardSurface, OverlayAppearance.CardOutline);
            };
        }

        evidenceLabel = ReadableLabel("试过哪些方案、为何放弃、下一步怎么验证");
        evidenceFrame = InputFrame("", evidenceLabel.Text, true, out evidence);
        preview = Action("预览文档", async delegate { await Run(true); });
        cancel = Action("取消", delegate { if (!Creating) Dismiss(); });
        execute = Action("创建并交接", async delegate { await Run(false); }, primary: true);
        retry = Action("继续交接", async delegate { await Run(false, true); }, primary: true);
        retry.Visible = false;
        Controls.Add(retry);
        feedback = ReadableLabel("");
        if (Large) ((ConfirmText)feedback).Wrap = true;
        feedback.Visible = false;
        link = Large ? (LinkLabel)new ConfirmLink(CardScale) : new LinkLabel();
        copyLink = Large ? (LinkLabel)new ConfirmLink(CardScale) : new LinkLabel();
        link.Text = "打开新会话";
        copyLink.Text = "复制链接";
        link.LinkColor = copyLink.LinkColor = OverlayAppearance.FocusInk;
        link.ActiveLinkColor = copyLink.ActiveLinkColor = OverlayAppearance.Ink;
        link.Visible = copyLink.Visible = false;
        Controls.AddRange(new Control[] { evidenceLabel, evidenceFrame, preview, cancel, execute, feedback, link, copyLink });
        link.LinkClicked += delegate
        {
            if (!TryOpenHandoffLink()) ShowMessage("无法打开链接，可以复制后使用");
        };
        copyLink.LinkClicked += delegate { if (Copy(url)) ShowMessage("已复制新会话链接"); };
        KeyPreview = true;
        KeyDown += delegate(object sender, KeyEventArgs args)
        {
            if (args.KeyCode != Keys.Escape) return;
            args.SuppressKeyPress = true;
            if (!submitting) Dismiss();
        };
        FormClosed += delegate
        {
            if (previewWindow != null) previewWindow.Close();
        };
        progressTimer = new System.Windows.Forms.Timer { Interval = 2000 };
        progressTimer.Tick += async delegate { await RefreshProgress(); };
        clockTimer = new System.Windows.Forms.Timer { Interval = 1000 };
        clockTimer.Tick += delegate { InvalidateProgress(); };
        Disposed += delegate { progressTimer.Dispose(); clockTimer.Dispose(); details.Dispose(); };
        SetMode(mode);
        ActiveControl = title;
        Dictionary<string, object> previous = OverlayAppearance.Map(source, "delivery");
        if (previous != null)
        {
            delivered = true;
            HideCompletedControls();
            DisplayProgress(previous, "正在读取交接进度…");
            if (!progressComplete) progressTimer.Start();
        }
    }

    private void UpdateDelegationHint(bool manual)
    {
        string kind = manual ? "manual" : OverlayAppearance.Text(source, "delegation_source");
        string origin = kind == "chat" ? "来自聊天" : kind == "inherited" ? "沿用" : kind == "manual" ? "手动（仅本次）" : kind == "session" ? "当前会话" : "默认";
        delegationHint.Text = origin + " · " + (delegation.Checked
            ? "新会话由 Astra 规划和复核，Sol 6.1 中档执行。"
            : "当前模型独立完成，不派发子智能体。");
    }

    private void LayoutInputs()
    {
        Arrange(originLabel, 16, 43, ContentWidth, UnifiedLineHeight);
        Arrange(pathLabel, 16, 64, ContentWidth, UnifiedLineHeight);
        Arrange(titleLabel, 16, 93, ContentWidth, UnifiedLineHeight);
        Arrange(title.Parent, 16, 116, ContentWidth, 30);
        Arrange(modeLabel, 16, 154, ContentWidth, UnifiedLineHeight);
        Arrange(modes, 16, 177, ContentWidth, 26);
        Arrange(regularMode, 2, 2, 108, 22);
        Arrange(phaseMode, 110, 2, 108, 22);
        Arrange(earlyMode, 218, 2, 108, 22);
        regularMode.Joined = phaseMode.Joined = earlyMode.Joined = true;
        regularMode.TextDip = phaseMode.TextDip = earlyMode.TextDip = SecondaryText;
    }

    private Label ReadableLabel(string text)
    {
        Label label = Large ? (Label)new ConfirmText(CardScale) : new Label();
        label.Text = text;
        label.ForeColor = OverlayAppearance.CardMuted;
        label.AutoEllipsis = true;
        label.UseMnemonic = false;
        return label;
    }

    private Panel InputFrame(string value, string label, bool multiline, out TextBox field)
    {
        Color inputColor = OverlayAppearance.CardTile;
        Panel panel = new Panel { BackColor = OverlayAppearance.CardSurface };
        TextBox box = new TextBox { Text = value, AccessibleName = label, Multiline = multiline,
            MaxLength = multiline ? 4000 : 160, BackColor = inputColor, ForeColor = OverlayAppearance.Ink,
            BorderStyle = BorderStyle.None, ScrollBars = multiline ? ScrollBars.Vertical : ScrollBars.None };
        panel.Controls.Add(box);
        panel.Paint += delegate(object sender, PaintEventArgs args)
        {
            args.Graphics.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            OverlayAppearance.CardBox(args.Graphics, new RectangleF(.5f, .5f, panel.Width - 1, panel.Height - 1),
                                      Dip(8), inputColor, box.Focused ? OverlayAppearance.FocusInk : OverlayAppearance.CardOutline);
        };
        box.GotFocus += delegate { panel.Invalidate(); };
        box.LostFocus += delegate { panel.Invalidate(); };
        panel.Resize += delegate
        {
            int margin = Dip(10);
            int height = multiline ? Math.Max(0, panel.Height - Dip(12)) : box.PreferredHeight;
            box.Bounds = new Rectangle(margin, (panel.Height - height) / 2, Math.Max(0, panel.Width - 2 * margin), height);
        };
        field = box;
        return panel;
    }

    private CardButton Action(string label, EventHandler handler, bool primary = false, bool segment = false)
    {
        CardButton button = new CardButton(label, CardScale, primary, segment);
        if (Large) button.TextDip = BodyText;
        button.Click += handler;
        return button;
    }

    protected override void OnPaint(PaintEventArgs args)
    {
        base.OnPaint(args);
        Graphics g = args.Graphics;
        g.TranslateTransform(AutoScrollPosition.X, AutoScrollPosition.Y);
        g.ScaleTransform(CardScale, CardScale);
        Dictionary<string, object> health = OverlayAppearance.Map(source, "health");
        string heading = delivered || submitting && showProgress ? "交接进度" : "确认交接";
        if (Large)
        {
            PaintHeading(g, heading, showProgress && progressStatus == "done" ? Color.FromArgb(134, 218, 175) : OverlayAppearance.FocusInk);
            using (Pen divider = new Pen(OverlayAppearance.CardOutline)) g.DrawLine(divider, 16, 42, ContentWidth + 16, 42);
        }
        else OverlayAppearance.CardLabel(g, heading, new RectangleF(16, 12, 202, 24), 16, OverlayAppearance.Ink, FontStyle.Bold);
        if (!delivered)
        {
            string tokens = OverlayAppearance.Tokens(OverlayAppearance.Number(health, "current_input_tokens"));
            string percent = OverlayAppearance.ContextPercent(health);
            var readings = new[] { tokens, percent }.Where(delegate(string value) { return value != "—"; });
            string usage = string.Join(" · ", readings);
            if (usage.Length > 0)
                OverlayAppearance.CardLabel(g, "上下文 " + usage, new RectangleF(Large ? 174 : 156, Large ? 13 : 14, Large ? 170 : 208, Large ? 21 : 24),
                    Large ? SecondaryText : 12, OverlayAppearance.CardMuted, FontStyle.Regular, StringAlignment.Far);
        }
        if (showProgress)
        {
            double elapsed = handoffClock.Elapsed.TotalSeconds;
            OverlayAppearance.DrawHandoffProgress(g, new RectangleF(16, progressRow, ContentWidth, ProgressHeight),
                HandoffStep(progressStage), progressStatus, elapsedBeforeOpening.HasValue ? elapsedBeforeOpening + elapsed : null,
                progressStage.Length > 0 ? (double?)Math.Max(0, elapsed - stageStartedAt) : null, stageAgeEstimated, Large);
        }
    }

    protected override void OnShown(EventArgs args)
    {
        base.OnShown(args);
        if (!delivered) title.Select(title.TextLength, 0);
    }

    private void SetMode(string value)
    {
        mode = value;
        regularMode.Selected = mode == "regular";
        phaseMode.Selected = mode == "phase_close";
        earlyMode.Selected = mode == "early_stop";
        modes.Invalidate(true);
        evidenceFrame.Visible = evidenceLabel.Visible = mode == "early_stop";
        ResizeCard();
    }

    private void ResizeCard()
    {
        AutoScrollPosition = Point.Empty;
        int row = Large ? 215 : 231;
        if (delivered || submitting && showProgress)
        {
            Arrange(targetLabel, 16, Large ? 43 : 42, ContentWidth, Large ? UnifiedLineHeight : 24);
            Arrange(originLabel, 16, Large ? 64 : 71, ContentWidth, Large ? UnifiedLineHeight : 20);
            row = Large ? 94 : 98;
        }
        else if (mode == "early_stop")
        {
            Arrange(evidenceLabel, 16, row, ContentWidth, Large ? UnifiedLineHeight : 20);
            Arrange(evidenceFrame, 16, row + 23, ContentWidth, Large ? 60 : 56);
            row += Large ? 95 : 89;
        }
        if (Large && !delivered && !submitting)
        {
            Arrange(delegation, 16, row, ContentWidth, 24);
            int hintHeight;
            using (Graphics measure = CreateGraphics())
                hintHeight = Math.Max(20, (int)Math.Ceiling(((ConfirmText)delegationHint).MeasureWrapped(measure, Dip(ContentWidth)).Height / CardScale) + 2);
            Arrange(delegationHint, 16, row + 25, ContentWidth, hintHeight);
            row += 25 + hintHeight + 9;
        }
        if (showProgress)
        {
            progressRow = row;
            row += ProgressHeight + 10;
        }
        if (delivered || feedback.Text.Length > 0)
        {
            int linesHeight;
            if (Large)
                using (Graphics measure = CreateGraphics())
                    linesHeight = Math.Min(126, Math.Max(22, (int)Math.Ceiling(((ConfirmText)feedback).MeasureWrapped(measure, Dip(ContentWidth)).Height / CardScale) + 3));
            else
            {
                Size measured = TextRenderer.MeasureText(feedback.Text, feedback.Font, new Size(Dip(ContentWidth), int.MaxValue), TextFormatFlags.WordBreak | TextFormatFlags.NoPrefix);
                linesHeight = Math.Min(126, Math.Max(22, (int)Math.Ceiling(measured.Height / CardScale) + 3));
            }
            Arrange(feedback, 16, row, ContentWidth, linesHeight);
            row += linesHeight + 10;
        }
        if (delivered)
        {
            Arrange(link, 16, row + 6, Large ? 82 : 100, Large ? 24 : 23);
            Arrange(copyLink, Large ? 103 : 117, row + 6, Large ? 64 : 75, Large ? 24 : 23);
            Arrange(retry, Large ? 174 : 198, row, Large ? 88 : 94, Large ? 30 : 32);
            Arrange(cancel, Large ? 270 : 298, row, Large ? 74 : 66, Large ? 30 : 32);
        }
        else
        {
            Arrange(preview, 16, row, Large ? 88 : 91, Large ? 30 : 32);
            Arrange(cancel, Large ? 152 : 159, row, Large ? 80 : 93, Large ? 30 : 32);
            Arrange(execute, Large ? 240 : 261, row, Large ? 104 : 103, Large ? 30 : 32);
        }
        int fullHeight = row + 46;
        Place(AnchorDock, ContentWidth + 32, fullHeight, CardScale, 14);
        int maxHeight = Screen.FromRectangle(anchor.Bounds).WorkingArea.Height - Dip(12);
        AutoScrollMinSize = new Size(0, Dip(fullHeight));
        if (Height > maxHeight) { Height = maxHeight; Top = Screen.FromRectangle(anchor.Bounds).WorkingArea.Top + Dip(6); }
        Invalidate();
    }

    internal bool HasFocusWindow(IntPtr window)
    {
        return window == Handle || (previewWindow != null && previewWindow.IsHandleCreated && window == previewWindow.Handle);
    }

    internal bool HasPoint(Point point)
    {
        return Bounds.Contains(point) || (previewWindow != null && previewWindow.Bounds.Contains(point));
    }

    internal async void BeginPreview() { await Run(true); }

    private List<string> Arguments(bool onlyPreview, bool retryOnly)
    {
        List<string> args = new List<string> { onlyPreview ? "preview" : "execute", "--host",
            anchor.Host.Kind, "--id=" + OverlayAppearance.Text(source, "id") };
        string token = OverlayAppearance.Text(source, "source_token");
        if (token.Length > 0) args.Add("--source-token=" + token);
        if (retryOnly)
        {
            args.Add("--retry-only");
            return args;
        }
        if (Large && delegationManual) args.Add("--delegation=" + (delegation.Checked ? "on" : "off"));
        args.Add("--target-title=" + title.Text.Trim());
        Bridge.AddTitleArguments(args, anchor.Host, source);
        string trigger = mode;
        if (trigger == "regular")
        {
            string healthTrigger = OverlayAppearance.Text(OverlayAppearance.Map(source, "health"), "trigger_type");
            if (healthTrigger == "post_compaction_high" || healthTrigger == "compaction_count") trigger = healthTrigger;
        }
        args.Add("--trigger-type=" + trigger);
        if (mode == "early_stop") args.Add("--excluded-attempts=" + evidence.Text);
        return args;
    }

    private async Task Run(bool onlyPreview, bool retryOnly = false)
    {
        if (Busy || (delivered && !retryOnly)) return;
        if (!retryOnly && string.IsNullOrWhiteSpace(title.Text)) { ShowMessage("请输入新会话标题"); return; }
        Busy = true;
        submitting = !onlyPreview;
        cancel.Enabled = !submitting;
        if (submitting && retryOnly) retry.Text = retry.AccessibleName = "正在继续…";
        if (submitting && !retryOnly) execute.Text = execute.AccessibleName = "交接中…";
        delegation.Enabled = false;
        retry.Enabled = execute.Enabled = preview.Enabled = title.Enabled = evidence.Enabled = modes.Enabled = false;
        bool streamProgress = submitting && anchor.Host.Kind == "codex";
        int operation = ++progressOperation;
        List<string> arguments = Arguments(onlyPreview, retryOnly);
        if (streamProgress) BeginProgress(retryOnly);
        else
        {
            bool clearProgress = onlyPreview && showProgress;
            if (clearProgress)
            {
                showProgress = false;
                progressStage = progressStatus = "";
                handoffClock.Reset();
                clockTimer.Stop();
            }
            UpdateMessage(onlyPreview ? "正在生成预览…" : "正在创建新会话并完成首轮确认…", clearProgress);
        }
        if (streamProgress) arguments.Add("--progress-events");
        try
        {
            if (!retryOnly)
            {
                bool unchanged = await Task.Run(delegate { return anchor.Host.StillShowingChat(); });
                if (IsDisposed) return;
                if (!unchanged || !HasFocusWindow(Native.GetForegroundWindow()) ||
                    OverlayAppearance.Text(source, "source_token").Length == 0)
                {
                    if (streamProgress) PauseProgress("blocked");
                    ShowMessage("无法确认原会话。请关闭后重新选择。");
                    return;
                }
            }
            Action<Dictionary<string, object>> progress = null;
            if (streamProgress) progress = delegate(Dictionary<string, object> update) { PostProgress(operation, update); };
            Dictionary<string, object> result = await Task.Run(delegate { return bridge.Command(arguments, progress); });
            if (IsDisposed) return;
            progressOperation++;
            string kind = OverlayAppearance.Text(result, "mode");
            if (kind == "created")
            {
                delivered = true;
                HideCompletedControls();
                openOnDelivery = OverlayAppearance.Text(result, "ok") == "True";
                DisplayProgress(result, "已创建新会话，正在确认交接进度。");
                if (DeliveryResult != null) DeliveryResult(result);
                if (!progressComplete) progressTimer.Start();
                OpenWhenDelivered(result);
            }
            else if (kind == "preview")
            {
                ShowMessage("预览已生成。已脱敏 " + OverlayAppearance.Text(result, "redacted_count") + " 处。");
                ShowPreview(OverlayAppearance.Text(result, "handoff_markdown"));
            }
            else
            {
                if (streamProgress)
                {
                    ApplyProgress(result);
                    PauseProgress(progressStatus == "retry" ? "retry" : "blocked");
                }
                ShowMessage(OverlayAppearance.Text(result, "message"));
            }
        }
        catch (Exception)
        {
            if (!IsDisposed)
            {
                if (streamProgress) PauseProgress("connection");
                string detail = onlyPreview ? "无法生成预览，请重试。" :
                    "未能确认交接结果。请从浮窗右键菜单查看上次交接进度。";
                if (streamProgress && receivedProgressMessage) detail = feedback.Text + Environment.NewLine + detail;
                ShowMessage(detail);
            }
        }
        finally
        {
            progressOperation++;
            Busy = submitting = false;
            if (!IsDisposed)
            {
                cancel.Enabled = retry.Enabled = true;
                delegation.Enabled = !delivered;
                cancel.Text = cancel.AccessibleName = delivered ? "关闭" : "取消";
                retry.Text = retry.AccessibleName = "继续交接";
                execute.Text = execute.AccessibleName = "创建并交接";
                execute.Enabled = preview.Enabled = title.Enabled =
                    evidence.Enabled = modes.Enabled = !delivered;
                if (streamProgress && !retryOnly && !delivered)
                {
                    targetLabel.Visible = false;
                    if (Large) LayoutInputs(); else Arrange(originLabel, 16, 43, ContentWidth, 22);
                    delegation.Visible = delegationHint.Visible = Large;
                    pathLabel.Visible = title.Parent.Visible = titleLabel.Visible = modeLabel.Visible = modes.Visible = preview.Visible = true;
                    evidenceFrame.Visible = evidenceLabel.Visible = mode == "early_stop";
                    ResizeCard();
                }
                Invalidate();
            }
        }
    }

    private void BeginProgress(bool retryOnly)
    {
        if (!retryOnly)
        {
            handoffClock.Restart();
            elapsedBeforeOpening = 0;
            progressStage = "prepare";
            HideWorkInputs();
            SetTargetTitle(title.Text.Trim());
        }
        else handoffClock.Start();
        stageStartedAt = handoffClock.Elapsed.TotalSeconds;
        stageAgeEstimated = false;
        receivedProgressMessage = false;
        progressStatus = "running";
        showProgress = true;
        clockTimer.Start();
        UpdateMessage(retryOnly ? "正在继续上次交接…" : "正在核对原会话并整理交接文档…", true);
    }

    private void PostProgress(int operation, Dictionary<string, object> update)
    {
        try
        {
            BeginInvoke((MethodInvoker)delegate
            {
                if (IsDisposed || !submitting || operation != progressOperation) return;
                if (HandoffStep(OverlayAppearance.Text(update, "stage")) < 0) return;
                ApplyProgress(update);
                string message = OverlayAppearance.Text(update, "message");
                if (message.Length > 0)
                {
                    receivedProgressMessage = true;
                    ShowMessage(message);
                }
            });
        }
        catch (InvalidOperationException) { } // The form handle disappeared before the update was posted.
    }

    private static int HandoffStep(string stage)
    {
        switch (stage)
        {
            case "prepare": return 0;
            case "create": case "configure": return 1;
            case "send": case "confirm": return 2;
            case "verify": case "sidebar": case "archive": case "done": return 3;
            default: return -1;
        }
    }

    private void ApplyProgress(Dictionary<string, object> result)
    {
        bool ready = OverlayAppearance.Text(result, "ready") == "True";
        bool needsRetry = OverlayAppearance.Text(result, "needs_retry") == "True";
        bool turnCompleted = OverlayAppearance.Text(result, "turn_completed") == "True";
        string stage = OverlayAppearance.Text(result, "stage");
        if (ready) stage = "done";
        if (HandoffStep(stage) < 0)
        {
            // Legacy receipts expose milestones, not a stage or timestamp.
            if (turnCompleted) stage = "archive";
            else if (OverlayAppearance.Text(result, "delivery_confirmed") == "True" || OverlayAppearance.Text(result, "queued") == "True") stage = "confirm";
            else stage = progressStage;
        }
        string status = OverlayAppearance.Text(result, "status");
        if (ready || stage == "done") status = "done";
        else if (needsRetry && status != "blocked") status = "retry";
        else if (status != "running" && status != "waiting" && status != "blocked" && status != "retry") status = "waiting";

        bool first = !showProgress;
        if (first) handoffClock.Restart();
        double elapsed = handoffClock.Elapsed.TotalSeconds;
        double? started = OverlayAppearance.Number(result, "started_at");
        double now = (DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
        if (!elapsedBeforeOpening.HasValue && !submitting && status != "done" && started > 0 && started <= now)
            elapsedBeforeOpening = Math.Max(0, now - started.Value - elapsed);
        if (stage != progressStage)
        {
            progressStage = stage;
            stageStartedAt = elapsed;
            stageAgeEstimated = first || !submitting;
        }
        progressStatus = status;
        showProgress = true;
        if (status == "done" || status == "retry" || status == "blocked") PauseProgress(status);
        else
        {
            handoffClock.Start();
            clockTimer.Start();
        }
        if (first) ResizeCard();
        InvalidateProgress();
    }

    private void PauseProgress(string status)
    {
        progressStatus = status;
        handoffClock.Stop();
        clockTimer.Stop();
        InvalidateProgress();
    }

    private void InvalidateProgress()
    {
        if (showProgress) Invalidate(new Rectangle(AutoScrollPosition.X + Dip(16), AutoScrollPosition.Y + Dip(progressRow), Dip(ContentWidth), Dip(ProgressHeight)));
    }

    protected override void OnFormClosing(FormClosingEventArgs args)
    {
        if (submitting && args.CloseReason == CloseReason.UserClosing) args.Cancel = true;
        base.OnFormClosing(args);
    }

    private void HideCompletedControls()
    {
        HideWorkInputs();
        execute.Visible = false;
        cancel.Text = cancel.AccessibleName = "关闭";
        if (targetLabel.Text.Length == 0) SetTargetTitle(title.Text.Trim());
    }

    private void HideWorkInputs()
    {
        delegation.Visible = delegationHint.Visible = false;
        title.Parent.Visible = titleLabel.Visible = modeLabel.Visible = modes.Visible = false;
        evidenceFrame.Visible = evidenceLabel.Visible = preview.Visible = false;
        pathLabel.Visible = false;
    }

    private void SetTargetTitle(string value)
    {
        if (string.IsNullOrWhiteSpace(value)) value = targetLabel.Tag as string ?? "";
        string caption = (delivered ? "新会话　" : "目标会话　") + (value.Length > 0 ? value : "标题待确认");
        if (caption == targetLabel.Text && targetLabel.Visible) return;
        targetLabel.Tag = value;
        targetLabel.Text = caption;
        targetLabel.Visible = true;
        details.SetToolTip(targetLabel, value);
    }

    private void DisplayProgress(Dictionary<string, object> result, string fallback)
    {
        SetTargetTitle(OverlayAppearance.Text(result, "title"));
        bool ready = OverlayAppearance.Text(result, "ready") == "True";
        bool needsRetry = OverlayAppearance.Text(result, "needs_retry") == "True";
        string target = OverlayAppearance.Text(result, "url");
        bool canCopy = IsHandoffLink(target) && OverlayAppearance.Text(result, "project_confirmed") != "False";
        bool failedCreate = OverlayAppearance.Text(result, "mode") == "created" && OverlayAppearance.Text(result, "ok") != "True";
        bool canOpen = canCopy && (failedCreate || needsRetry || OverlayAppearance.Text(result, "turn_completed") == "True");
        bool canRetry = needsRetry && !ready;
        bool layoutChanged = link.Visible != canOpen || copyLink.Visible != canCopy || retry.Visible != canRetry;
        url = canCopy ? target : null;
        link.Visible = canOpen;
        copyLink.Visible = canCopy;
        retry.Visible = canRetry;
        if (ready)
        {
            progressComplete = true;
            progressTimer.Stop();
        }
        int previousHeight = ProgressHeight;
        ApplyProgress(result);
        layoutChanged |= previousHeight != ProgressHeight;
        string message = OverlayAppearance.Text(result, "message");
        UpdateMessage(message.Length > 0 ? message : fallback, layoutChanged);
    }

    private async Task RefreshProgress()
    {
        if (!Visible || Busy || checkingProgress || progressComplete) return;
        checkingProgress = true;
        int operation = progressOperation;
        try
        {
            string id = OverlayAppearance.Text(source, "id");
            Dictionary<string, object> result = await Task.Run(delegate
            {
                return bridge.Command(new[] { "progress", "--host", anchor.Host.Kind, "--id=" + id });
            });
            if (IsDisposed || Busy || operation != progressOperation) return;
            if (OverlayAppearance.Text(result, "ok") != "True")
            {
                string problem = OverlayAppearance.Text(result, "message");
                ShowProgressUnavailable(problem, "reading");
                return;
            }
            DisplayProgress(result, "正在读取交接进度…");
            OpenWhenDelivered(result);
        }
        catch (Exception)
        {
            if (!IsDisposed && !Busy && operation == progressOperation) ShowProgressUnavailable("", "reconnecting");
        }
        finally { checkingProgress = false; }
    }

    private void ShowProgressUnavailable(string detail, string status)
    {
        if (progressStatus == "blocked" || progressStatus == "retry") return;
        progressStatus = status;
        InvalidateProgress();
        // Preserve the last confirmed receipt while polling retries a transient error.
        if (detail.Length > 0) details.SetToolTip(feedback, detail);
    }

    private void OpenWhenDelivered(Dictionary<string, object> result)
    {
        if (!openOnDelivery || !IsHandoffLink(url) || OverlayAppearance.Text(result, "turn_completed") != "True") return;
        openOnDelivery = false;
        if (!TryOpenHandoffLink()) ShowMessage("未能自动打开新会话。请点「打开新会话」重试。");
    }

    private bool TryOpenHandoffLink()
    {
        if (!IsHandoffLink(url)) return false;
        try
        {
            using (Process process = Process.Start(new ProcessStartInfo(url) { UseShellExecute = true })) { }
            return true;
        }
        catch (System.ComponentModel.Win32Exception) { return false; }
    }

    private static bool IsHandoffLink(string value)
    {
        return !string.IsNullOrEmpty(value) && System.Text.RegularExpressions.Regex.IsMatch(value, @"^codex://threads/[A-Za-z0-9_-]+\z");
    }

    private void ShowMessage(string text)
    {
        UpdateMessage(text, false);
    }

    private void UpdateMessage(string text, bool layoutChanged)
    {
        string message = string.IsNullOrWhiteSpace(text) ? "暂未收到交接状态。" : text;
        if (feedback.Text != message)
        {
            feedback.Text = message;
            details.SetToolTip(feedback, message);
            layoutChanged = true;
        }
        feedback.Visible = true;
        if (layoutChanged) ResizeCard();
    }

    private bool Copy(string text)
    {
        if (string.IsNullOrEmpty(text)) return false;
        try { Clipboard.SetText(text); return true; }
        catch (System.Runtime.InteropServices.ExternalException)
        {
            ShowMessage("剪贴板正在使用，请稍后再复制");
            return false;
        }
    }

    private void ShowPreview(string markdown)
    {
        if (previewWindow != null) previewWindow.Close();
        Rectangle screen = Screen.FromControl(this).WorkingArea;
        previewWindow = Large ? (Form)new PreviewCard(anchor) : new Form();
        previewWindow.Text = "交接文档预览";
        previewWindow.Size = new Size(Math.Min(Dip(700), screen.Width), Math.Min(Dip(550), screen.Height));
        previewWindow.AutoScaleMode = AutoScaleMode.None;
        previewWindow.Font = Font;
        previewWindow.BackColor = OverlayAppearance.CardSurface;
        previewWindow.ForeColor = OverlayAppearance.Ink;
        previewWindow.Padding = Large ? new Padding(Dip(16), Dip(48), Dip(16), Dip(12)) : new Padding(Dip(12));
        previewWindow.StartPosition = FormStartPosition.CenterParent;
        previewWindow.ShowInTaskbar = false;
        previewWindow.TopMost = true;
        TextBox document = new TextBox { Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical,
            BackColor = OverlayAppearance.CardTile, ForeColor = OverlayAppearance.Ink, BorderStyle = BorderStyle.FixedSingle,
            AccessibleName = "交接文档正文", Dock = DockStyle.Fill, Font = Font,
            Text = string.IsNullOrEmpty(markdown) ? "交接文档为空。" : markdown.Replace("\r\n", "\n").Replace("\n", "\r\n") };
        Panel footer = new Panel { Dock = DockStyle.Bottom, Height = Dip(45) };
        CardButton copy = new CardButton("复制交接文档", CardScale, primary: true) { TextDip = BodyText, Enabled = !string.IsNullOrEmpty(markdown) };
        Arrange(copy, 0, 10, 120, Large ? 30 : 34);
        copy.Click += delegate
        {
            if (Copy(markdown)) copy.Text = copy.AccessibleName = "已复制";
        };
        CardButton close = new CardButton("关闭预览", CardScale) { TextDip = BodyText };
        Arrange(close, 128, 10, 90, Large ? 30 : 34);
        close.Click += delegate { previewWindow.Close(); };
        previewWindow.CancelButton = close;
        footer.Controls.AddRange(new Control[] { copy, close });
        previewWindow.Controls.Add(document);
        previewWindow.Controls.Add(footer);
        previewWindow.Shown += delegate
        {
            document.Focus();
            document.Select(0, 0);
        };
        previewWindow.FormClosed += delegate { previewWindow = null; };
        previewWindow.Show(this);
    }

    // Keep static text on the same GDI+ path as HoverCard, including fractional DPI.
    private sealed class ConfirmText : Label
    {
        private readonly float scale;
        internal bool Wrap;
        internal float TextDip = BodyText;
        internal ConfirmText(float scale)
        {
            this.scale = scale;
            SetStyle(ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            BackColor = OverlayAppearance.CardSurface;
        }
        internal Size MeasureWrapped(Graphics g, int width)
        {
            using (Font font = new Font("Microsoft YaHei UI", TextDip * scale, FontStyle.Regular, GraphicsUnit.Pixel))
            using (StringFormat format = (StringFormat)StringFormat.GenericTypographic.Clone())
            {
                format.Alignment = StringAlignment.Near;
                format.LineAlignment = StringAlignment.Near;
                format.FormatFlags = 0;
                format.Trimming = StringTrimming.None;
                return Size.Ceiling(g.MeasureString(Text, font, new SizeF(width, 10000), format));
            }
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            e.Graphics.Clear(BackColor);
            e.Graphics.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
            e.Graphics.ScaleTransform(scale, scale);
            RectangleF area = new RectangleF(0, 0, Width / scale, Height / scale);
            if (!Wrap) OverlayAppearance.CardLabel(e.Graphics, Text, area, TextDip, ForeColor);
            else
                using (Font font = new Font("Microsoft YaHei UI", TextDip, FontStyle.Regular, GraphicsUnit.Pixel))
                using (Brush ink = new SolidBrush(ForeColor))
                using (StringFormat format = (StringFormat)StringFormat.GenericTypographic.Clone())
                {
                    format.Alignment = StringAlignment.Near;
                    format.LineAlignment = StringAlignment.Near;
                    format.FormatFlags = 0;
                    format.Trimming = StringTrimming.EllipsisCharacter;
                    e.Graphics.DrawString(Text, font, ink, area, format);
                }
        }
    }

    // LinkLabel retains its native tab, Enter and LinkClicked behavior; only paint changes.
    private sealed class ConfirmLink : LinkLabel
    {
        private readonly float scale;
        internal ConfirmLink(float scale)
        {
            this.scale = scale;
            SetStyle(ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            UseMnemonic = false;
            Cursor = Cursors.Hand;
            BackColor = OverlayAppearance.CardSurface;
            Font = new Font("Microsoft YaHei UI", BodyText * scale, FontStyle.Regular, GraphicsUnit.Pixel);
        }
        protected override void OnMouseDown(MouseEventArgs e)
        {
            if (e.Button == MouseButtons.Left && Enabled) { Focus(); Capture = true; }
        }
        protected override void OnMouseUp(MouseEventArgs e)
        {
            bool clicked = Capture && e.Button == MouseButtons.Left && Enabled && ClientRectangle.Contains(e.Location);
            Capture = false;
            if (clicked) OnLinkClicked(new LinkLabelLinkClickedEventArgs(Links[0]));
        }
        protected override void OnMouseClick(MouseEventArgs e) { }
        protected override void OnPaint(PaintEventArgs e)
        {
            e.Graphics.Clear(BackColor);
            e.Graphics.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
            e.Graphics.ScaleTransform(scale, scale);
            RectangleF area = new RectangleF(0, 0, Width / scale, Height / scale);
            OverlayAppearance.CardLabel(e.Graphics, Text, area, BodyText, Enabled ? LinkColor : OverlayAppearance.CardMuted);
            if (Focused && ShowFocusCues)
                using (Pen pen = new Pen(OverlayAppearance.FocusInk)) e.Graphics.DrawRectangle(pen, .5f, .5f, area.Width - 1, area.Height - 1);
        }
    }

    private sealed class PreviewCard : HandoffCard
    {
        internal PreviewCard(Dock dock) : base(dock, false) { KeyPreview = true; }
        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            if (AnchorDock != null && Width > 0 && Height > 0) OverlayAppearance.Shape(this, 28 * CardScale);
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            e.Graphics.ScaleTransform(CardScale, CardScale);
            PaintHeading(e.Graphics, "交接文档预览", OverlayAppearance.FocusInk);
            using (Pen line = new Pen(OverlayAppearance.CardOutline))
                e.Graphics.DrawLine(line, 16, 42, Width / CardScale - 16, 42);
        }
    }
}
