using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.Windows.Forms;

internal static class OverlayAppearance
{
    private static readonly bool Light = Equals(Microsoft.Win32.Registry.GetValue(
        @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize", "AppsUseLightTheme", 0), 1);
    internal static readonly Color Ink = Palette(23, 241, SystemColors.WindowText);
    internal static readonly Color CardSurface = Palette(250, 24, SystemColors.Window);
    internal static readonly Color CardOutline = Palette(211, 58, SystemColors.WindowText);
    internal static readonly Color CardTile = Palette(242, 34, SystemColors.Window);
    internal static readonly Color CardMuted = Palette(83, 184, SystemColors.WindowText);
    internal static readonly Color CardBlue = SystemInformation.HighContrast ? SystemColors.Highlight : Color.FromArgb(28, 99, 207);
    internal static readonly Color PrimaryInk = SystemInformation.HighContrast ? SystemColors.HighlightText : Color.White;
    internal static readonly Color FocusInk = SystemInformation.HighContrast ? SystemColors.HotTrack : Light ? Color.FromArgb(21, 77, 171) : Color.FromArgb(147, 197, 253);
    private static readonly FontFamily CapsuleFont = new FontFamily("Microsoft YaHei UI");

    private static Color Palette(int light, int dark, Color highContrast)
    {
        if (SystemInformation.HighContrast) return highContrast;
        int tone = Light ? light : dark;
        return Color.FromArgb(tone, tone, tone);
    }

    internal static string Text(Dictionary<string, object> data, string key)
    {
        object value;
        return data != null && data.TryGetValue(key, out value) && value != null
            ? Convert.ToString(value, CultureInfo.InvariantCulture) : "";
    }

    internal static Dictionary<string, object> Map(Dictionary<string, object> data, string key)
    {
        object value;
        return data != null && data.TryGetValue(key, out value) ? value as Dictionary<string, object> : null;
    }

    internal static Color Lamp(string state)
    {
        switch (state)
        {
            case "yellow": return Color.FromArgb(234, 179, 8);
            case "orange": return Color.FromArgb(249, 115, 22);
            case "red": return Color.FromArgb(239, 68, 68);
            case "green": return Color.FromArgb(34, 197, 94);
            default: return CardMuted;
        }
    }

    internal static Color CompressionLamp(Dictionary<string, object> health)
    {
        return Lamp(CompressionState(health));
    }

    internal static string CompressionState(Dictionary<string, object> health)
    {
        if (Text(health, "handoff_pending") == "True") return "red";
        string state = Text(health, "compression_state");
        if (state == "green" || state == "yellow" || state == "orange" || state == "red" || state == "gray")
            return state;
        int count;
        if (!int.TryParse(Text(health, "compaction_count"), NumberStyles.Integer, CultureInfo.InvariantCulture, out count))
            return "gray";
        switch (Math.Min(count, 5))
        {
            case 0:
            case 1:
            case 2: return "green";
            case 3: return "yellow";
            case 4: return "orange";
            case 5: return "red";
            default: return "gray";
        }
    }

    internal static bool PulseLamp(string state)
    {
        return (state == "orange" || state == "red") && SystemInformation.IsMenuAnimationEnabled;
    }

    internal static string CompressionTitle(Dictionary<string, object> health)
    {
        string count = Text(health, "compaction_count");
        if (count.Length == 0) return "压缩次数待确认";
        return "已压缩 " + count + " 次" + (Text(health, "count_incomplete") == "True" ? "以上" : "");
    }

    internal static string StateTitle(string state)
    {
        switch (state)
        {
            case "green": return "上下文状态";
            case "yellow": return "留意交接时机";
            case "orange": return "准备交接";
            case "red": return "建议交接";
            case "gray": return "等待上下文读数";
            default: return "正在读取会话";
        }
    }

    internal static GraphicsPath Rounded(RectangleF bounds, float diameter)
    {
        GraphicsPath path = new GraphicsPath();
        path.AddArc(bounds.Left, bounds.Top, diameter, diameter, 180, 90);
        path.AddArc(bounds.Right - diameter, bounds.Top, diameter, diameter, 270, 90);
        path.AddArc(bounds.Right - diameter, bounds.Bottom - diameter, diameter, diameter, 0, 90);
        path.AddArc(bounds.Left, bounds.Bottom - diameter, diameter, diameter, 90, 90);
        path.CloseFigure();
        return path;
    }

    internal static void Shape(Form form, float diameter)
    {
        Region old = form.Region;
        using (GraphicsPath path = Rounded(new RectangleF(0, 0, form.Width, form.Height), diameter))
            form.Region = new Region(path);
        if (old != null) old.Dispose();
    }

    internal static Rectangle ActionBounds(Size size, float scale, int leftInset = 0)
    {
        int inset = (int)Math.Round(4 * scale);
        int width = (size.Width - (int)Math.Round((20 + leftInset) * scale)) / 2 - 2 * inset;
        return new Rectangle(size.Width - width - inset, inset, width, size.Height - 2 * inset);
    }

    internal static Rectangle UsageBounds(Size size, float scale)
    {
        return new Rectangle(0, 0, (int)Math.Round(Dock.UsageWidth * scale), size.Height);
    }

    internal static void PaintUsageIcon(Graphics g, Size size, float scale, bool hover)
    {
        PaintUsageIconFrame(g, size, scale, hover, (uint)Environment.TickCount / 1400.0 * Math.PI * 2);
    }

    internal static void PaintUsageIconFrame(Graphics g, Size size, float scale, bool hover, double phase)
    {
        Rectangle bounds = UsageBounds(size, scale);
        for (int i = 0; i < 4; i++)
        {
            double wave = (1 + Math.Sin(phase - i * .8)) / 2;
            float height = (float)(4.5 + 6.5 * wave) * scale;
            Color color = Color.FromArgb((int)(98 + 49 * wave), (int)(167 + 30 * wave), (int)(211 + 42 * wave));
            if (hover) color = Color.FromArgb((int)(147 + 32 * wave), (int)(197 + 24 * wave), 255);
            using (Pen bar = new Pen(color, (hover ? 2.35f : 2) * scale))
            {
                bar.StartCap = bar.EndCap = LineCap.Round;
                float x = (10 + i * 3.5f) * scale;
                g.DrawLine(bar, x, (bounds.Height - height) / 2, x, (bounds.Height + height) / 2);
            }
        }
    }

    internal static void PaintCapsuleLabel(Graphics g, string text, float fontSize, RectangleF area, Color ink)
    {
        // Center the visible glyphs, including mixed digits and CJK, rather than their font line box.
        using (GraphicsPath glyphs = new GraphicsPath())
        using (StringFormat format = StringFormat.GenericTypographic)
        using (Matrix position = new Matrix())
        using (Brush fill = new SolidBrush(ink))
        {
            glyphs.AddString(text, CapsuleFont, (int)FontStyle.Regular, fontSize, PointF.Empty, format);
            RectangleF visible = glyphs.GetBounds();
            float fit = Math.Min(1, area.Width / visible.Width);
            position.Translate(area.Left + (area.Width - visible.Width * fit) / 2 - visible.Left * fit,
                               area.Top + (area.Height - visible.Height * fit) / 2 - visible.Top * fit);
            position.Scale(fit, fit);
            glyphs.Transform(position);
            g.FillPath(fill, glyphs);
        }
    }

    internal static double? Number(Dictionary<string, object> data, string key)
    {
        double number;
        if (double.TryParse(Text(data, key), NumberStyles.Float, CultureInfo.InvariantCulture, out number)
            && !double.IsNaN(number) && !double.IsInfinity(number)) return number;
        return null;
    }

    internal static string ContextPercent(Dictionary<string, object> health)
    {
        double? ratio = Number(health, "context_ratio");
        return ratio.HasValue ? ratio.Value.ToString("0%", CultureInfo.InvariantCulture) : "—";
    }

    internal static void PaintCapsule(Graphics g, Size size, Dock dock, Dictionary<string, object> health, bool hover, bool usageHover = false, bool usageOnly = false)
    {
        g.SmoothingMode = SmoothingMode.AntiAlias;
        float scale = dock.Scale;
        string state = CompressionState(health);
        Color lamp = Lamp(state);
        using (GraphicsPath path = Rounded(new RectangleF(.5f, .5f, size.Width - 1, size.Height - 1), size.Height - 1))
        using (Brush fill = new SolidBrush(hover ? CardTile : CardSurface))
        using (Pen edge = new Pen(CardOutline))
        {
            g.FillPath(fill, path);
            g.DrawPath(edge, path);
        }
        if (dock.UsageInset != 0) PaintUsageIcon(g, size, scale, usageHover);
        // Animation invalidates only the icon. Preserve its rounded background and edge,
        // but avoid rebuilding status glyphs and lamps outside the paint clip.
        if (usageOnly) return;
        g.ScaleTransform(scale, scale);
        g.TranslateTransform(dock.UsageInset, 0);
        float height = size.Height / scale;
        float middle = height / 2;
        Size legacySize = new Size(size.Width - (int)Math.Round(dock.UsageInset * scale), size.Height);
        Rectangle action = ActionBounds(legacySize, scale);
        float statusX = (legacySize.Width - action.Right) / scale;
        float lampX = statusX + (dock.Compact ? 7 : 9);
        int alpha = PulseLamp(state)
            ? 36 + (int)(24 * (1 + Math.Sin(Environment.TickCount / 450.0))) : 48;
        using (Brush halo = new SolidBrush(Color.FromArgb(alpha, lamp)))
        using (Brush dot = new SolidBrush(lamp))
        {
            g.FillEllipse(halo, lampX - 5, middle - 5, 10, 10);
            g.FillEllipse(dot, lampX - 3, middle - 3, 6, 6);
        }
        string percentage = ContextPercent(health);
        string count = Text(health, "compaction_count");
        if (count.Length == 0) count = "—";
        if (Text(health, "count_incomplete") == "True") count += "+";
        float badgeX = (legacySize.Width / scale - 20) / 2;
        RectangleF badge = new RectangleF(badgeX, middle - 10, 20, 20);
        using (Brush fill = new SolidBrush(CardTile))
        using (Pen edge = new Pen(CardOutline, .75f))
        {
            g.FillEllipse(fill, badge);
            g.DrawEllipse(edge, badge);
        }
        RectangleF badgeLabel = badge;
        badgeLabel.Inflate(-3, 0);
        PaintCapsuleLabel(g, count, 11, badgeLabel, Ink);
        float percentX = lampX + 7;
        float percentWidth = statusX + action.Width / scale - percentX - 1;
        PaintCapsuleLabel(g, percentage == "—" ? "—%" : percentage, 11,
                          new RectangleF(percentX, 0, percentWidth, height), Ink);
    }

    internal static string Tokens(double? value)
    {
        if (!value.HasValue) return "—";
        if (value.Value < 1000) return ((long)Math.Round(value.Value)).ToString(CultureInfo.InvariantCulture);
        return (value.Value / 1000).ToString("0.#", CultureInfo.InvariantCulture) + "K";
    }

    internal static System.Collections.IList List(Dictionary<string, object> data, string key)
    {
        object value;
        return data != null && data.TryGetValue(key, out value) ? value as System.Collections.IList : null;
    }

    internal static Color CategoryColor(string key)
    {
        switch (key)
        {
            case "messages": return Color.FromArgb(34, 197, 94);
            case "builtin_tools": return Color.FromArgb(234, 122, 46);
            case "system_prompt": return Color.FromArgb(136, 150, 171);
            case "skills_plugins": return Color.FromArgb(218, 165, 32);
            case "subagents": return Color.FromArgb(158, 102, 232);
            case "mcp_tools": return Color.FromArgb(219, 92, 152);
            case "compaction_summary": return Color.FromArgb(72, 172, 232);
            default: return CardMuted;
        }
    }

    internal static Color WaterBarColor(Dictionary<string, object> health)
    {
        switch (Text(health, "context_state"))
        {
            case "red": return Color.FromArgb(239, 68, 68);
            case "orange": return Color.FromArgb(245, 130, 32);
            case "yellow": return Color.FromArgb(228, 162, 22);
            default: return CardBlue;
        }
    }

    internal static string FormatModelLabel(Dictionary<string, object> health)
    {
        string model = Text(health, "model");
        if (model.Length == 0) return "";
        string effort = Text(health, "reasoning_effort");
        if (effort.Length == 0) return model;
        string titled = char.ToUpperInvariant(effort[0]) + effort.Substring(1).ToLowerInvariant();
        return model + " (" + titled + ")";
    }

    internal static void CardBox(Graphics g, RectangleF area, float radius, Color face, Color edge)
    {
        using (GraphicsPath box = Rounded(area, Math.Min(radius * 2, Math.Min(area.Width, area.Height))))
        using (Brush fill = new SolidBrush(face))
        {
            g.FillPath(fill, box);
            if (!edge.IsEmpty) using (Pen border = new Pen(edge, .75f)) g.DrawPath(border, box);
        }
    }

    internal static void CardLabel(Graphics g, string text, RectangleF area, float size, Color color,
                                   FontStyle weight = FontStyle.Regular, StringAlignment align = StringAlignment.Near)
    {
        using (Font font = new Font(CapsuleFont, size, weight, GraphicsUnit.Pixel))
        using (Brush brush = new SolidBrush(color))
        using (StringFormat format = StringFormat.GenericTypographic)
        {
            format.Alignment = align;
            format.LineAlignment = StringAlignment.Center;
            format.FormatFlags = StringFormatFlags.NoWrap;
            format.Trimming = StringTrimming.EllipsisCharacter;
            g.DrawString(text, font, brush, area, format);
        }
    }

    internal static void CardLamp(Graphics g, float x, float y, Color color)
    {
        using (Brush glow = new SolidBrush(Color.FromArgb(58, color))) g.FillEllipse(glow, x - 7, y - 7, 14, 14);
        using (Brush dot = new SolidBrush(color)) g.FillEllipse(dot, x - 4, y - 4, 8, 8);
    }

    private static readonly string[] HandoffSteps = { "整理", "创建", "接手", "收尾" };

    internal static void DrawHandoffProgress(Graphics g, RectangleF area, int step, string status,
                                             double? elapsed, double? stageElapsed, bool observed, bool compact = false)
    {
        bool done = status == "done";
        bool longWait = !done && stageElapsed >= 30 && (status == "running" || status == "waiting");
        string state;
        Color active = FocusInk;
        Color success = Light ? Color.FromArgb(24, 103, 65) : Color.FromArgb(134, 218, 175);
        Color warning = Light ? Color.FromArgb(135, 79, 11) : Color.FromArgb(250, 198, 112);
        Color danger = Light ? Color.FromArgb(164, 48, 43) : Color.FromArgb(255, 161, 150);
        switch (status)
        {
            case "done": state = "交接完成"; active = success; break;
            case "retry": state = "等待操作"; active = warning; break;
            case "blocked": state = "交接受阻"; active = danger; break;
            case "connection": state = "连接中断，结果待核对"; active = danger; break;
            case "reconnecting":
            case "reading": state = "进度暂时读不到，正在重试"; active = warning; break;
            default:
                state = longWait ? "这一步已等待较久" : status == "waiting" ? "等待确认" : "正在进行";
                if (longWait) active = warning;
                break;
        }

        if (SystemInformation.HighContrast) active = SystemColors.WindowText;
        // The card itself provides the surface; avoid a second nested panel.
        using (Pen separator = new Pen(CardOutline)) g.DrawLine(separator, area.X, area.Y, area.Right, area.Y);
        CardLabel(g, state, new RectangleF(area.X, area.Y + 5, area.Width - (compact ? 106 : 125), 21),
                  compact ? 12 : 14, active, FontStyle.Regular);
        if (elapsed.HasValue)
            CardLabel(g, "已用 " + FormatDuration(elapsed.Value), new RectangleF(area.Right - (compact ? 100 : 112), area.Y + 5, 100, 21),
                      compact ? 12 : 14, Ink, FontStyle.Regular, StringAlignment.Far);

        float spacing = area.Width / HandoffSteps.Length;
        float lineY = area.Y + (compact ? 32 : 35);
        float first = area.X + spacing / 2;
        using (Pen completed = new Pen(active, 1.5f))
        using (Pen pending = new Pen(CardOutline, 1.5f))
        using (Brush completedDot = new SolidBrush(active))
        {
            for (int i = 1; i < HandoffSteps.Length; i++)
                g.DrawLine(done || i <= step ? completed : pending, first + (i - 1) * spacing + 7, lineY,
                           first + i * spacing - 7, lineY);
            for (int i = 0; i < HandoffSteps.Length; i++)
            {
                float center = first + i * spacing;
                if (i == step && !done) g.DrawEllipse(completed, center - 5, lineY - 5, 10, 10);
                else if (done || i < step) g.FillEllipse(completedDot, center - 3.5f, lineY - 3.5f, 7, 7);
                else g.DrawEllipse(pending, center - 3.5f, lineY - 3.5f, 7, 7);
                CardLabel(g, HandoffSteps[i], new RectangleF(center - spacing / 2, area.Y + (compact ? 40 : 43), spacing, 22),
                          compact ? 12 : 14, i == step && !done ? active : done || i < step ? Ink : CardMuted,
                          i == step && !done ? FontStyle.Bold : FontStyle.Regular, StringAlignment.Center);
            }
        }

        if (!done)
        {
            string timing = stageElapsed.HasValue
                ? (observed ? "此阶段已观察 " : "此阶段已用 ") + FormatDuration(stageElapsed.Value) : "正在读取当前阶段";
            CardLabel(g, timing, new RectangleF(area.X, area.Y + (compact ? 65 : 73), area.Width, 22), compact ? 11.5f : 13, CardMuted);
        }
    }

    private static string FormatDuration(double seconds)
    {
        TimeSpan age = TimeSpan.FromSeconds(Math.Floor(seconds));
        return age.TotalHours >= 1 ? string.Format("{0}:{1:00}:{2:00}", (int)age.TotalHours, age.Minutes, age.Seconds)
                                   : string.Format("{0}:{1:00}", age.Minutes, age.Seconds);
    }
}

internal sealed class CapsuleActionButton : Button
{
    private float scale = 1;

    internal CapsuleActionButton()
    {
        SetStyle(ControlStyles.Selectable, false);
        Text = AccessibleName = "交接";
        TabStop = false;
        FlatStyle = FlatStyle.Flat;
        FlatAppearance.BorderSize = 0;
        FlatAppearance.MouseOverBackColor = OverlayAppearance.CardOutline;
        FlatAppearance.MouseDownBackColor = OverlayAppearance.CardOutline;
        BackColor = OverlayAppearance.CardTile;
        ForeColor = OverlayAppearance.Ink;
        Cursor = Cursors.Hand;
        UseVisualStyleBackColor = false;
    }

    internal void Place(Rectangle bounds, float scale)
    {
        this.scale = scale;
        Bounds = bounds;
        Region oldRegion = Region;
        using (GraphicsPath path = OverlayAppearance.Rounded(new RectangleF(0, 0, Width, Height), Height))
            Region = new Region(path);
        if (oldRegion != null) oldRegion.Dispose();
    }

    protected override void OnPaint(PaintEventArgs args)
    {
        bool hovered = ClientRectangle.Contains(PointToClient(Cursor.Position));
        Color fill = BackColor;
        if (hovered) fill = Capture && (MouseButtons & MouseButtons.Left) != 0
            ? FlatAppearance.MouseDownBackColor : FlatAppearance.MouseOverBackColor;
        Graphics graphics = args.Graphics;
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        graphics.ScaleTransform(scale, scale);
        RectangleF bounds = new RectangleF(0, 0, ClientSize.Width / scale, ClientSize.Height / scale);
        using (GraphicsPath shape = OverlayAppearance.Rounded(bounds, bounds.Height))
        using (Brush background = new SolidBrush(fill)) graphics.FillPath(background, shape);
        OverlayAppearance.PaintCapsuleLabel(graphics, Text, 11, bounds, ForeColor);
    }
}

internal class FloatingCard : Form
{
    private readonly bool passive;
    private Timer transition;
    private readonly Stopwatch motionClock = new Stopwatch();
    private double startOpacity, endOpacity;
    internal bool ClosingVisually { get { return transition != null && transition.Enabled && endOpacity == 0; } }
    internal FloatingCard(bool passive)
    {
        this.passive = passive;
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        StartPosition = FormStartPosition.Manual;
        BackColor = OverlayAppearance.CardSurface;
        ForeColor = OverlayAppearance.Ink;
        Font = new Font("Microsoft YaHei UI", 9);
    }

    protected override bool ShowWithoutActivation { get { return passive; } }

    internal void Reveal()
    {
        if (!Visible)
        {
            Opacity = MotionEnabled() ? .22 : 1;
            Show();
        }
        AnimateTo(1);
    }

    internal void Dismiss() { AnimateTo(0); }

    private static bool MotionEnabled()
    {
        bool enabled;
        return !SystemInformation.HighContrast && SystemInformation.IsMenuAnimationEnabled &&
            (!Native.SystemParametersInfo(0x1042, 0, out enabled, 0) || enabled);
    }

    private void AnimateTo(double opacity)
    {
        if (!MotionEnabled() || !Visible)
        {
            if (transition != null) transition.Stop();
            if (opacity == 0) Close();
            else Opacity = 1;
            return;
        }
        if (transition == null)
        {
            transition = new Timer { Interval = 15 };
            transition.Tick += AnimateFrame;
        }
        startOpacity = Opacity;
        endOpacity = opacity;
        motionClock.Restart();
        transition.Start();
    }

    private void AnimateFrame(object sender, EventArgs args)
    {
        double duration = endOpacity == 0 ? 90 : 150;
        double elapsed = Math.Min(1, motionClock.Elapsed.TotalMilliseconds / duration);
        double fraction = 1 - Math.Pow(1 - elapsed, 3);
        Opacity = startOpacity + (endOpacity - startOpacity) * fraction;
        if (elapsed < 1) return;
        transition.Stop();
        if (endOpacity == 0) Close();
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing && transition != null) transition.Dispose();
        base.Dispose(disposing);
    }
    protected override CreateParams CreateParams
    {
        get
        {
            CreateParams parameters = base.CreateParams;
            parameters.ExStyle |= 0x80;
            if (passive) parameters.ExStyle |= 0x08000000;
            return parameters;
        }
    }

    internal void Place(Dock dock, int width, int height, float scale, int radius = 10)
    {
        Rectangle screen = Screen.FromRectangle(dock.Bounds).WorkingArea;
        int w = (int)Math.Round(width * scale);
        int h = (int)Math.Round(height * scale);
        int centeredX = dock.Bounds.Left + (dock.Bounds.Width - w) / 2;
        int x = Math.Max(screen.Left, Math.Min(centeredX, screen.Right - w));
        int gap = (int)Math.Round(8 * scale);
        int y = dock.Bounds.Top - h - gap;
        if (y < screen.Top && dock.Bounds.Bottom + h + gap <= screen.Bottom) y = dock.Bounds.Bottom + gap;
        y = Math.Max(screen.Top, y);
        Rectangle bounds = new Rectangle(x, y, w, h);
        if (Bounds == bounds && Region != null) return;
        Bounds = bounds;
        OverlayAppearance.Shape(this, 2 * radius * scale);
    }
}

internal sealed class DelegationSwitch : CheckBox
{
    private readonly float scale;
    internal DelegationSwitch(float scale)
    {
        this.scale = scale;
        SetStyle(ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer, true);
        Cursor = Cursors.Hand;
        AccessibleName = "由 Sol 执行";
    }
    protected override void OnPaint(PaintEventArgs e)
    {
        e.Graphics.Clear(OverlayAppearance.CardSurface);
        e.Graphics.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        e.Graphics.ScaleTransform(scale, scale);
        e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
        float width = Width / scale;
        OverlayAppearance.CardLabel(e.Graphics, Text, new RectangleF(0, 0, width - 80, 24), HandoffCard.BodyText,
            Enabled ? OverlayAppearance.Ink : OverlayAppearance.CardMuted, FontStyle.Regular);
        OverlayAppearance.CardLabel(e.Graphics, Checked ? "开" : "关", new RectangleF(width - 76, 0, 28, 24), HandoffCard.SecondaryText, OverlayAppearance.CardMuted);
        OverlayAppearance.CardBox(e.Graphics, new RectangleF(width - 42, 3, 40, 18), 9,
            Checked && Enabled ? OverlayAppearance.CardBlue : OverlayAppearance.CardOutline, Color.Empty);
        using (Brush dot = new SolidBrush(Enabled ? OverlayAppearance.Ink : OverlayAppearance.CardMuted))
            e.Graphics.FillEllipse(dot, width - (Checked ? 18 : 39), 5, 14, 14);
        if (Focused && ShowFocusCues)
            using (Pen pen = new Pen(OverlayAppearance.FocusInk)) e.Graphics.DrawRectangle(pen, 0, 0, width - 1, Height / scale - 1);
    }
    protected override void OnCheckedChanged(EventArgs e) { base.OnCheckedChanged(e); Invalidate(); }
    protected override void OnEnabledChanged(EventArgs e) { base.OnEnabledChanged(e); Invalidate(); }
    protected override void OnGotFocus(EventArgs e) { base.OnGotFocus(e); Invalidate(); }
    protected override void OnLostFocus(EventArgs e) { base.OnLostFocus(e); Invalidate(); }
}

internal sealed class CardButton : Button
{
    private readonly float scale;
    private readonly bool primary, segment;
    private bool keyboardPressed;
    internal bool Selected { get; set; }
    internal bool Joined { get; set; }
    internal float TextDip = HandoffCard.BodyText;

