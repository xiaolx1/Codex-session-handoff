using System;
using System.Collections;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.Windows.Forms;

internal static class OverlayAppearance
{
    internal static readonly Color Surface = Color.FromArgb(27, 30, 36);
    internal static readonly Color Field = Color.FromArgb(37, 42, 52);
    internal static readonly Color Ink = Color.FromArgb(241, 245, 249);
    internal static readonly Color Muted = Color.FromArgb(174, 184, 201);
    internal static readonly Color Outline = Color.FromArgb(51, 56, 69);
    private static readonly FontFamily CapsuleFont = new FontFamily("Microsoft YaHei UI");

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
            default: return Muted;
        }
    }

    internal static Color CompressionLamp(Dictionary<string, object> health)
    {
        int count;
        if (!int.TryParse(Text(health, "compaction_count"), NumberStyles.Integer, CultureInfo.InvariantCulture, out count))
            return Lamp("gray");
        switch (Math.Min(count, 5))
        {
            case 0:
            case 1:
            case 2: return Lamp("green");
            case 3: return Lamp("yellow");
            case 4: return Lamp("orange");
            case 5: return Lamp("red");
            default: return Lamp("gray");
        }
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
            case "orange": return "准备收尾";
            case "red": return "本轮结束后交接";
            case "gray": return "等待有效上下文读数";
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
        int width = (int)Math.Round(42 * scale);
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

    private static string ContextPercent(Dictionary<string, object> health)
    {
        double ratio;
        return double.TryParse(Text(health, "context_ratio"), NumberStyles.Float, CultureInfo.InvariantCulture, out ratio)
            ? ratio.ToString("0%", CultureInfo.InvariantCulture) : "";
    }

    internal static void PaintCapsule(Graphics g, Size size, Dock dock, Dictionary<string, object> health, bool hover)
    {
        g.SmoothingMode = SmoothingMode.AntiAlias;
        float scale = dock.Scale;
        Color lamp = CompressionLamp(health);
        using (GraphicsPath path = Rounded(new RectangleF(.5f, .5f, size.Width - 1, size.Height - 1), size.Height - 1))
        using (Brush fill = new SolidBrush(hover ? Color.FromArgb(31, 35, 43) : Surface))
        using (Pen edge = new Pen(Outline))
        {
            g.FillPath(fill, path);
            g.DrawPath(edge, path);
        }
        g.ScaleTransform(scale, scale);
        float height = size.Height / scale;
        float middle = height / 2;
        float lampX = dock.Compact ? 9 : 12;
        int alpha = 36 + (int)(24 * (1 + Math.Sin(Environment.TickCount / 450.0)));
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
        float badgeX = ActionBounds(size, scale).Left / scale - 24;
        RectangleF badge = new RectangleF(badgeX, middle - 10, 20, 20);
        using (Brush fill = new SolidBrush(Field))
        using (Pen edge = new Pen(Outline, .75f))
        {
            g.FillEllipse(fill, badge);
            g.DrawEllipse(edge, badge);
        }
        RectangleF badgeLabel = badge;
        badgeLabel.Inflate(-3, 0);
        PaintCapsuleLabel(g, count, 11, badgeLabel, Ink);
        float percentX = dock.Compact ? 16 : 21;
        PaintCapsuleLabel(g, percentage.Length == 0 ? "—%" : percentage, 11,
                          new RectangleF(percentX, 0, badge.Left - percentX - 4, height), Ink);
    }

    internal static string HoverBody(Dictionary<string, object> snapshot)
    {
        Dictionary<string, object> health = Map(snapshot, "health");
        IEnumerable reasons = null;
        if (health != null && health.ContainsKey("reasons")) reasons = health["reasons"] as IEnumerable;
        List<string> lines = new List<string>();
        if (reasons != null) foreach (object reason in reasons) lines.Add(Convert.ToString(reason));
        string baseline = Text(health, "awaiting_post_compaction") == "True" ? "等待压后读数" : Tokens(Text(health, "post_compaction_input_tokens"));
        string cache = Text(Map(health, "cache_averages"), "cache_hit_pct");
        string percentage = ContextPercent(health);
        string currentText = Tokens(Text(health, "current_input_tokens"));
        if (percentage.Length > 0) currentText += " (" + percentage + ")";
        lines.Add(string.Format("当前输入 {0}   ·   压后基线 {1}", currentText, baseline));
        Dictionary<string, object> averages = Map(health, "cache_averages");
        lines.Add("缓存复用 " + (cache.Length == 0 ? "—" : cache + "%"));
        if (cache.Length > 0)
            lines.Add("缓存输入 " + Tokens(Text(averages, "cached_input")) + " / 未缓存输入 " + Tokens(Text(averages, "uncached_input")));
        if (Text(snapshot, "resolution") == "recent") lines.Add("按最近活跃会话定位");
        lines.Add("点击「交接」按钮 → " + Text(snapshot, "next_title"));
        return string.Join(Environment.NewLine, lines.ToArray());
    }

    private static string Tokens(string text)
    {
        double value;
        return double.TryParse(text, NumberStyles.Number, CultureInfo.InvariantCulture, out value)
            ? (value / 1000).ToString("0.#", CultureInfo.InvariantCulture) + "K" : "—";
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
        FlatAppearance.MouseOverBackColor = Color.FromArgb(54, 64, 82);
        FlatAppearance.MouseDownBackColor = Color.FromArgb(44, 51, 66);
        BackColor = OverlayAppearance.Field;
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
    internal FloatingCard(bool passive)
    {
        this.passive = passive;
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        StartPosition = FormStartPosition.Manual;
        BackColor = OverlayAppearance.Surface;
        ForeColor = OverlayAppearance.Ink;
        Font = new Font("Microsoft YaHei UI", 9);
    }

    protected override bool ShowWithoutActivation { get { return passive; } }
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

    internal void Place(Dock dock, int width, int height)
    {
        Rectangle screen = Screen.FromRectangle(dock.Bounds).WorkingArea;
        int w = (int)Math.Round(width * dock.Scale);
        int h = (int)Math.Round(height * dock.Scale);
        int x = Math.Max(screen.Left, Math.Min(dock.Bounds.Right - w, screen.Right - w));
        int y = Math.Max(screen.Top, dock.Bounds.Top - h - (int)Math.Round(8 * dock.Scale));
        Bounds = new Rectangle(x, y, w, h);
        OverlayAppearance.Shape(this, 20 * dock.Scale);
    }
}
