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
    internal static readonly Color CardOutline = Palette(211, 44, SystemColors.WindowText);
    internal static readonly Color CardTile = Palette(242, 28, SystemColors.Window);
    internal static readonly Color CardMuted = Palette(83, 161, SystemColors.WindowText);
    internal static readonly Color CardBlue = SystemInformation.HighContrast ? SystemColors.Highlight : Color.FromArgb(28, 99, 207);
    internal static readonly Color PrimaryInk = SystemInformation.HighContrast ? SystemColors.HighlightText : Color.White;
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
        if (count.Length == 0) return "正在读取压缩次数";
        return "累计压缩 " + count + " 次" + (Text(health, "count_incomplete") == "True" ? "以上" : "");
    }

    internal static string StateTitle(string state)
    {
        switch (state)
        {
            case "green": return "继续工作";
            case "yellow": return "上下文偏高";
            case "orange": return "建议压缩";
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

    internal static Rectangle ActionBounds(Size size, float scale)
    {
        int inset = (int)Math.Round(4 * scale);
        int width = (size.Width - (int)Math.Round(20 * scale)) / 2 - 2 * inset;
        return new Rectangle(size.Width - width - inset, inset, width, size.Height - 2 * inset);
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

    internal static void PaintCapsule(Graphics g, Size size, Dock dock, Dictionary<string, object> health, bool hover)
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
        g.ScaleTransform(scale, scale);
        float height = size.Height / scale;
        float middle = height / 2;
        Rectangle action = ActionBounds(size, scale);
        float statusX = (size.Width - action.Right) / scale;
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
        float badgeX = (size.Width / scale - 20) / 2;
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
        return value.HasValue ? (value.Value / 1000).ToString("0.#", CultureInfo.InvariantCulture) + "K" : "—";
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

internal sealed class CardButton : Button
{
    private readonly float scale;
    private readonly bool primary, segment;
    internal bool Selected { get; set; }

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

    protected override void OnPaint(PaintEventArgs args)
    {
        Graphics g = args.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        g.Clear(segment ? OverlayAppearance.CardTile : OverlayAppearance.CardSurface);
        bool hovered = Enabled && ClientRectangle.Contains(PointToClient(Cursor.Position));
        Color fill = segment ? OverlayAppearance.CardTile : OverlayAppearance.CardSurface;
        if (Selected || (hovered && !primary)) fill = OverlayAppearance.CardOutline;
        if (primary && Enabled) fill = hovered ? Color.FromArgb(37, 107, 222) : OverlayAppearance.CardBlue;
        if (primary && !Enabled) fill = OverlayAppearance.CardTile;
        Color edge = segment || primary && Enabled ? Color.Empty : OverlayAppearance.CardOutline;
        Color ink = primary && Enabled ? OverlayAppearance.PrimaryInk
            : !Enabled || segment && !Selected ? OverlayAppearance.CardMuted : OverlayAppearance.Ink;
        g.ScaleTransform(scale, scale);
        RectangleF box = new RectangleF(.5f, .5f, Width / scale - 1, Height / scale - 1);
        OverlayAppearance.CardBox(g, box, 7, fill, edge);
        OverlayAppearance.CardLabel(g, Text, box, 12, ink, primary || Selected ? FontStyle.Bold : FontStyle.Regular, StringAlignment.Center);
        if (Focused && ShowFocusCues)
        {
            using (Pen focus = new Pen(OverlayAppearance.CardMuted) { DashStyle = DashStyle.Dot })
            using (GraphicsPath shape = OverlayAppearance.Rounded(RectangleF.Inflate(box, -2, -2), 10)) g.DrawPath(focus, shape);
        }
    }
}

internal class HandoffCard : FloatingCard
{
    internal const int CardWidth = 344;
    protected readonly Dock AnchorDock;
    protected readonly float CardScale;

    protected HandoffCard(Dock dock, bool passive) : base(passive)
    {
        AnchorDock = dock;
        Rectangle screen = Screen.FromRectangle(dock.Bounds).WorkingArea;
        CardScale = Math.Min(dock.Scale, Math.Min(screen.Width / 360f, screen.Height / 322f));
        DoubleBuffered = true;
        BackColor = OverlayAppearance.CardSurface;
    }

    protected int Dip(int value) { return (int)Math.Round(value * CardScale); }

    protected void Arrange(Control control, int x, int y, int width, int height)
    {
        control.Bounds = Rectangle.FromLTRB(Dip(x), Dip(y), Dip(x + width), Dip(y + height));
    }

    protected void PlaceCard(int height) { Place(AnchorDock, CardWidth, height, CardScale, 14); }

    protected override void OnPaint(PaintEventArgs args)
    {
        args.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
        args.Graphics.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        OverlayAppearance.CardBox(args.Graphics, new RectangleF(.5f, .5f, Width - 1, Height - 1),
                                  14 * CardScale, BackColor, OverlayAppearance.CardOutline);
    }

    protected void PaintHeader(Graphics g, Dictionary<string, object> health, string heading, string tag)
    {
        OverlayAppearance.CardLamp(g, 21, 24, OverlayAppearance.CompressionLamp(health));
        OverlayAppearance.CardLabel(g, heading, new RectangleF(34, 13, 176, 23), 14, OverlayAppearance.Ink, FontStyle.Bold);
        RectangleF badge = new RectangleF(221, 13, 107, 21);
        OverlayAppearance.CardBox(g, badge, 10, OverlayAppearance.CardTile, OverlayAppearance.CardOutline);
        OverlayAppearance.CardLabel(g, tag, badge, 10.5f, OverlayAppearance.CardMuted, FontStyle.Regular, StringAlignment.Center);
    }
}

internal sealed class HoverCard : HandoffCard
{
    private readonly CardButton go;
    private Dictionary<string, object> snapshot;
    private int footer;

    internal HoverCard(Dock dock, Dictionary<string, object> snapshot, EventHandler handoff) : base(dock, true)
    {
        go = new CardButton("交接", CardScale, primary: true) { TabStop = false };
        go.Click += handoff;
        Controls.Add(go);
        UpdateSnapshot(snapshot);
    }

    internal void UpdateSnapshot(Dictionary<string, object> data)
    {
        snapshot = data;
        bool actionable = OverlayAppearance.Text(snapshot, "can_execute") == "True";
        Dictionary<string, object> health = OverlayAppearance.Map(snapshot, "health");
        bool hasCache = OverlayAppearance.Number(OverlayAppearance.Map(health, "cache_averages"), "cache_hit_pct").HasValue;
        footer = hasCache ? 197 : 166;
        Arrange(go, 277, footer + 12, 51, 27);
        go.Visible = actionable;
        go.Text = go.AccessibleName = OverlayAppearance.Map(snapshot, "delivery") == null ? "交接" : "查看";
        PlaceCard(actionable ? footer + 51 : 70);
        Invalidate();
    }

    protected override void OnPaint(PaintEventArgs args)
    {
        base.OnPaint(args);
        Graphics g = args.Graphics;
        g.ScaleTransform(CardScale, CardScale);
        Dictionary<string, object> health = OverlayAppearance.Map(snapshot, "health");
        Dictionary<string, object> cache = OverlayAppearance.Map(health, "cache_averages");
        string state = OverlayAppearance.CompressionState(health);
        string heading = OverlayAppearance.StateTitle(state);
        PaintHeader(g, health, heading, OverlayAppearance.CompressionTitle(health));

        string reason = OverlayAppearance.Text(snapshot, "message");
        if (reason.Length == 0 && state == "red") reason = "本轮结束后交接";
        if (reason.Length == 0 && state == "orange") reason = "当前步骤收尾后，可考虑压缩";
        object rawReasons;
        if (reason.Length == 0 && health != null && health.TryGetValue("reasons", out rawReasons))
        {
            System.Collections.IEnumerable reasons = rawReasons as System.Collections.IEnumerable;
            if (reasons != null) foreach (object item in reasons) { reason = Convert.ToString(item); break; }
        }
        if (reason.Length == 0) reason = state == "green" ? "当前会话可继续工作" : "等待会话状态更新";
        Label(g, reason, 34, 36, 294, 21);
        if (health == null) return;

        double? ratio = OverlayAppearance.Number(health, "context_ratio");
        string usage = OverlayAppearance.Tokens(OverlayAppearance.Number(health, "current_input_tokens")) + " / "
                     + OverlayAppearance.Tokens(OverlayAppearance.Number(health, "model_context_window"));
        OverlayAppearance.CardLabel(g, "上下文 " + usage, new RectangleF(16, 60, 250, 19), 12, OverlayAppearance.Ink);
        OverlayAppearance.CardLabel(g, OverlayAppearance.ContextPercent(health), new RectangleF(267, 60, 61, 19), 12,
                                   OverlayAppearance.Ink, FontStyle.Bold, StringAlignment.Far);
        Meter(g, new RectangleF(16, 83, 312, 6), ratio, Color.FromArgb(143, 143, 143));

        double? hit = OverlayAppearance.Number(cache, "cache_hit_pct");
        double? cached = OverlayAppearance.Number(cache, "cached_input");
        double? uncached = OverlayAppearance.Number(cache, "uncached_input");
        string baseline = OverlayAppearance.Tokens(OverlayAppearance.Number(health, "post_compaction_input_tokens"));
        if (OverlayAppearance.Text(health, "awaiting_post_compaction") == "True") baseline = "等待压后读数";
        else if (baseline == "—" && OverlayAppearance.Text(health, "compaction_count") == "0") baseline = "未压缩";
        Tile(g, 16, "压后基线", baseline);
        if (hit.HasValue)
        {
            Tile(g, 123, "缓存复用", hit.Value.ToString("0.#", CultureInfo.InvariantCulture) + "%");
            Tile(g, 230, "新增输入", OverlayAppearance.Tokens(uncached));
            Label(g, "缓存 " + OverlayAppearance.Tokens(cached), 16, 162, 84, 18);
            OverlayAppearance.CardLabel(g, "新增 " + OverlayAppearance.Tokens(uncached), new RectangleF(244, 162, 84, 18),
                                       11, OverlayAppearance.CardMuted, FontStyle.Regular, StringAlignment.Far);
            Meter(g, new RectangleF(101, 169, 142, 4), hit.Value / 100,
                Color.FromArgb(108, 108, 108), Color.FromArgb(212, 212, 212));
        }
        using (Pen separator = new Pen(OverlayAppearance.CardOutline)) g.DrawLine(separator, 1, footer, 343, footer);
        Label(g, OverlayAppearance.Map(snapshot, "delivery") == null ? "下一个会话" : "交接目标", 16, footer + 12, 65, 27);
        RectangleF target = new RectangleF(82, footer + 13, 186, 25);
        OverlayAppearance.CardBox(g, target, 8, OverlayAppearance.CardTile, OverlayAppearance.CardOutline);
        target.Inflate(-8, 0);
        string title = OverlayAppearance.Text(snapshot, "next_title");
        OverlayAppearance.CardLabel(g, title.Length == 0 ? "—" : "→ " + title, target, 11.5f, OverlayAppearance.Ink);
    }

    private static void Label(Graphics g, string text, int x, int y, int width, int height)
    {
        OverlayAppearance.CardLabel(g, text, new RectangleF(x, y, width, height), 11, OverlayAppearance.CardMuted);
    }

    private static void Tile(Graphics g, int x, string name, string value)
    {
        OverlayAppearance.CardBox(g, new RectangleF(x, 103, 98, 51), 9, OverlayAppearance.CardTile, OverlayAppearance.CardOutline);
        Label(g, name, x + 10, 109, 78, 15);
        OverlayAppearance.CardLabel(g, value, new RectangleF(x + 10, 126, 78, 22), value.Length > 5 ? 12 : 15,
                                   OverlayAppearance.Ink, FontStyle.Bold);
    }

    private static void Meter(Graphics g, RectangleF track, double? ratio, Color fill, Color remainder = default(Color))
    {
        Color baseColor = ratio.HasValue && !remainder.IsEmpty ? remainder : OverlayAppearance.CardOutline;
        OverlayAppearance.CardBox(g, track, track.Height / 2, baseColor, Color.Empty);
        if (!ratio.HasValue) return;
        float width = (float)Math.Min(1, Math.Max(0, ratio.Value)) * track.Width;
        if (width > 0)
        {
            if (track.Width - width > 0 && track.Width - width < 1 && !remainder.IsEmpty) width = track.Width - 1;
            track.Width = width;
            OverlayAppearance.CardBox(g, track, track.Height / 2, fill, Color.Empty);
        }
    }
}