    internal CardButton(string text, float scale, bool primary = false, bool segment = false)
    {
        this.scale = scale;
        this.primary = primary;
        this.segment = segment;
        Text = AccessibleName = text;
        FlatStyle = FlatStyle.Flat;
        FlatAppearance.BorderSize = 0;
        Cursor = Cursors.Hand;
        UseVisualStyleBackColor = false;
    }

    protected override void OnKeyDown(KeyEventArgs args)
    {
        if (args.KeyCode == Keys.Space) { keyboardPressed = true; Invalidate(); }
        base.OnKeyDown(args);
    }

    protected override void OnKeyUp(KeyEventArgs args)
    {
        keyboardPressed = false;
        Invalidate();
        base.OnKeyUp(args);
    }

    protected override void OnLostFocus(EventArgs args)
    {
        keyboardPressed = false;
        Invalidate();
        base.OnLostFocus(args);
    }

    protected override void OnPaint(PaintEventArgs args)
    {
        Graphics g = args.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        g.Clear(OverlayAppearance.CardSurface);
        bool hovered = Enabled && ClientRectangle.Contains(PointToClient(Cursor.Position));
        bool pressed = Enabled && (keyboardPressed || hovered && Capture && (MouseButtons & MouseButtons.Left) != 0);
        Color fill = Joined ? OverlayAppearance.CardSurface : OverlayAppearance.CardTile;
        if (Selected) fill = Color.FromArgb(40, 54, 76);
        if (hovered && !primary) fill = SystemInformation.HighContrast ? SystemColors.Highlight : pressed ? Color.FromArgb(50, 59, 74) : OverlayAppearance.CardOutline;
        if (primary && Enabled) fill = SystemInformation.HighContrast ? SystemColors.Highlight : pressed ? Color.FromArgb(27, 68, 139) :
            hovered ? Color.FromArgb(38, 98, 197) : OverlayAppearance.CardBlue;
        if (primary && !Enabled) fill = OverlayAppearance.CardTile;
        Color edge = Focused && ShowFocusCues || Selected ? OverlayAppearance.FocusInk :
            primary && Enabled ? Color.Empty : OverlayAppearance.CardOutline;
        Color ink = primary && Enabled ? OverlayAppearance.PrimaryInk
            : !Enabled || segment && !Selected ? OverlayAppearance.CardMuted : OverlayAppearance.Ink;
        if (Joined && !(Focused && ShowFocusCues)) edge = Color.Empty;
        g.ScaleTransform(scale, scale);
        RectangleF box = new RectangleF(.5f, .5f, Width / scale - 1, Height / scale - 1);
        OverlayAppearance.CardBox(g, box, Joined ? 4 : 7, fill, edge);
        OverlayAppearance.CardLabel(g, Text, box, TextDip, ink, primary || Selected ? FontStyle.Bold : FontStyle.Regular, StringAlignment.Center);
    }
}

internal class HandoffCard : FloatingCard
{
    internal const int UnifiedWidth = 360, UnifiedContentWidth = 328, UnifiedLineHeight = 21;
    internal const float HeadingText = 15, BodyText = 12, SecondaryText = 11.5f;
    protected readonly Dock AnchorDock;
    protected readonly float CardScale;

