using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Automation.Provider;
using WF = System.Windows.Forms;
using W = System.Windows;
using WC = System.Windows.Controls;
using WM = System.Windows.Media;

static class Log
{
    static string path;
    static readonly object gate = new object();

    public static void Open(string file) { path = file; }

    static string Quote(string s)
    {
        var b = new StringBuilder("\"");
        foreach (char c in s)
        {
            if (c < 32 || c > 126 || c == '"' || c == '\\') b.Append("\\u").Append(((int)c).ToString("x4"));
            else b.Append(c);
        }
        return b.Append('"').ToString();
    }

    public static void Note(string kind, string name, string value)
    {
        lock (gate)
            File.AppendAllText(path, "{\"e\":" + Quote(kind) + ",\"name\":" + Quote(name) + ",\"value\":" + Quote(value) + "}\n");
    }
}

class Plain : WF.Form
{
    [DllImport("user32.dll", SetLastError = true)]
    static extern bool SetLayeredWindowAttributes(IntPtr hwnd, uint key, byte alpha, uint flags);

    readonly bool layered;

    public Plain(string title, int[] at, string color, bool topmost, bool layered)
    {
        this.layered = layered;
        Text = title;
        AutoScaleMode = WF.AutoScaleMode.None;
        FormBorderStyle = WF.FormBorderStyle.None;
        StartPosition = WF.FormStartPosition.Manual;
        Bounds = new System.Drawing.Rectangle(at[0], at[1], at[2], at[3]);
        BackColor = System.Drawing.ColorTranslator.FromHtml(color);
        TopMost = topmost;
        MouseDown += delegate(object s, WF.MouseEventArgs e) { Log.Note("down", title, e.Button.ToString()); };
        Activated += delegate { Log.Note("activated", title, ""); };
        Shown += delegate { Log.Note("ready", title, ""); };
    }

    protected override WF.CreateParams CreateParams
    {
        get
        {
            WF.CreateParams p = base.CreateParams;
            if (layered) p.ExStyle |= 0x80000;
            return p;
        }
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        if (layered && !SetLayeredWindowAttributes(Handle, 0, 255, 2)) throw new System.ComponentModel.Win32Exception();
    }
}

class Tog : W.FrameworkElement
{
    public readonly string Mode, Key;

    public Tog(string mode, string key)
    {
        Mode = mode;
        Key = key;
        Width = 120;
        Height = 24;
    }

    protected override void OnRender(WM.DrawingContext dc)
    {
        dc.DrawRectangle(WM.Brushes.LightBlue, null, new W.Rect(0, 0, ActualWidth, ActualHeight));
    }

    protected override AutomationPeer OnCreateAutomationPeer() { return new TogPeer(this); }
}

class TogPeer : FrameworkElementAutomationPeer, IToggleProvider
{
    readonly Tog tog;

    public TogPeer(Tog owner) : base(owner) { tog = owner; }

    public ToggleState ToggleState { get { return ToggleState.Off; } }

    public void Toggle()
    {
        Log.Note("toggle", tog.Mode, tog.Key);
        if (tog.Mode == "slow") Thread.Sleep(7000);
        if (tog.Mode == "fail") throw new InvalidOperationException("the provider failed");
    }

    public override object GetPattern(PatternInterface p) { return p == PatternInterface.Toggle ? this : base.GetPattern(p); }
    protected override AutomationControlType GetAutomationControlTypeCore() { return AutomationControlType.Button; }
    protected override string GetClassNameCore() { return "Tog"; }
    protected override string GetNameCore() { return "toggle " + tog.Mode; }
    protected override string GetAcceleratorKeyCore() { return tog.Key; }
    protected override bool IsControlElementCore() { return true; }
    protected override bool IsContentElementCore() { return true; }
}

static class Program
{
    static T Put<T>(WC.Canvas canvas, T child, string name, double x, double y, double w, double h) where T : W.FrameworkElement
    {
        child.Name = name;
        child.Width = w;
        child.Height = h;
        AutomationProperties.SetName(child, name);
        AutomationProperties.SetAutomationId(child, name);
        WC.Canvas.SetLeft(child, x);
        WC.Canvas.SetTop(child, y);
        canvas.Children.Add(child);
        return child;
    }

