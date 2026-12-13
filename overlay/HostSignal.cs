using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Automation;

internal sealed class HostSignal
{
    public IntPtr Window;
    public string Kind;
    public string Title;
    public bool ChatHeader;
    public Rectangle Client;

    internal static HostSignal FromWindow(IntPtr window)
    {
        if (window == IntPtr.Zero || Native.IsIconic(window)) return null;
        uint pid;
        Native.GetWindowThreadProcessId(window, out pid);
        string process;
        try
        {
            using (Process owner = Process.GetProcessById((int)pid)) process = owner.ProcessName;
        }
        catch (ArgumentException) { return null; }
        catch (InvalidOperationException) { return null; }
        StringBuilder title = new StringBuilder(1024);
        Native.GetWindowText(window, title, title.Capacity);
        string name = title.ToString();
        if (!process.Equals("Codex", StringComparison.OrdinalIgnoreCase) && !Native.IsCodexPackage(pid)) return null;
        Rectangle client = Native.ClientBounds(window);
        if (client.Width < 100 || client.Height < 100) return null;
        return new HostSignal { Window = window, Kind = "codex", Title = name, Client = client };
    }

    internal bool StillShowingChat()
    {
        if (Kind != "codex") return true;
        try
        {
            HostSignal current = FromWindow(Window);
            if (current == null || current.Kind != Kind || !Native.IsWindowVisible(Window)) return false;
            current.ReadChatTitle(AutomationElement.FromHandle(Window));
            return SameChat(current);
        }
        catch (Exception) { return false; }
    }

    internal bool SameChat(HostSignal other)
    {
        return other != null && Window == other.Window && Kind == other.Kind &&
            ChatHeader == other.ChatHeader && string.Equals(Title, other.Title, StringComparison.Ordinal);
    }

    internal static bool ProjectShowsChat(string project, string title)
    {
        bool seen = false;
        Native.EnumWindows(delegate(IntPtr window, IntPtr unused)
        {
            try
            {
                if (!Native.IsWindowVisible(window)) return true;
                HostSignal host = FromWindow(window);
                if (host == null || host.Kind != "codex") return true;
                AutomationElement root = AutomationElement.FromHandle(window);
                AutomationElement list = project == null ? RecentChats(root) : ProjectChats(root, project);
                seen = FindProjectChat(list, title) != null;
            }
            catch (Exception) { }
            return !seen;
        }, IntPtr.Zero);
        return seen;
    }