    protected HandoffCard(Dock dock, bool passive, int maxHeight = 322, int maxWidth = 0) : base(passive)
    {
        AnchorDock = dock;
        Rectangle screen = Screen.FromRectangle(dock.Bounds).WorkingArea;
        CardScale = Math.Min(dock.Scale, Math.Min(screen.Width / (maxWidth > 0 ? maxWidth : passive ? 360f : 380f), screen.Height / (float)maxHeight));
        DoubleBuffered = true;
        BackColor = OverlayAppearance.CardSurface;
    }

    // Coordinates and type match the home card; callers already use DIP graphics.
    protected static void PaintHeading(Graphics graphics, string heading, Color lamp)
    {
        OverlayAppearance.CardLamp(graphics, 21, 23, lamp);
        OverlayAppearance.CardLabel(graphics, heading, new RectangleF(34, 12, 160, 22),
            HeadingText, OverlayAppearance.Ink, FontStyle.Bold);
    }

    protected int Dip(int value) { return (int)Math.Round(value * CardScale); }

    protected void Arrange(Control control, int x, int y, int width, int height)
    {
        control.Bounds = Rectangle.FromLTRB(Dip(x), Dip(y), Dip(x + width), Dip(y + height));
    }

    protected override void OnPaint(PaintEventArgs args)
    {
        args.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
        args.Graphics.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        OverlayAppearance.CardBox(args.Graphics, new RectangleF(.5f, .5f, Width - 1, Height - 1),
                                  14 * CardScale, BackColor, OverlayAppearance.CardOutline);
    }

}

internal sealed class HoverCard : HandoffCard
{
    private const int HoverWidth = UnifiedWidth;
    private const int MaxHoverHeight = 471; // Eight breakdown items, the session switch, and footer.
    private static int displayMode = 2; // 0 = %, 1 = Tok, 2 = 两者
    private readonly CardButton go;
    private readonly DelegationSwitch daily;
    private readonly bool showDaily;
    private readonly ToolTip dailyTip = new ToolTip();
    private bool updatingDaily, dailyKnown, dailySaving;
    private string dailyHint = "正在读取当前会话设置";
    private int dailyY;
    private Dictionary<string, object> snapshot;
    private int cardHeight;
    private RectangleF[] modeRects = new RectangleF[3];

