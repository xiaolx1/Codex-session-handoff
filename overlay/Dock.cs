using System;
using System.Collections.Generic;
using System.Drawing;
using System.Windows.Automation;

internal sealed class Dock
{
    private const int WideWidth = 130;
    private const int CompactWidth = 118;
    internal const int UsageWidth = 25;
    public HostSignal Host;
    public Rectangle Bounds;
    public bool Compact;
    public float Scale;
    public bool HideUsageIcon;
    internal int UsageInset { get { return Host.Kind == "codex" && !HideUsageIcon ? UsageWidth : 0; } }

    internal static Dock Probe(HostSignal host)
    {
        AutomationElement root = AutomationElement.FromHandle(host.Window);
        host.ReadChatTitle(root);
        float scale = Native.Scale(host.Window);
        Rectangle anchor;
        Rectangle editor;
        AutomationElement context = root.FindFirst(TreeScope.Descendants, new OrCondition(
            new PropertyCondition(AutomationElement.NameProperty, "Context usage", PropertyConditionFlags.IgnoreCase),
            new PropertyCondition(AutomationElement.NameProperty, "上下文用量")));
        AutomationElement prose = root.FindFirst(TreeScope.Descendants, new OrCondition(
            new PropertyCondition(AutomationElement.ClassNameProperty, "ProseMirror"),
            new PropertyCondition(AutomationElement.AutomationIdProperty, "ProseMirror")));
        editor = VisibleBounds(prose, host.Client);
        if (editor.IsEmpty) editor = BottomEditor(root, host.Client, scale, "ProseMirror");
        anchor = VisibleBounds(context, host.Client);
        if (anchor.IsEmpty && !editor.IsEmpty) anchor = ContextButton(root, host.Client, editor, scale);
        if (anchor.IsEmpty || editor.IsEmpty || anchor.Top < editor.Top - 15 * scale ||
            anchor.Top > editor.Bottom + 130 * scale) return null;
        List<Rectangle> obstacles = new List<Rectangle>();
        uint ownPid;
        using (var process = System.Diagnostics.Process.GetCurrentProcess()) ownPid = (uint)process.Id;
        Native.EnumWindows(delegate(IntPtr window, IntPtr unused)
        {
            Native.Rect bounds;
            uint windowPid;
            Native.GetWindowThreadProcessId(window, out windowPid);
            if (windowPid != ownPid && window != host.Window && Native.IsWindowVisible(window) &&
                (Native.GetWindowLong(window, -20) & 8) != 0 && Native.GetWindowRect(window, out bounds))
            {
                Rectangle other = Rectangle.FromLTRB(bounds.Left, bounds.Top, bounds.Right, bounds.Bottom);
                if (other.Width > 0 && other.Width < 320 * scale && other.Height > 0 && other.Height < 80 * scale)
                    obstacles.Add(other);
            }
            return true;
        }, IntPtr.Zero);

        int height = (int)Math.Round(28 * scale);
        int right = anchor.Left - (int)Math.Round(10 * scale);
        int y = anchor.Top + (anchor.Height - height) / 2;
        int left = Math.Max(host.Client.Left + 8, editor.Left);
        int[] widths = host.Kind == "codex" ? new int[] { WideWidth, CompactWidth, CompactWidth } : new int[] { WideWidth, CompactWidth };
        for (int layout = 0; layout < widths.Length; layout++)
        {
            int width = widths[layout];
            bool hideUsage = layout == 2;
            int pixels = (int)Math.Round((width + (host.Kind == "codex" && !hideUsage ? UsageWidth : 0)) * scale);
            Rectangle candidate = new Rectangle(right - pixels, y, pixels, height);
            bool moved;
            do
            {
                moved = false;
                foreach (Rectangle other in obstacles)
                {
                    if (!candidate.IntersectsWith(other)) continue;
                    candidate.X = other.Left - (int)Math.Round(8 * scale) - pixels;
                    moved = true;
                }
            } while (moved);
            if (candidate.Left >= left && host.Client.Contains(candidate))
                return new Dock { Host = host, Bounds = candidate, Compact = width == CompactWidth, Scale = scale, HideUsageIcon = hideUsage };
        }
        return null;
    }

    private static Rectangle ContextButton(AutomationElement root, Rectangle client, Rectangle editor, float scale)
    {
        AutomationElementCollection buttons = root.FindAll(TreeScope.Descendants, new AndCondition(
            new PropertyCondition(AutomationElement.IsOffscreenProperty, false),
            new OrCondition(
                new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button),
                new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Image))));
        foreach (AutomationElement button in buttons)
        {
            string name = button.Current.Name;
            if (!name.StartsWith("Context usage", StringComparison.OrdinalIgnoreCase) &&
                !name.StartsWith("上下文用量", StringComparison.Ordinal)) continue;
            Rectangle bounds = VisibleBounds(button, client);
            if (!bounds.IsEmpty && bounds.Top >= editor.Top - 15 * scale &&
                bounds.Top <= editor.Bottom + 130 * scale) return bounds;
        }
        return Rectangle.Empty;
    }

    private static Rectangle BottomEditor(AutomationElement root, Rectangle client, float scale, string className)
    {
        AutomationElementCollection fields = root.FindAll(TreeScope.Descendants, new AndCondition(
            new PropertyCondition(AutomationElement.IsOffscreenProperty, false),
            new PropertyCondition(AutomationElement.IsKeyboardFocusableProperty, true),
            new OrCondition(new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Edit),
                            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Document))));
        Rectangle result = Rectangle.Empty;
        foreach (AutomationElement field in fields)
        {
            if (className != null && Array.IndexOf(field.Current.ClassName.Split(' '), className) < 0) continue;
            Rectangle current = VisibleBounds(field, client);
            if (current.Width < 160 * scale || current.Height < 20 * scale || current.Height > 220 * scale ||
                current.Bottom < client.Top + client.Height * .62 || field.Current.IsPassword) continue;
            if (current.Bottom > result.Bottom) result = current;
        }
        return result;
    }

    private static Rectangle VisibleBounds(AutomationElement element, Rectangle client)
    {
        if (element == null || element.Current.IsOffscreen) return Rectangle.Empty;
        System.Windows.Rect rect = element.Current.BoundingRectangle;
        if (rect.IsEmpty || double.IsInfinity(rect.X) || double.IsInfinity(rect.Y)) return Rectangle.Empty;
        return Rectangle.Intersect(client, Rectangle.FromLTRB((int)rect.Left, (int)rect.Top,
            (int)Math.Ceiling(rect.Right), (int)Math.Ceiling(rect.Bottom)));
    }
}