    private static AutomationElement RecentChats(AutomationElement root)
    {
        // A document header, editor text or unnamed list cannot prove sidebar membership.
        Condition names = new OrCondition(
            new PropertyCondition(AutomationElement.NameProperty, "最近"),
            new PropertyCondition(AutomationElement.NameProperty, "最近聊天"),
            new PropertyCondition(AutomationElement.NameProperty, "最近的聊天"),
            new PropertyCondition(AutomationElement.NameProperty, "Recent"),
            new PropertyCondition(AutomationElement.NameProperty, "Recent chats"));
        var lists = root.FindAll(TreeScope.Descendants, new AndCondition(names,
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.List)));
        return lists.Count == 1 ? lists[0] : null;
    }

    private static AutomationElement ProjectChats(AutomationElement root, string project)
    {
        Condition listName = new OrCondition(
            new PropertyCondition(AutomationElement.NameProperty, project + " 中的聊天"),
            new PropertyCondition(AutomationElement.NameProperty, "Chats in " + project));
        var lists = root.FindAll(TreeScope.Descendants, new AndCondition(listName,
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.List)));
        return lists.Count == 1 ? lists[0] : null;
    }

    private static AutomationElement FindProjectChat(AutomationElement list, string title)
    {
        if (list == null) return null;
        var buttons = list.FindAll(TreeScope.Descendants,
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button));
        AutomationElement match = null;
        foreach (AutomationElement button in buttons)
        {
            if (!MatchesChatTitle(button.Current.Name, title)) continue;
            if (match != null) return null;
            match = button;
        }
        return match;
    }

    internal static bool ArchiveProjectChat(string project, string title, string targetTitle, bool allowHover)
    {
        bool invoked = false;
        string diag = "no-codex-window";
        Native.EnumWindows(delegate(IntPtr window, IntPtr unused)
        {
            try
            {
                if (!Native.IsWindowVisible(window)) return true;
                HostSignal host = FromWindow(window);
                if (host == null || host.Kind != "codex") return true;
                AutomationElement root = AutomationElement.FromHandle(window);
                AutomationElement list = ProjectChats(root, project);
                AutomationElement chatButton = FindProjectChat(list, title);
                AutomationElement target = FindProjectChat(list, targetTitle);
                if (chatButton == null || target == null || Automation.Compare(chatButton, target))
                {
                    diag = "project-chat-missing-or-ambiguous";
                    return true;
                }
                AutomationElement row = RowContainer(chatButton, list);
                AutomationElement archive = FindArchiveButton(row);
                if (archive != null && InvokeElement(archive))
                {
                    invoked = true;
                    diag = "inline-invoked";
                    return false;
                }
                if (!allowHover || window != Native.GetForegroundWindow())
                {
                    diag = "inline-missing hover=" + (allowHover ? "not-fg" : "disabled");
                    return true;
                }
                System.Windows.Rect rect = row.Current.BoundingRectangle;
                if (rect.IsEmpty || double.IsInfinity(rect.X) || rect.Width < 20 || rect.Height < 10)
                {
                    rect = chatButton.Current.BoundingRectangle;
                }
                Rectangle visible = Rectangle.Intersect(host.Client, Rectangle.FromLTRB(
                    (int)rect.Left, (int)rect.Top, (int)Math.Ceiling(rect.Right), (int)Math.Ceiling(rect.Bottom)));
                if (visible.IsEmpty) { diag = "row-offscreen"; return true; }
                Native.Point saved;
                bool hadCursor = Native.GetCursorPos(out saved);
                try
                {
                    int hx = visible.Left + Math.Max(4, visible.Width - Math.Min(28, visible.Width / 4));
                    int hy = visible.Top + visible.Height / 2;
                    Native.SetCursorPos(hx, hy);
                    Thread.Sleep(240);
                    list = ProjectChats(root, project);
                    chatButton = FindProjectChat(list, title);
                    target = FindProjectChat(list, targetTitle);
                    if (chatButton == null || target == null || Automation.Compare(chatButton, target))
                    {
                        diag = "project-chat-changed";
                        return true;
                    }
                    archive = FindArchiveButton(RowContainer(chatButton, list));
                    if (archive != null && InvokeElement(archive))
                    {
                        invoked = true;
                        diag = "hover-invoked";
                        return false;
                    }
                    diag = archive == null ? "hover-not-found" : "hover-invoke-failed";
                }
                finally
                {
                    if (hadCursor) Native.SetCursorPos(saved.X, saved.Y);
                }
            }
            catch (Exception ex) { diag = "err:" + ex.GetType().Name; }
            return !invoked;
        }, IntPtr.Zero);
        WriteArchiveDiag(diag, allowHover);
        return invoked;
    }

    private static bool MatchesChatTitle(string raw, string title)
    {
        if (string.IsNullOrEmpty(raw) || string.IsNullOrEmpty(title)) return false;
        string trimmed = raw.Trim();
        if (string.Equals(trimmed, title, StringComparison.Ordinal)) return true;
        int nl = trimmed.IndexOfAny(new char[] { '\r', '\n' });
        if (nl > 0 && string.Equals(trimmed.Substring(0, nl).Trim(), title, StringComparison.Ordinal)) return true;
        return false;
    }

    private static AutomationElement RowContainer(AutomationElement chatButton, AutomationElement list)
    {
        AutomationElement current = chatButton;
        TreeWalker walker = TreeWalker.ControlViewWalker;
        for (int depth = 0; depth < 3; depth++)
        {
            AutomationElement parent = walker.GetParent(current);
            if (parent == null || Automation.Compare(parent, list)) break;
            current = parent;
            if (parent.Current.ControlType == ControlType.ListItem) break;
        }
        return current;
    }

    private static AutomationElement FindArchiveButton(AutomationElement container)
    {
        if (container == null) return null;
        var buttons = container.FindAll(TreeScope.Descendants,
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button));
        AutomationElement found = null;
        int count = 0;
        foreach (AutomationElement button in buttons)
        {
            string name = (button.Current.Name ?? "").Trim();
            if (name.Length == 0) continue;
            if (name.IndexOf("取消归档", StringComparison.Ordinal) >= 0 ||
                name.IndexOf("unarchive", StringComparison.OrdinalIgnoreCase) >= 0) continue;
            if (name.IndexOf("归档", StringComparison.Ordinal) >= 0 ||
                name.IndexOf("archive", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                found = button;
                count++;
            }
        }
        return count == 1 ? found : null;
    }

    private static bool InvokeElement(AutomationElement element)
    {
        object pattern;
        if (element.TryGetCurrentPattern(InvokePattern.Pattern, out pattern))
        {
            ((InvokePattern)pattern).Invoke();
            return true;
        }
        return false;
    }

    private static void WriteArchiveDiag(string diag, bool allowHover)
    {
        try
        {
            File.WriteAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "last_archive.log"),
                DateTime.Now.ToString("HH:mm:ss") + " hover=" + (allowHover ? "1" : "0") + " " + diag);
        }
        catch { }
    }

    internal void ReadChatTitle(AutomationElement root)
    {
        ChatHeader = false;
        var visible = new PropertyCondition(AutomationElement.IsOffscreenProperty, false);
        var documentType = new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Document);
        var chatToolbar = new AndCondition(visible,
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.ToolBar),
            new OrCondition(new PropertyCondition(AutomationElement.NameProperty, "Chat toolbar"),
                            new PropertyCondition(AutomationElement.NameProperty, "聊天工具栏")));
        var toolbars = root.FindAll(TreeScope.Descendants, chatToolbar);
        if (toolbars.Count > 1)
        {
            Title = string.Empty;
            return;
        }
        string documentName = null;
        AutomationElement toolbar = toolbars.Count == 1 ? toolbars[0] : null;
        if (toolbar != null)
        {
            var documentWalker = new TreeWalker(documentType);
            var cache = new CacheRequest();
            cache.Add(AutomationElement.IsOffscreenProperty);
            cache.Add(AutomationElement.AutomationIdProperty);
            cache.Add(AutomationElement.NameProperty);
            AutomationElement document = documentWalker.GetParent(toolbar, cache);
            if (document != null)
            {
                var info = document.Cached;
                if (info.IsOffscreen || documentWalker.GetParent(document) != null)
                {
                    Title = string.Empty;
                    return;
                }
                documentName = info.Name;
                if (info.AutomationId == "RootWebArea" && !string.IsNullOrWhiteSpace(documentName))
                {
                    string headerName = DirectTitleName(toolbar, ControlType.Button);
                    if (!string.IsNullOrWhiteSpace(headerName))
                    {
                        // The toolbar and document can briefly report different chats during navigation.
                        ChatHeader = string.Equals(headerName, documentName, StringComparison.Ordinal);
                        Title = ChatHeader ? headerName : string.Empty;
                        return;
                    }
                }
            }
        }
        if (documentName == null)
        {
            var fallbackDocuments = root.FindAll(TreeScope.Descendants, new AndCondition(visible, documentType));
            if (fallbackDocuments.Count > 1)
            {
                Title = string.Empty;
                return;
            }
            if (fallbackDocuments.Count == 1) documentName = fallbackDocuments[0].Current.Name;
        }
        if (!string.IsNullOrWhiteSpace(documentName)) Title = documentName;
        else if (toolbar != null)
        {
            string heading = DirectTitleName(toolbar, ControlType.Text);
            if (!string.IsNullOrWhiteSpace(heading)) Title = heading;
        }
    }

    private static string DirectTitleName(AutomationElement toolbar, ControlType role)
    {
        // The control view flattens the group containing the toolbar's auxiliary buttons.
        var walker = TreeWalker.RawViewWalker;
        var cache = new CacheRequest();
        cache.Add(AutomationElement.ControlTypeProperty);
        cache.Add(AutomationElement.IsOffscreenProperty);
        cache.Add(AutomationElement.NameProperty);
        string name = null;
        for (var child = walker.GetFirstChild(toolbar, cache); child != null; child = walker.GetNextSibling(child, cache))
        {
            var item = child.Cached;
            if (item.ControlType != role || item.IsOffscreen) continue;
            if (name != null) return null;
            name = item.Name ?? string.Empty;
        }
        return name;
    }
}