    internal HoverCard(Dock dock, Dictionary<string, object> snapshot, EventHandler handoff, Action<bool> dailyChanged = null) : base(dock, true, MaxHoverHeight)
    {
        go = new CardButton("交接", CardScale, primary: true) { TabStop = false };
        go.Click += handoff;
        Controls.Add(go);
        showDaily = dock.Host.Kind == "codex";
        daily = new DelegationSwitch(CardScale) { Text = "", Visible = showDaily, TabStop = true,
            AccessibleName = "子代理，当前会话", AccessibleDescription = "仅对当前会话生效，交接时可单独改。", Enabled = false };
        daily.CheckedChanged += delegate { if (!updatingDaily && dailyChanged != null) dailyChanged(daily.Checked); };
        Controls.Add(daily);
        UpdateSnapshot(snapshot);
    }

    internal void UpdateSnapshot(Dictionary<string, object> data)
    {
        snapshot = data;
        bool choose = OverlayAppearance.Text(snapshot, "resolution") == "choose";
        go.Visible = choose ? HasSourceChoices() : OverlayAppearance.Text(snapshot, "can_execute") == "True";
        go.Text = go.AccessibleName = choose ? "选择会话" : OverlayAppearance.Map(snapshot, "delivery") == null ? "交接" : "查看";
        if (choose)
        {
            Array.Clear(modeRects, 0, modeRects.Length);
            Arrange(go, 266, 12, 78, 30);
            dailyY = 72;
            Arrange(daily, 266, dailyY, 78, 24);
            cardHeight = showDaily ? 121 : 68;
            Place(AnchorDock, HoverWidth, cardHeight, CardScale, 14);
            Invalidate();
            return;
        }
        int rows = BreakdownRowCount();
        int breakdownBottom = 159 + 49 + rows * 21;
        int trendBottom = breakdownBottom + 8 + 68;
        dailyY = OverlayAppearance.Map(snapshot, "health") == null ? 72 : trendBottom + 14;
        Arrange(daily, 266, dailyY, 78, 24);
        int footerY = trendBottom + 17 + (showDaily ? 49 : 0);
        Arrange(go, 282, footerY, 62, 30);
        int nextHeight = OverlayAppearance.Map(snapshot, "health") == null ? (showDaily ? 121 : 70) : footerY + 37;
        if (nextHeight != cardHeight)
        {
            cardHeight = nextHeight;
            Place(AnchorDock, HoverWidth, cardHeight, CardScale, 14);
        }
        Invalidate();
    }