    static string NameOf(object source)
    {
        for (var d = source as W.DependencyObject; d != null; )
        {
            var f = d as W.FrameworkElement;
            if (f != null && f.Name.Length > 0 && !f.Name.StartsWith("PART_") && AutomationProperties.GetAutomationId(f).Length > 0) return f.Name;
            d = d is WM.Visual ? WM.VisualTreeHelper.GetParent(d) : W.LogicalTreeHelper.GetParent(d);
        }
        return "window";
    }

    static WC.Button Push(WC.Canvas canvas, string name, double x, double y, double w, double h)
    {
        WC.Button b = Put(canvas, new WC.Button(), name, x, y, w, h);
        b.Content = name;
        b.Click += delegate { Log.Note("clicked", name, ""); };
        return b;
    }

    static void Text(WC.Canvas canvas, string name, double y)
    {
        WC.TextBox t = Put(canvas, new WC.TextBox(), name, 20, y, 220, 30);
        t.TextChanged += delegate { Log.Note("text", name, t.Text); };
        t.GotKeyboardFocus += delegate { Log.Note("focus", name, ""); };
    }

    static void Wpf(string title, int x, int y)
    {
        var canvas = new WC.Canvas { Background = WM.Brushes.White };
        Push(canvas, "press", 20, 20, 120, 40);
        Text(canvas, "plain", 80);
        Text(canvas, "field", 130);
        Text(canvas, "covered", 180);
        WC.Panel.SetZIndex(Push(canvas, "overlay", 20, 180, 220, 30), 5);
        string[] modes = { "fast", "fail", "second", "slow" };
        string[] keys = { "Ctrl+1", "Ctrl+2", "Ctrl+2", "Ctrl+3" };
        for (int i = 0; i < modes.Length; i++)
        {
            var tog = new Tog(modes[i], keys[i]);
            WC.Canvas.SetLeft(tog, 270);
            WC.Canvas.SetTop(tog, 20 + 40 * i);
            canvas.Children.Add(tog);
        }
        var window = new W.Window
        {
            Title = title, Content = canvas, Left = x, Top = y, Width = 440, Height = 300,
            WindowStartupLocation = W.WindowStartupLocation.Manual, ShowActivated = false,
        };
        window.PreviewMouseDown += delegate(object s, W.Input.MouseButtonEventArgs e) { Log.Note("down", NameOf(e.OriginalSource), e.ChangedButton.ToString()); };
        window.Activated += delegate { Log.Note("activated", title, ""); };
        window.Deactivated += delegate { Log.Note("deactivated", title, ""); };
        window.ContentRendered += delegate { Log.Note("ready", title, ""); };
        new W.Application().Run(window);
    }

    static void Save(string title, string dir)
    {
        using (var dialog = new WF.SaveFileDialog())
        {
            dialog.AutoUpgradeEnabled = false;
            dialog.Title = title;
            dialog.InitialDirectory = dir;
            dialog.FileName = "old-name.txt";
            dialog.Filter = "Text|*.txt";
            dialog.RestoreDirectory = true;
            Log.Note("ready", title, "");
            bool ok = dialog.ShowDialog() == WF.DialogResult.OK;
            if (ok) File.WriteAllText(dialog.FileName, "cell");
            Log.Note(ok ? "saved" : "cancelled", title, ok ? dialog.FileName : "");
        }
    }

    [STAThread]
    static int Main(string[] a)
    {
        if (a[0] == "connect")
        {
            using (var c = new TcpClient(a[1], int.Parse(a[2], CultureInfo.InvariantCulture))) return c.Connected ? 0 : 3;
        }
        if (a[0] == "color")
        {
            using (var image = new System.Drawing.Bitmap(a[1]))
            {
                System.Drawing.Color c = image.GetPixel(image.Width / 2, image.Height / 2);
                File.WriteAllText(a[2], c.R + " " + c.G + " " + c.B);
            }
            return 0;
        }
        Log.Open(a[1]);
        string title = a[2];
        if (a[0] == "wpf") Wpf(title, int.Parse(a[3]), int.Parse(a[4]));
        else if (a[0] == "save") Save(title, a[3]);
        else
        {
            int[] at = { int.Parse(a[3]), int.Parse(a[4]), int.Parse(a[5]), int.Parse(a[6]) };
            string flags = a.Length > 8 ? a[8] : "";
            WF.Application.Run(new Plain(title, at, a[7], flags.Contains("top"), flags.Contains("layered")));
        }
        return 0;
    }
}