internal static class Native
{
    [StructLayout(LayoutKind.Sequential)] internal struct Rect { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] internal struct Point { public int X, Y; }
    internal delegate bool EnumCallback(IntPtr handle, IntPtr parameter);

    [DllImport("user32.dll")] internal static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] internal static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] internal static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] internal static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] internal static extern bool GetClientRect(IntPtr window, out Rect rect);
    [DllImport("user32.dll")] internal static extern bool GetWindowRect(IntPtr window, out Rect rect);
    [DllImport("user32.dll")] internal static extern bool ClientToScreen(IntPtr window, ref Point point);
    [DllImport("user32.dll")] internal static extern bool GetCursorPos(out Point point);
    [DllImport("user32.dll")] internal static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] internal static extern bool EnumWindows(EnumCallback callback, IntPtr data);
    [DllImport("user32.dll")] internal static extern int GetWindowLong(IntPtr window, int index);
    [DllImport("user32.dll")] internal static extern short GetAsyncKeyState(int key);
    [DllImport("user32.dll")] internal static extern uint GetDpiForWindow(IntPtr window);
    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    internal static extern bool SystemParametersInfo(uint action, uint parameter,
        [MarshalAs(UnmanagedType.Bool)] out bool enabled, uint update);
    [DllImport("user32.dll")] internal static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] internal static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] internal static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    internal static extern int GetWindowText(IntPtr window, StringBuilder title, int size);
    [DllImport("kernel32.dll")] private static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern int GetPackageFamilyName(IntPtr process, ref uint length, StringBuilder name);

    internal static bool IsCodexPackage(uint pid)
    {
        IntPtr process = OpenProcess(0x1000, false, pid);
        if (process == IntPtr.Zero) return false;
        try
        {
            uint size = 256;
            StringBuilder name = new StringBuilder((int)size);
            return GetPackageFamilyName(process, ref size, name) == 0 &&
                name.ToString().Equals("OpenAI.Codex_2p2nqsd0c76g0", StringComparison.OrdinalIgnoreCase);
        }
        catch (EntryPointNotFoundException) { return false; }
        finally { CloseHandle(process); }
    }

    internal static Rectangle ClientBounds(IntPtr window)
    {
        Rect rect;
        Point origin = new Point();
        if (!GetClientRect(window, out rect) || !ClientToScreen(window, ref origin)) return Rectangle.Empty;
        return new Rectangle(origin.X, origin.Y, rect.Right, rect.Bottom);
    }

    internal static float Scale(IntPtr window)
    {
        try
        {
            uint dpi = GetDpiForWindow(window);
            if (dpi > 0) return dpi / 96f;
        }
        catch (EntryPointNotFoundException) { }
        return 1f;
    }
}