    internal void UpdateDailyDefault(bool value, bool known, bool saving, string hint, bool eligible = false)
    {
        updatingDaily = true;
        daily.Checked = value;
        updatingDaily = false;
        dailyKnown = known;
        daily.Enabled = eligible;
        dailySaving = saving;
        dailyHint = hint ?? "";
        daily.AccessibleName = "子代理，当前会话，" + (known ? value ? "开" : "关" : "未确认") + (saving ? "，正在保存" : "");
        const string scope = "仅对当前会话生效，交接时可单独改";
        dailyTip.SetToolTip(daily, scope + (dailyHint.Length > 0 && dailyHint != scope ? "\n" + dailyHint : ""));
        Invalidate();
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) dailyTip.Dispose();
        base.Dispose(disposing);
    }

    private void PaintDailyDefault(Graphics g)
    {
        if (!showDaily) return;
        DrawDivider(g, dailyY - 5);
        OverlayAppearance.CardLabel(g, "子代理", new RectangleF(16, dailyY, 55, 24), BodyText, OverlayAppearance.Ink);
        string label = !dailyKnown && !dailySaving ? "当前会话 · 未确认" : "当前会话 · " +
            (daily.Checked ? "Sol 6.1 中档" : "当前模型独立处理");
        OverlayAppearance.CardLabel(g, label, new RectangleF(75, dailyY, 190, 24), 11, OverlayAppearance.CardMuted);
        OverlayAppearance.CardLabel(g, dailyHint, new RectangleF(16, dailyY + 25, 328, 17), 10, OverlayAppearance.CardMuted);
    }

