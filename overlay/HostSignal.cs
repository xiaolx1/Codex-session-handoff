using System;
using System.Diagnostics;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Automation;

internal sealed class HostSignal
{
    public IntPtr Window;
    public string Kind;
    public string Title;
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
                Condition listName = new OrCondition(
                    new PropertyCondition(AutomationElement.NameProperty, project + " 中的聊天"),
                    new PropertyCondition(AutomationElement.NameProperty, "Chats in " + project));
                var lists = root.FindAll(TreeScope.Descendants, new AndCondition(listName,
                    new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.List)));
                if (lists.Count != 1) return true;
                var matches = lists[0].FindAll(TreeScope.Descendants, new AndCondition(
                    new PropertyCondition(AutomationElement.NameProperty, title),
                    new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button)));
                seen = matches.Count == 1;
            }
            catch (Exception) { }
            return !seen;
        }, IntPtr.Zero);
        return seen;
    }

    internal void ReadChatTitle(AutomationElement root)
    {
        AutomationElement toolbar = root.FindFirst(TreeScope.Descendants, new AndCondition(
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.ToolBar),
            new OrCondition(new PropertyCondition(AutomationElement.NameProperty, "Chat toolbar"),
                            new PropertyCondition(AutomationElement.NameProperty, "聊天工具栏"))));
        if (toolbar != null)
        {
            AutomationElement heading = toolbar.FindFirst(TreeScope.Descendants,
                new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Text));
            if (heading != null && !string.IsNullOrWhiteSpace(heading.Current.Name))
            {
                Title = heading.Current.Name;
                return;
            }
        }
        AutomationElement document = root.FindFirst(TreeScope.Descendants, new OrCondition(
            new PropertyCondition(AutomationElement.AutomationIdProperty, "RootWebArea"),
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Document)));
        if (document != null && !string.IsNullOrWhiteSpace(document.Current.Name))
            Title = document.Current.Name;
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
