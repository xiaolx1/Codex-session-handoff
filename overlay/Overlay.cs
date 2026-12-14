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
    private ConfirmCard confirm;
    private Dictionary<string, object> lastHandoff;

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
        menu.Items.Add("预览 6 章节", null, delegate { OpenConfirm("regular", true); });
        ToolStripItem last = menu.Items.Add("查看上次交接", null, delegate { OpenLastHandoff(); });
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

    private async void Tick(object sender, EventArgs args)
    {
        if ((confirm == null || !confirm.Creating) && !changingMarker && restartRequest.WaitOne(0))
        {
            Application.ExitThread();
            return;
        }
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
        if (hover != null && !OverHoverArea(Cursor.Position)) HideHover(true);
        if (hover == null && Visible && Bounds.Contains(Cursor.Position)) EnterCapsule(this, EventArgs.Empty);
        if (hovering && !Bounds.Contains(Cursor.Position) && hover == null) HideHover();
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
                    action.Place(OverlayAppearance.ActionBounds(ClientSize, dock.Scale), dock.Scale);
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
        try
        {
            Dictionary<string, object> result = await Task.Run(delegate
            {
                var status = bridge.Status(source);
                return source.StillShowingChat() ? status : null;
            });
            if (!CurrentChat(source, revision)) return;
            if (result == null) nextStatus = DateTime.MinValue;
            else if (ReferenceEquals(previous, snapshot)) UpdateStatus(result);
        }
        catch (Exception)
        {
            if (CurrentChat(source, revision))
            {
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

    private void UpdateStatus(Dictionary<string, object> result)
    {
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
        if (changed) Invalidate();
    }

    protected override void OnPaint(PaintEventArgs args)
    {
        if (dock != null) OverlayAppearance.PaintCapsule(args.Graphics, ClientSize, dock,
            OverlayAppearance.Map(snapshot, "health"), hovering);
    }

    private void EnterCapsule(object sender, EventArgs args)
    {
        if (!hovering)
        {
            hovering = true;
            hoverAt = DateTime.UtcNow.AddMilliseconds(90);
            Invalidate();
        }
        if (hover == null && DateTime.UtcNow >= hoverAt) UpdateHover();
    }

    private bool OverHoverArea(Point cursor)
    {
        if (Bounds.Contains(cursor) || hover.Bounds.Contains(cursor)) return true;
        // Bridge the gap while moving from the capsule to the card's action button.
        Rectangle card = hover.Bounds;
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
        if (hover == null) return;
        if (animate)
        {
            fadingHover = hover;
            fadingHover.Dismiss();
        }
        else hover.Dispose();
        hover = null;
    }

    private void UpdateHover()
    {
        if (dock == null || confirm != null || menu.Visible || sources.Visible || selecting || !Bounds.Contains(Cursor.Position)) return;
        hover = fadingHover != null && !fadingHover.IsDisposed ? fadingHover
            : new HoverCard(dock, snapshot, delegate { OpenConfirm("regular", false); });
        fadingHover = null;
        hover.UpdateSnapshot(snapshot);
        hover.Reveal();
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

internal sealed class ConfirmCard : HandoffCard
{
    private const int ContentWidth = 348;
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
    private int ProgressHeight { get { return progressStatus == "done" ? 64 : 88; } }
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
        targetLabel.Font = new Font(Font, FontStyle.Bold);
        targetLabel.Visible = false;
        Panel titleFrame = InputFrame(OverlayAppearance.Text(source, "next_title"), titleLabel.Text, false, out title);
        Controls.AddRange(new Control[] { originLabel, pathLabel, titleLabel, titleFrame, modeLabel, targetLabel });
        Arrange(originLabel, 16, 43, ContentWidth, 22);
        Arrange(pathLabel, 16, 65, ContentWidth, 22);
        string tail = path;
        int pathWidth = Dip(ContentWidth) - 8;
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

        evidenceLabel = ReadableLabel("试过哪些方案、为何放弃、下一步怎么验证");
        evidenceFrame = InputFrame("", evidenceLabel.Text, true, out evidence);
        preview = Action("预览文档", async delegate { await Run(true); });
        cancel = Action("取消", delegate { if (!Creating) Dismiss(); });
        execute = Action("创建并交接", async delegate { await Run(false); }, primary: true);
        retry = Action("继续交接", async delegate { await Run(false, true); }, primary: true);
        retry.Visible = false;
        Controls.Add(retry);
        feedback = ReadableLabel("");
        feedback.Visible = false;
        link = new LinkLabel { Text = "打开新会话", LinkColor = OverlayAppearance.FocusInk, ActiveLinkColor = OverlayAppearance.Ink, Visible = false };
        copyLink = new LinkLabel { Text = "复制链接", LinkColor = OverlayAppearance.FocusInk, ActiveLinkColor = OverlayAppearance.Ink, Visible = false };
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
        FormClosed += delegate { if (previewWindow != null) previewWindow.Close(); };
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

    private Label ReadableLabel(string text)
    {
        return new Label { Text = text, ForeColor = OverlayAppearance.CardMuted,
            AutoEllipsis = true, UseMnemonic = false };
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
        button.Click += handler;
        return button;
    }

    protected override void OnPaint(PaintEventArgs args)
    {
        base.OnPaint(args);
        Graphics g = args.Graphics;
        g.ScaleTransform(CardScale, CardScale);
        Dictionary<string, object> health = OverlayAppearance.Map(source, "health");
        string heading = delivered || submitting && showProgress ? "交接进度" : "确认交接";
        OverlayAppearance.CardLabel(g, heading, new RectangleF(16, 12, 202, 24),
                                   16, OverlayAppearance.Ink, FontStyle.Bold);
        if (!delivered)
        {
            string tokens = OverlayAppearance.Tokens(OverlayAppearance.Number(health, "current_input_tokens"));
            string percent = OverlayAppearance.ContextPercent(health);
            var readings = new[] { tokens, percent }.Where(delegate(string value) { return value != "—"; });
            string usage = string.Join(" · ", readings);
            if (usage.Length > 0)
                OverlayAppearance.CardLabel(g, "上下文 " + usage, new RectangleF(156, 14, 208, 21),
                    12, OverlayAppearance.CardMuted, FontStyle.Regular, StringAlignment.Far);
        }
        if (showProgress)
        {
            double elapsed = handoffClock.Elapsed.TotalSeconds;
            OverlayAppearance.DrawHandoffProgress(g, new RectangleF(16, progressRow, ContentWidth, ProgressHeight),
                HandoffStep(progressStage), progressStatus, elapsedBeforeOpening.HasValue ? elapsedBeforeOpening + elapsed : null,
                progressStage.Length > 0 ? (double?)Math.Max(0, elapsed - stageStartedAt) : null, stageAgeEstimated);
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
        int row = 231;
        if (delivered || submitting && showProgress)
        {
            Arrange(targetLabel, 16, 42, ContentWidth, 24);
            Arrange(originLabel, 16, 71, ContentWidth, 20);
            row = 98;
        }
        else if (mode == "early_stop")
        {
            Arrange(evidenceLabel, 16, row, ContentWidth, 20);
            Arrange(evidenceFrame, 16, row + 23, ContentWidth, 56);
            row += 89;
        }
        if (showProgress)
        {
            progressRow = row;
            row += ProgressHeight + 10;
        }
        if (delivered || feedback.Text.Length > 0)
        {
            Size size = TextRenderer.MeasureText(feedback.Text, feedback.Font, new Size(Dip(ContentWidth), int.MaxValue),
                                                  TextFormatFlags.WordBreak | TextFormatFlags.NoPrefix);
            int linesHeight = Math.Min(126, Math.Max(22, (int)Math.Ceiling(size.Height / CardScale) + 3));
            Arrange(feedback, 16, row, ContentWidth, linesHeight);
            row += linesHeight + 10;
        }
        if (delivered)
        {
            Arrange(link, 16, row + 6, 100, 23);
            Arrange(copyLink, 117, row + 6, 75, 23);
            Arrange(retry, 198, row, 94, 32);
            Arrange(cancel, 298, row, 66, 32);
        }
        else
        {
            Arrange(preview, 16, row, 91, 32);
            Arrange(cancel, 159, row, 93, 32);
            Arrange(execute, 261, row, 103, 32);
        }
        Place(AnchorDock, ContentWidth + 32, row + 46, CardScale, 14);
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
        retry.Enabled = execute.Enabled = preview.Enabled = title.Enabled = evidence.Enabled = modes.Enabled = false;
        bool streamProgress = submitting;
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
                cancel.Text = cancel.AccessibleName = delivered ? "关闭" : "取消";
                retry.Text = retry.AccessibleName = "继续交接";
                execute.Text = execute.AccessibleName = "创建并交接";
                execute.Enabled = preview.Enabled = title.Enabled =
                    evidence.Enabled = modes.Enabled = !delivered;
                if (streamProgress && !retryOnly && !delivered)
                {
                    targetLabel.Visible = false;
                    Arrange(originLabel, 16, 43, ContentWidth, 22);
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
        if (showProgress) Invalidate(new Rectangle(Dip(16), Dip(progressRow), Dip(ContentWidth), Dip(ProgressHeight)));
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
        if (detail.Length > 0) ShowMessage(detail);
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
        previewWindow = new Form { Text = "交接文档预览", Size = new Size(Math.Min(Dip(700), screen.Width), Math.Min(Dip(550), screen.Height)),
            AutoScaleMode = AutoScaleMode.None, Font = Font, BackColor = OverlayAppearance.CardSurface,
            ForeColor = OverlayAppearance.Ink, Padding = new Padding(Dip(12)),
            StartPosition = FormStartPosition.CenterParent, ShowInTaskbar = false, TopMost = true };
        TextBox document = new TextBox { Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical,
            BackColor = OverlayAppearance.CardTile, ForeColor = OverlayAppearance.Ink, BorderStyle = BorderStyle.FixedSingle,
            AccessibleName = "交接文档正文", Dock = DockStyle.Fill,
            Text = string.IsNullOrEmpty(markdown) ? "交接文档为空。" : markdown.Replace("\r\n", "\n").Replace("\n", "\r\n") };
        Panel footer = new Panel { Dock = DockStyle.Bottom, Height = Dip(45) };
        CardButton copy = new CardButton("复制交接文档", CardScale, primary: true) { Enabled = !string.IsNullOrEmpty(markdown) };
        Arrange(copy, 0, 10, 120, 34);
        copy.Click += delegate
        {
            if (Copy(markdown)) copy.Text = copy.AccessibleName = "已复制";
        };
        CardButton close = new CardButton("关闭预览", CardScale);
        Arrange(close, 128, 10, 90, 34);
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
}