    private bool HasSourceChoices()
    {
        var candidates = OverlayAppearance.List(snapshot, "candidates");
        return candidates != null && candidates.Count > 0;
    }

    private int BreakdownRowCount()
    {
        Dictionary<string, object> health = OverlayAppearance.Map(snapshot, "health");
        System.Collections.IList items = OverlayAppearance.List(health, "context_breakdown");
        int count = items == null ? 0 : Math.Min(items.Count, 8);
        return count == 0 ? 1 : (count + 1) / 2;
    }

    protected override void OnMouseDown(MouseEventArgs args)
    {
        base.OnMouseDown(args);
        if (args.Button != MouseButtons.Left) return;
        PointF dip = new PointF(args.X / CardScale, args.Y / CardScale);
        for (int i = 0; i < modeRects.Length; i++)
        {
            if (modeRects[i].Contains(dip))
            {
                if (displayMode != i)
                {
                    displayMode = i;
                    Invalidate();
                }
                return;
            }
        }
    }

    protected override void OnMouseMove(MouseEventArgs args)
    {
        base.OnMouseMove(args);
        PointF dip = new PointF(args.X / CardScale, args.Y / CardScale);
        bool overToggle = false;
        for (int i = 0; i < modeRects.Length; i++)
        {
            if (modeRects[i].Contains(dip)) { overToggle = true; break; }
        }
        Cursor = overToggle ? Cursors.Hand : Cursors.Default;
    }

