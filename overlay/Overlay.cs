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
    private IntPtr hostWindow;
    private Dictionary<string, object> snapshot;
    private Dictionary<string, object> lastHandoff;
    private HoverCard hover;
    private HoverCard fadingHover;
    private ConfirmCard confirm;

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
            if (candidate != null && candidate.Host.Client == Native.ClientBounds(foreground))
            {
                if (dock == null || dock.Host.Title != candidate.Host.Title)
                {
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
        if (dock != null && !fetching && DateTime.UtcNow >= nextStatus) RefreshStatus();
    }

    private static string lastDiagText;
    private static void WriteDiag(HostSignal host, Dock found, string err)
    {
        try
        {
            string line = string.Format("host={0} dock={1} bounds={2} err={3}", host == null ? "none" : host.Kind,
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
        if (dock == null || !CanExecute || changingMarker || selecting) return;
        changingMarker = true;
        HostSignal source = dock.Host;
        string sourceToken = OverlayAppearance.Text(snapshot, "source_token");
        Dictionary<string, object> result;
        try
        {
            if (sourceToken.Length == 0 || !await StillCurrent(source)) return;
            string command = ManualPending ? "undefer" : "defer";
            result = await Task.Run(delegate { return bridge.Command(new[] { command, "--host", source.Kind, "--id=" + id,
                "--source-token=" + sourceToken }); });
        }
        catch (Exception)
        {
            result = new Dictionary<string, object> { { "message", "无法保存待交接状态，可从右键菜单重试" } };
        }
        finally { changingMarker = false; }
        if (!IsDisposed && dock != null && dock.Host.Window == source.Window && dock.Host.Title == source.Title)
        {
            if (OverlayAppearance.Text(result, "ok") == "True") UpdateStatus(result);
            else if (snapshot != null)
            {
                var updated = new Dictionary<string, object>(snapshot);
                updated["message"] = OverlayAppearance.Text(result, "message");
                UpdateStatus(updated);
            }
            nextStatus = DateTime.MinValue;
        }
    }

    private async void RefreshStatus()
    {
        fetching = true;
        nextStatus = DateTime.UtcNow.AddSeconds(5);
        HostSignal source = dock.Host;
        var previous = snapshot;
        try
        {
            Dictionary<string, object> result = await Task.Run(delegate { return bridge.Status(source); });
            if (dock == null || dock.Host.Window != source.Window || dock.Host.Title != source.Title || IsDisposed) return;
            if (ReferenceEquals(previous, snapshot)) UpdateStatus(result);
        }
        catch (Exception)
        {
            if (dock != null && dock.Host.Window == source.Window && dock.Host.Title == source.Title)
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

    private async Task<bool> StillCurrent(HostSignal source)
    {
        bool unchanged = await Task.Run(delegate { return source.StillShowingChat(); });
        return !IsDisposed && unchanged && dock != null && Native.GetForegroundWindow() == source.Window &&
               dock.Host.Window == source.Window && dock.Host.Title == source.Title;
    }

    private async void OpenConfirm(string mode, bool preview)
    {
        if (confirm != null)
        {
            if (confirm.ClosingVisually || (!confirm.Visible && dock != null && confirm.IsAnchoredTo(dock.Host)))
                confirm.Reveal();
            else if (confirm.Visible && !confirm.Creating) confirm.Dismiss();
            return;
        }
        if (dock == null || checkingSource || changingMarker || selecting) return;
        if (OverlayAppearance.Text(snapshot, "resolution") == "choose")
        {
            PickSource(mode, preview);
            return;
        }
        if (!CanExecute)
        {
            nextStatus = DateTime.MinValue;
            if (!fetching) RefreshStatus();
            UpdateHover();
            return;
        }
        HostSignal source = dock.Host;
        checkingSource = true;
        try { if (!await StillCurrent(source)) { nextProbe = DateTime.MinValue; return; } }
        catch (Exception) { return; }
        finally { checkingSource = false; }
        if (!CanExecute || confirm != null) return;
        ShowConfirmation(snapshot, mode, preview);
    }

    private void OpenLastHandoff()
    {
        if (dock != null && lastHandoff != null && confirm == null)
            ShowConfirmation(lastHandoff, "regular", false);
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

    private void PickSource(string mode, bool preview)
    {
        System.Collections.IList rows = OverlayAppearance.List(snapshot, "candidates");
        if (rows == null || rows.Count == 0) return;
        HideHover();
        foreach (ToolStripItem old in sources.Items.Cast<ToolStripItem>().ToArray()) old.Dispose();
        sources.Items.Add("选择源会话  ·  请核对项目目录").Enabled = false;
        sources.Items.Add(new ToolStripSeparator());
        HostSignal host = dock.Host;
        foreach (object entry in rows)
        {
            var candidate = entry as Dictionary<string, object>;
            string id = OverlayAppearance.Text(candidate, "id");
            string cwd = OverlayAppearance.Text(candidate, "cwd");
            string name = OverlayAppearance.Text(candidate, "display_title");
            string suffix = id.Substring(Math.Max(0, id.Length - 8));
            long updated;
            string stamp = "";
            if (long.TryParse(OverlayAppearance.Text(candidate, "updated_at"), out updated) && updated > 0 && updated < 10000000000L)
                stamp = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddSeconds(updated).ToLocalTime().ToString("MM-dd HH:mm") + "  ·  ";
            string label = name.Length > 28 ? name.Substring(0, 27) + "…" : name;
            string path = cwd.Length > 36 ? "…" + cwd.Substring(cwd.Length - 35) : cwd;
            var item = sources.Items.Add((label + "  ·  " + path + "  ·  " + stamp + suffix).Replace("&", "&&"));
            item.ToolTipText = name + "\n" + cwd + "\n" + id;
            item.Click += async delegate
            {
                selecting = true;
                try
                {
                    var result = await Task.Run(delegate { return bridge.Command(new[] { "status", "--host", "codex", "--id=" + id }); });
                    if (IsDisposed || dock == null || dock.Host.Window != host.Window ||
                        dock.Host.Title != host.Title || Native.GetForegroundWindow() != host.Window) return;
                    if (OverlayAppearance.Text(result, "id") != id || OverlayAppearance.Text(result, "cwd") != cwd ||
                        OverlayAppearance.Text(result, "project_id") != OverlayAppearance.Text(candidate, "project_id") ||
                        OverlayAppearance.Text(result, "title") != name)
                    {
                        notices.Show("来源已变化，请重新选择", this, 3000);
                        nextStatus = DateTime.MinValue;
                        return;
                    }
                    ShowConfirmation(result, mode, preview);
                }
                catch (Exception) { if (!IsDisposed && Visible) notices.Show("无法核对源会话，请重试", this, 3000); }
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

    private Process Start(IEnumerable<string> args, bool input)
    {
        string arguments = "-B -X utf8 " + Quote(script) + " " + string.Join(" ", args.Select(Quote));
        ProcessStartInfo info = new ProcessStartInfo(python, arguments) {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true,
            RedirectStandardError = true, RedirectStandardInput = input, StandardOutputEncoding = Encoding.UTF8
        };
        info.EnvironmentVariables["CODEX_HANDOFF_SIDEBAR_PROBE"] = Application.ExecutablePath;
        Process process = Process.Start(info);
        process.ErrorDataReceived += delegate { }; // Drain diagnostics without logging private chat data.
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
                string request = new JavaScriptSerializer().Serialize(new { host = host.Kind, title = host.Title });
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

    internal Dictionary<string, object> Command(IEnumerable<string> args)
    {
        using (Process process = Start(args, false))
        {
            Task<string> read = process.StandardOutput.ReadToEndAsync();
            if (!process.WaitForExit(150000) || !read.Wait(3000))
            {
                if (!process.HasExited) process.Kill();
                throw new TimeoutException();
            }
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
    private readonly Dock anchor;
    private readonly Dictionary<string, object> source;
    private readonly Bridge bridge;
    private readonly Label evidenceLabel, feedback;
    private readonly TextBox title, evidence;
    private readonly Panel evidenceFrame, modes;
    private readonly CardButton execute, preview, cancel, retry, regularMode, phaseMode, earlyMode;
    private readonly LinkLabel link, copyLink;
    private Form previewWindow;
    private readonly System.Windows.Forms.Timer progressTimer;
    private bool checkingProgress, progressComplete, openOnDelivery;
    private string mode, url;
    private bool delivered;
    internal bool Busy { get; private set; }
    internal bool Creating { get; private set; }
    internal bool KeepOpenOnSwitch { get { return delivered && !progressComplete; } }
    internal event Action<Dictionary<string, object>> DeliveryResult;
    internal bool IsAnchoredTo(HostSignal host) { return anchor.Host.Window == host.Window && anchor.Host.Title == host.Title; }

    internal ConfirmCard(Dock anchor, Dictionary<string, object> source, Bridge bridge, string mode) : base(anchor, false)
    {
        this.anchor = anchor;
        this.source = source;
        this.bridge = bridge;
        Panel titleFrame = InputFrame(OverlayAppearance.Text(source, "next_title"), "新会话标题", false, out title);
        Controls.Add(titleFrame);
        Arrange(titleFrame, 16, 68, 312, 32);

        modes = new Panel { BackColor = OverlayAppearance.CardSurface };
        modes.Paint += delegate(object sender, PaintEventArgs args) { Frame(args.Graphics, modes.ClientSize, OverlayAppearance.CardTile); };
        Controls.Add(modes);
        Arrange(modes, 16, 112, 312, 34);
        regularMode = Action("常规", delegate { SetMode("regular"); }, segment: true);
        phaseMode = Action("阶段收尾", delegate { SetMode("phase_close"); }, segment: true);
        earlyMode = Action("提前止损", delegate { SetMode("early_stop"); }, segment: true);
        modes.Controls.AddRange(new Control[] { regularMode, phaseMode, earlyMode });
        Arrange(regularMode, 4, 4, 100, 26);
        Arrange(phaseMode, 106, 4, 100, 26);
        Arrange(earlyMode, 208, 4, 100, 26);

        evidenceLabel = new Label { Text = "已排除方案、失败证据与下一步验证", ForeColor = OverlayAppearance.CardMuted };
        evidenceFrame = InputFrame("", evidenceLabel.Text, true, out evidence);

        preview = Action("预览", async delegate { await Run(true); });
        cancel = Action("取消", delegate { if (!Creating) Dismiss(); });
        execute = Action("确认创建", async delegate { await Run(false); }, primary: true);
        retry = Action("继续交接", async delegate { await Run(false, true); }, primary: true);
        retry.Visible = false;
        Controls.Add(retry);
        feedback = new Label { ForeColor = OverlayAppearance.CardMuted, AutoEllipsis = true, Visible = false };
        link = new LinkLabel { Text = "打开新会话", LinkColor = Color.LightSkyBlue, Visible = false };
        copyLink = new LinkLabel { Text = "复制链接", LinkColor = Color.LightSkyBlue, Visible = false };
        Controls.AddRange(new Control[] { evidenceLabel, evidenceFrame, preview, cancel, execute, feedback, link, copyLink });
        progressTimer = new System.Windows.Forms.Timer { Interval = 2000 };
        progressTimer.Tick += async delegate { await RefreshProgress(); };
        link.LinkClicked += delegate
        {
            if (!TryOpenHandoffLink()) ShowMessage("无法打开链接，可以复制后使用");
        };
        copyLink.LinkClicked += delegate { if (Copy(url)) ShowMessage("已复制新会话链接"); };
        KeyPreview = true;
        KeyDown += delegate(object sender, KeyEventArgs args)
        {
            if (args.KeyCode != Keys.Escape) return;
            if (!Creating) Dismiss();
            args.Handled = true;
        };
        FormClosing += delegate(object sender, FormClosingEventArgs args)
        {
            if (Creating && args.CloseReason == CloseReason.UserClosing) args.Cancel = true;
        };
        Disposed += delegate { progressTimer.Dispose(); };
        FormClosed += delegate { if (previewWindow != null) previewWindow.Close(); };
        SetMode(mode);
        Dictionary<string, object> existing = OverlayAppearance.Map(source, "delivery");
        ActiveControl = title;
        if (existing != null)
        {
            string storedMessage = OverlayAppearance.Text(existing, "message");
            retry.Visible = OverlayAppearance.Text(existing, "needs_retry") == "True";
            ShowResult(OverlayAppearance.Text(existing, "title"),
                storedMessage.Length != 0 ? storedMessage : "正在核对交接进度…");
        }
    }

    private void Frame(Graphics g, Size size, Color color)
    {
        g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        OverlayAppearance.CardBox(g, new RectangleF(.5f, .5f, size.Width - 1, size.Height - 1), Dip(8), color, OverlayAppearance.CardOutline);
    }

    private Panel InputFrame(string value, string label, bool multiline, out TextBox field)
    {
        Color inputColor = OverlayAppearance.CardTile;
        Panel panel = new Panel { BackColor = OverlayAppearance.CardSurface };
        TextBox box = new TextBox { Text = value, AccessibleName = label, Multiline = multiline,
            MaxLength = multiline ? 4000 : 200, BackColor = inputColor, ForeColor = OverlayAppearance.Ink,
            BorderStyle = BorderStyle.None, ScrollBars = multiline ? ScrollBars.Vertical : ScrollBars.None };
        panel.Controls.Add(box);
        panel.Paint += delegate(object sender, PaintEventArgs args) { Frame(args.Graphics, panel.ClientSize, inputColor); };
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
        string reading = OverlayAppearance.Tokens(OverlayAppearance.Number(health, "current_input_tokens"));
        string percentage = OverlayAppearance.ContextPercent(health);
        PaintHeader(g, health, delivered ? "交接进度" : "确认交接", reading + " · " + percentage);
        string origin = OverlayAppearance.Text(source, "title");
        string resolution = OverlayAppearance.Text(source, "resolution");
        string hint = resolution == "id" ? "（手选）" : "";
        OverlayAppearance.CardLabel(g, "源会话" + hint + " · " + origin, new RectangleF(34, 34, 294, 17),
                                   11, OverlayAppearance.CardMuted);
        if (!delivered)
        {
            string path = OverlayAppearance.Text(source, "cwd");
            if (path.Length > 42) path = "…" + path.Substring(path.Length - 41);
            OverlayAppearance.CardLabel(g, path.Length > 0 ? path : "在同项目创建新会话并投递 handoff.md",
                                        new RectangleF(34, 50, 294, 17), 11, OverlayAppearance.CardMuted);
        }
    }

    protected override async void OnShown(EventArgs args)
    {
        base.OnShown(args);
        if (!delivered) title.Select(title.TextLength, 0);
        else await RefreshProgress();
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
        int row = delivered ? 56 : 158;
        if (!delivered && mode == "early_stop")
        {
            Arrange(evidenceLabel, 16, row, 312, 17);
            Arrange(evidenceFrame, 16, row + 20, 312, 46);
            row += 77;
        }
        if (delivered)
        {
            Arrange(retry, 16, row, 82, 28);
            Arrange(cancel, 278, row, 50, 28);
            row += 28;
        }
        else
        {
            Arrange(preview, 16, row, 50, 28);
            Arrange(cancel, 203, row, 50, 28);
            Arrange(execute, 261, row, 67, 28);
            row += 28;
        }
        if (feedback.Text.Length > 0)
        {
            Size size = TextRenderer.MeasureText(feedback.Text, feedback.Font, new Size(Dip(312), int.MaxValue), TextFormatFlags.WordBreak);
            int linesHeight = Math.Min(72, Math.Max(18, (int)Math.Ceiling(size.Height / CardScale)));
            Arrange(feedback, 16, row + 10, 312, linesHeight);
            row += 10 + linesHeight;
        }
        if (!string.IsNullOrEmpty(url) && IsHandoffLink(url))
        {
            Arrange(link, 16, row + 7, 120, 19);
            Arrange(copyLink, 142, row + 7, 85, 19);
            row += 26;
        }
        PlaceCard(row + 13);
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
        if (OverlayAppearance.Text(source, "resolution") == "title")
            args.Add("--host-title=" + anchor.Host.Title);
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
        Creating = !onlyPreview;
        cancel.Enabled = onlyPreview;
        retry.Enabled = execute.Enabled = preview.Enabled = title.Enabled = evidence.Enabled = modes.Enabled = false;
        ShowMessage(retryOnly ? "正在继续上次交接…" : onlyPreview ? "正在生成预览…" : "正在创建新会话并完成首轮确认…");
        List<string> arguments = Arguments(onlyPreview, retryOnly);
        try
        {
            if (!retryOnly)
            {
                bool unchanged = await Task.Run(delegate { return anchor.Host.StillShowingChat(); });
                if (IsDisposed) return;
                if (!unchanged || !HasFocusWindow(Native.GetForegroundWindow()) ||
                    OverlayAppearance.Text(source, "source_token").Length == 0)
                {
                    ShowMessage("无法确认当前来源，请关闭后重新选择会话。");
                    return;
                }
            }
            Dictionary<string, object> result = await Task.Run(delegate { return bridge.Command(arguments); });
            if (IsDisposed) return;
            string kind = OverlayAppearance.Text(result, "mode");
            if (kind == "created")
            {
                string createdUrl = OverlayAppearance.Text(result, "url");
                if (IsHandoffLink(createdUrl))
                {
                    url = createdUrl;
                    copyLink.Visible = true;
                    link.Visible = OverlayAppearance.Text(result, "turn_completed") == "True";
                }
                openOnDelivery = OverlayAppearance.Text(result, "ok") == "True";
                retry.Visible = OverlayAppearance.Text(result, "needs_retry") == "True";
                ShowResult(OverlayAppearance.Text(result, "title"), OverlayAppearance.Text(result, "message"));
                if (DeliveryResult != null) DeliveryResult(result);
                OpenWhenDelivered(result);
            }
            else if (kind == "preview")
            {
                ShowMessage("预览已生成 · 已脱敏 " + OverlayAppearance.Text(result, "redacted_count") + " 处");
                ShowPreview(OverlayAppearance.Text(result, "handoff_markdown"));
            }
            else ShowMessage(OverlayAppearance.Text(result, "message"));
        }
        catch (Exception)
        {
            if (!IsDisposed) ShowMessage(onlyPreview ? "无法生成预览，请重试" : "交接结果未确认，请核查目标会话");
        }
        finally
        {
            Busy = false;
            Creating = false;
            if (!IsDisposed) cancel.Enabled = retry.Enabled = true;
            if (!IsDisposed) execute.Enabled = preview.Enabled = title.Enabled =
                evidence.Enabled = modes.Enabled = !delivered;
        }
    }

    private void ShowResult(string targetTitle, string message)
    {
        delivered = true;
        title.Parent.Visible = modes.Visible = evidenceFrame.Visible = evidenceLabel.Visible = preview.Visible = execute.Visible = false;
        cancel.Text = cancel.AccessibleName = "关闭";
        ActiveControl = cancel;
        ShowMessage(targetTitle + " · " + message);
        progressTimer.Start();
    }

    private async Task RefreshProgress()
    {
        if (!Visible || Busy || checkingProgress || progressComplete) return;
        checkingProgress = true;
        try
        {
            string id = OverlayAppearance.Text(source, "id");
            Dictionary<string, object> result = await Task.Run(delegate
            {
                return bridge.Command(new[] { "progress", "--host", anchor.Host.Kind, "--id=" + id });
            });
            if (IsDisposed || Busy) return;
            if (OverlayAppearance.Text(result, "ok") != "True")
            {
                ShowMessage(OverlayAppearance.Text(result, "message"));
                return;
            }
            retry.Visible = OverlayAppearance.Text(result, "needs_retry") == "True";
            string target = OverlayAppearance.Text(result, "url");
            if (IsHandoffLink(target))
            {
                url = target;
                copyLink.Visible = true;
                link.Visible = OverlayAppearance.Text(result, "turn_completed") == "True";
            }
            if (OverlayAppearance.Text(result, "ready") == "True")
            {
                retry.Visible = false;
                progressComplete = true;
                progressTimer.Stop();
            }
            string message = OverlayAppearance.Text(result, "title") + " · " + OverlayAppearance.Text(result, "message");
            if (message != feedback.Text) ShowMessage(message);
            OpenWhenDelivered(result);
        }
        catch (Exception) { }
        finally { checkingProgress = false; }
    }

    private void OpenWhenDelivered(Dictionary<string, object> result)
    {
        if (!openOnDelivery || !IsHandoffLink(url) || OverlayAppearance.Text(result, "turn_completed") != "True") return;
        openOnDelivery = false;
        if (!TryOpenHandoffLink()) ShowMessage(feedback.Text + "。可点击「打开新会话」继续。");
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
        return System.Text.RegularExpressions.Regex.IsMatch(value, @"^codex://threads/[A-Za-z0-9_-]+\z");
    }

    private void ShowMessage(string text)
    {
        feedback.Text = text;
        feedback.Visible = true;
        ResizeCard();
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
        Rectangle screen = Screen.FromRectangle(Bounds).WorkingArea;
        previewWindow = new Form { Text = "六章节交接预览", Size = new Size(Math.Min(Dip(660), screen.Width), Math.Min(Dip(515), screen.Height)),
            StartPosition = FormStartPosition.CenterParent, ShowInTaskbar = false, TopMost = true,
            BackColor = OverlayAppearance.CardSurface, ForeColor = OverlayAppearance.Ink };
        TextBox document = new TextBox { Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical,
            Dock = DockStyle.Fill, Text = markdown.Replace("\r\n", "\n").Replace("\n", "\r\n"), Font = Font,
            BackColor = OverlayAppearance.CardSurface, ForeColor = OverlayAppearance.Ink };
        Button copy = new Button { Text = "复制 Markdown", Height = Dip(32), BackColor = OverlayAppearance.CardTile };
        copy.Click += delegate { if (Copy(markdown)) ShowMessage("已复制 Markdown"); };
        copy.Dock = DockStyle.Bottom;
        previewWindow.Controls.Add(document);
        previewWindow.Controls.Add(copy);
        previewWindow.FormClosed += delegate { previewWindow = null; };
        previewWindow.Show(this);
    }
}