    protected override void OnPaint(PaintEventArgs args)
    {
        base.OnPaint(args);
        Graphics g = args.Graphics;
        g.ScaleTransform(CardScale, CardScale);
        Dictionary<string, object> health = OverlayAppearance.Map(snapshot, "health");
        Dictionary<string, object> cache = OverlayAppearance.Map(health, "cache_averages");
        string state = OverlayAppearance.CompressionState(health);

        if (OverlayAppearance.Text(snapshot, "resolution") == "choose")
        {
            bool hasChoices = HasSourceChoices();
            string chooserTitle = "暂无可选会话";
            string detail = "";
            if (hasChoices)
            {
                switch (OverlayAppearance.Text(snapshot, "choice_reason"))
                {
                    case "duplicate":
                        chooserTitle = "有多个同名会话";
                        detail = "按目录和会话编号选择原会话。";
                        break;
                    case "unknown":
                        chooserTitle = "没找到匹配的会话";
                        detail = "请从列表中核对并选择原会话。";
                        break;
                    case "shell":
                        chooserTitle = "未读到会话标题";
                        detail = "请从列表中选择原会话。";
                        break;
                    default:
                        chooserTitle = "选择要交接的原会话";
                        detail = "请核对目录和会话编号。";
                        break;
                }
            }
            OverlayAppearance.CardLabel(g, chooserTitle, new RectangleF(16, 12, 242, 24),
                                       14, OverlayAppearance.Ink, FontStyle.Bold);
            if (hasChoices)
            {
                OverlayAppearance.CardLabel(g, detail, new RectangleF(16, 43, 328, 18),
                                           11, OverlayAppearance.CardMuted);
            }
            PaintDailyDefault(g);
            return;
        }
        string heading = OverlayAppearance.Text(health, "handoff_pending") == "True" ? "已标记待交接" : OverlayAppearance.StateTitle(state);
        PaintHeading(g, heading, OverlayAppearance.CompressionLamp(health));
        OverlayAppearance.CardLabel(g, OverlayAppearance.CompressionTitle(health), new RectangleF(204, 13, 140, 21),
                                   SecondaryText, OverlayAppearance.CardMuted, FontStyle.Regular, StringAlignment.Far);

        string message = OverlayAppearance.Text(snapshot, "message");
        string subtitle = message.Length == 0 ? BuildSubtitle(health) : message;
        OverlayAppearance.CardLabel(g, subtitle, new RectangleF(34, 35, 310, 17), 11, OverlayAppearance.CardMuted);
        if (health == null) { PaintDailyDefault(g); return; }

        double? used = OverlayAppearance.Number(health, "current_input_tokens");
        double? window = OverlayAppearance.Number(health, "model_context_window");
        double? ratio = OverlayAppearance.Number(health, "context_ratio");
        string usageText = used.HasValue ? "已用 " + OverlayAppearance.Tokens(used) + " / " + OverlayAppearance.Tokens(window)
                                         : "等待读取上下文用量";
        string remaining = used.HasValue && window.HasValue && window.Value > 0
            ? "剩余 " + OverlayAppearance.Tokens(Math.Max(0, window.Value - used.Value)) : "";
        OverlayAppearance.CardLabel(g, usageText, new RectangleF(16, 59, 237, 22), 14, OverlayAppearance.Ink, FontStyle.Bold);
        OverlayAppearance.CardLabel(g, OverlayAppearance.ContextPercent(health), new RectangleF(252, 59, 92, 22),
                                   14, OverlayAppearance.Ink, FontStyle.Bold, StringAlignment.Far);
        DrawMeter(g, new RectangleF(16, 85, 328, 5), ratio, OverlayAppearance.WaterBarColor(health));
        OverlayAppearance.CardLabel(g, remaining, new RectangleF(16, 93, 328, 19), BodyText, OverlayAppearance.CardMuted);

        double? hit = OverlayAppearance.Number(cache, "cache_hit_pct");
        double? uncached = OverlayAppearance.Number(cache, "uncached_input");
        string baseline = OverlayAppearance.Tokens(OverlayAppearance.Number(health, "post_compaction_input_tokens"));
        if (OverlayAppearance.Text(health, "awaiting_post_compaction") == "True") baseline = "等待读数";
        else if (baseline == "—" && OverlayAppearance.Text(health, "compaction_count") == "0") baseline = "未压缩";
        DrawMetric(g, 16, 116, 108, "压缩后首次读数", baseline);
        DrawMetric(g, 132, 116, 98, "近期缓存命中", hit.HasValue ? hit.Value.ToString("0.#", CultureInfo.InvariantCulture) + "%" : "—");
        DrawMetric(g, 238, 116, 106, "近期未缓存均值", OverlayAppearance.Tokens(uncached));

        int rows = BreakdownRowCount();
        float breakdownBottom = 159 + 49 + rows * 21;
        DrawDivider(g, 159);
        OverlayAppearance.CardLabel(g, "上下文构成（估算）", new RectangleF(16, 165, 190, 22), BodyText, OverlayAppearance.Ink, FontStyle.Bold);
        DrawModeToggle(g, 221, 164, 123, 24);

        System.Collections.IList breakdown = OverlayAppearance.List(health, "context_breakdown");
        DrawSegmentedBar(g, new RectangleF(16, 194, 328, 5), breakdown, window, used);

        int rowStart = 204;
        if (breakdown == null || breakdown.Count == 0)
        {
            OverlayAppearance.CardLabel(g, "暂无构成数据", new RectangleF(16, rowStart, 328, 19), SecondaryText, OverlayAppearance.CardMuted);
        }
        else
        {
            int count = Math.Min(breakdown.Count, 8);
            for (int i = 0; i < count; i++)
            {
                Dictionary<string, object> item = breakdown[i] as Dictionary<string, object>;
                if (item == null) continue;
                int col = i % 2;
                int r = i / 2;
                float cx = col == 0 ? 16 : 186;
                float cy = rowStart + r * 21;
                Color dotColor = OverlayAppearance.CategoryColor(OverlayAppearance.Text(item, "key"));
                using (Brush dot = new SolidBrush(dotColor)) g.FillEllipse(dot, cx, cy + 5.5f, 6, 6);
                OverlayAppearance.CardLabel(g, OverlayAppearance.Text(item, "label"),
                                           new RectangleF(cx + 10, cy, 74, 19), SecondaryText, OverlayAppearance.CardMuted);
                OverlayAppearance.CardLabel(g, FormatCategoryValue(item),
                                           new RectangleF(cx + 84, cy, 74, 19), SecondaryText, OverlayAppearance.Ink, FontStyle.Regular, StringAlignment.Far);
            }
        }

        float trendY = breakdownBottom + 8;
        DrawDivider(g, trendY);
        string reqs = OverlayAppearance.Text(health, "request_count");
        OverlayAppearance.CardLabel(g, "上下文趋势", new RectangleF(16, trendY + 6, 110, 20), BodyText, OverlayAppearance.Ink, FontStyle.Bold);
        OverlayAppearance.CardLabel(g, reqs.Length > 0 ? reqs + " 次请求" : "",
                                   new RectangleF(234, trendY + 6, 110, 20), SecondaryText, OverlayAppearance.CardMuted, FontStyle.Regular, StringAlignment.Far);
        DrawTrendChart(g, new RectangleF(16, trendY + 27, 328, 38),
                       OverlayAppearance.List(health, "context_trend"),
                       OverlayAppearance.List(health, "compaction_markers"),
                       window);

        PaintDailyDefault(g);
        float dividerY = trendY + 68 + 9 + (showDaily ? 49 : 0);
        DrawDivider(g, dividerY);
        float footerY = dividerY + 8;
        OverlayAppearance.CardLabel(g, "新会话", new RectangleF(16, footerY, 52, 30), SecondaryText, OverlayAppearance.CardMuted);
        string nextTitle = OverlayAppearance.Text(snapshot, "next_title");
        OverlayAppearance.CardLabel(g, nextTitle.Length == 0 ? "标题待确认" : nextTitle,
                                   new RectangleF(71, footerY, 201, 30), BodyText, OverlayAppearance.Ink);
    }

    private static void DrawDivider(Graphics g, float y)
    {
        using (Pen line = new Pen(OverlayAppearance.CardOutline)) g.DrawLine(line, 16, y, 344, y);
    }

    private string BuildSubtitle(Dictionary<string, object> health)
    {
        List<string> parts = new List<string>();
        string model = OverlayAppearance.FormatModelLabel(health);
        if (model.Length > 0) parts.Add(model);
        string turns = OverlayAppearance.Text(health, "turn_count");
        string steps = OverlayAppearance.Text(health, "step_count");
        if (turns.Length > 0 || steps.Length > 0)
        {
            parts.Add((turns.Length > 0 ? turns : "0") + " 轮 · " + (steps.Length > 0 ? steps : "0") + " 步");
        }
        if (OverlayAppearance.Text(health, "handoff_pending") == "True") parts.Add("本轮结束后可手动交接");
        if (parts.Count == 0) return "等待读取当前会话";
        return string.Join("  ·  ", parts.ToArray());
    }

    private static void DrawMetric(Graphics g, float x, float y, float width, string name, string value)
    {
        OverlayAppearance.CardLabel(g, name, new RectangleF(x, y, width, 17), SecondaryText, OverlayAppearance.CardMuted);
        OverlayAppearance.CardLabel(g, value, new RectangleF(x, y + 18, width, 22), 14, OverlayAppearance.Ink, FontStyle.Bold);
    }

    private static void DrawMeter(Graphics g, RectangleF track, double? ratio, Color fill)
    {
        OverlayAppearance.CardBox(g, track, track.Height / 2, Color.FromArgb(40, 40, 44), Color.Empty);
        if (!ratio.HasValue) return;
        float width = (float)Math.Min(1, Math.Max(0, ratio.Value)) * track.Width;
        if (width > 1f)
        {
            OverlayAppearance.CardBox(g, new RectangleF(track.Left, track.Top, width, track.Height), track.Height / 2, fill, Color.Empty);
        }
    }

    private void DrawModeToggle(Graphics g, float x, float y, float w, float h)
    {
        OverlayAppearance.CardBox(g, new RectangleF(x, y, w, h), 5, OverlayAppearance.CardSurface, OverlayAppearance.CardOutline);
        string[] labels = new string[] { "%", "Tok", "两者" };
        float segW = (w - 3) / 3f;
        for (int i = 0; i < 3; i++)
        {
            RectangleF r = new RectangleF(x + 1.5f + i * segW, y + 1.5f, segW, h - 3);
            modeRects[i] = r;
            if (displayMode == i)
            {
                OverlayAppearance.CardBox(g, r, 4, Color.FromArgb(40, 54, 76), Color.Empty);
                OverlayAppearance.CardLabel(g, labels[i], r, SecondaryText, OverlayAppearance.Ink, FontStyle.Bold, StringAlignment.Center);
            }
            else
            {
                OverlayAppearance.CardLabel(g, labels[i], r, SecondaryText, OverlayAppearance.CardMuted, FontStyle.Regular, StringAlignment.Center);
            }
        }
    }

    private static string FormatCategoryValue(Dictionary<string, object> item)
    {
        double? tokens = OverlayAppearance.Number(item, "tokens");
        double? pct = OverlayAppearance.Number(item, "pct");
        string tokStr = OverlayAppearance.Tokens(tokens);
        string pctStr = !pct.HasValue ? "—"
            : (pct.Value > 0 && pct.Value < 1 ? "<1%" : Math.Round(pct.Value).ToString("0", CultureInfo.InvariantCulture) + "%");
        if (displayMode == 0) return pctStr;
        if (displayMode == 1) return tokStr;
        return tokStr + " · " + pctStr;
    }

    private static void DrawSegmentedBar(Graphics g, RectangleF track, System.Collections.IList items, double? window, double? used)
    {
        using (GraphicsPath trackPath = OverlayAppearance.Rounded(track, track.Height))
        using (Brush trackBrush = new SolidBrush(Color.FromArgb(42, 42, 46)))
        {
            g.FillPath(trackBrush, trackPath);
            if (items == null || items.Count == 0) return;
            double denom = window.HasValue && window.Value > 0 ? window.Value : (used.HasValue && used.Value > 0 ? used.Value : 0);
            if (denom <= 0) return;
            GraphicsState saved = g.Save();
            g.SetClip(trackPath);
            float cursor = track.Left;
            float maxRight = track.Right;
            for (int i = 0; i < items.Count && cursor < maxRight; i++)
            {
                Dictionary<string, object> item = items[i] as Dictionary<string, object>;
                if (item == null) continue;
                double? tokens = OverlayAppearance.Number(item, "tokens");
                if (!tokens.HasValue || tokens.Value <= 0) continue;
                float segW = (float)(tokens.Value / denom * track.Width);
                if (segW < 2.5f) segW = 2.5f;
                if (cursor + segW > maxRight) segW = maxRight - cursor;
                Color color = OverlayAppearance.CategoryColor(OverlayAppearance.Text(item, "key"));
                using (Brush segBrush = new SolidBrush(color))
                {
                    g.FillRectangle(segBrush, cursor, track.Top, segW, track.Height);
                }
                cursor += segW + 1f;
            }
            g.Restore(saved);
        }
    }

    private static void DrawTrendChart(Graphics g, RectangleF area, System.Collections.IList rawPoints,
                                       System.Collections.IList rawMarkers, double? window)
    {
        using (Pen baseline = new Pen(Color.FromArgb(42, 42, 46), 1f))
        {
            g.DrawLine(baseline, area.Left, area.Bottom - 1, area.Right, area.Bottom - 1);
        }
        if (rawPoints == null || rawPoints.Count < 2)
        {
            OverlayAppearance.CardLabel(g, "等待更多请求形成趋势…", area, 10,
                                       Color.FromArgb(118, 122, 132), FontStyle.Regular, StringAlignment.Center);
            return;
        }
        List<double> values = new List<double>(rawPoints.Count);
        double maxVal = window.HasValue && window.Value > 0 ? window.Value : 0;
        for (int i = 0; i < rawPoints.Count; i++)
        {
            double v;
            if (double.TryParse(Convert.ToString(rawPoints[i], CultureInfo.InvariantCulture),
                                NumberStyles.Float, CultureInfo.InvariantCulture, out v) && v >= 0)
            {
                values.Add(v);
                if (v > maxVal) maxVal = v;
            }
        }
        if (values.Count < 2 || maxVal <= 0) return;

        float padX = 2f, padTop = 3f, padBottom = 3f;
        float plotW = area.Width - 2 * padX;
        float plotH = area.Height - padTop - padBottom;
        PointF[] pts = new PointF[values.Count];
        for (int i = 0; i < values.Count; i++)
        {
            float px = area.Left + padX + (float)i / (values.Count - 1) * plotW;
            float ratio = (float)Math.Min(1.0, Math.Max(0.0, values[i] / maxVal));
            float py = area.Bottom - padBottom - ratio * plotH;
            pts[i] = new PointF(px, py);
        }

        PointF[] poly = new PointF[pts.Length + 2];
        Array.Copy(pts, poly, pts.Length);
        poly[pts.Length] = new PointF(pts[pts.Length - 1].X, area.Bottom - 1);
        poly[pts.Length + 1] = new PointF(pts[0].X, area.Bottom - 1);
        using (LinearGradientBrush fill = new LinearGradientBrush(
            new RectangleF(area.Left, area.Top, area.Width, area.Height),
            Color.FromArgb(28, 59, 130, 246), Color.FromArgb(0, 59, 130, 246), LinearGradientMode.Vertical))
        {
            g.FillPolygon(fill, poly);
        }

        if (rawMarkers != null && rawMarkers.Count > 0)
        {
            using (Pen markerPen = new Pen(Color.FromArgb(145, 228, 152, 32), 1f) { DashStyle = DashStyle.Dash })
            {
                for (int i = 0; i < rawMarkers.Count; i++)
                {
                    int idx;
                    if (int.TryParse(Convert.ToString(rawMarkers[i], CultureInfo.InvariantCulture),
                                     NumberStyles.Integer, CultureInfo.InvariantCulture, out idx)
                        && idx >= 0 && idx < pts.Length)
                    {
                        g.DrawLine(markerPen, pts[idx].X, area.Top + 1, pts[idx].X, area.Bottom - 2);
                    }
                }
            }
        }

        using (Pen line = new Pen(OverlayAppearance.CardBlue, 1.55f) { LineJoin = LineJoin.Round, StartCap = LineCap.Round, EndCap = LineCap.Round })
        {
            g.DrawLines(line, pts);
        }
        PointF last = pts[pts.Length - 1];
        using (Brush dot = new SolidBrush(OverlayAppearance.CardBlue))
        {
            g.FillEllipse(dot, last.X - 2f, last.Y - 2f, 4f, 4f);
        }
    }
}
