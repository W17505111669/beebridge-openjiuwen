// Standalone native Win32 exercise. No automation API. Only buttons commit.
// Compile from source in a fresh private directory. Never ship in the console.
using System;
using System.IO;
using System.Text;
using System.Drawing;
using System.Windows.Forms;
using System.Runtime.InteropServices;

internal sealed class DispatchDesk : Form {
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern IntPtr CreateWindowExW(int ex, string kind, string caption, int style,
        int x, int y, int width, int height, IntPtr parent, IntPtr id, IntPtr module, IntPtr data);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern int GetWindowTextW(IntPtr child, StringBuilder text, int count);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern bool SetWindowTextW(IntPtr child, string text);
    [DllImport("user32.dll")]
    static extern IntPtr SendMessageW(IntPtr child, int msg, IntPtr param, IntPtr value);
    readonly IntPtr[] fields = new IntPtr[4];
    readonly string log = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "dispatch.tsv");
    readonly Font ui = new Font("Microsoft YaHei UI", 11);
    IntPtr history;
    readonly IntPtr font;
    readonly FileStream owner;
    public DispatchDesk(string caption, bool reorder) {
        Text = caption;
        ClientSize = new Size(680, 446);
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        // Additional windows may be viewed for ambiguity tests but cannot
        // commit against another instance's stale query results.
        try { owner = new FileStream(log+".owner",FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None); }
        catch(IOException) { owner = null; }
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.White;
        font = ui.ToHfont();
        string[] names = {"发运单号","收货人","收货地","运单号"};
        for (int i=0;i<4;i++) {
            int y = 28 + (reorder ? 3-i : i) * 50;
            Add(201+i, "Static", names[i], 0x200, 30, y, 105, 34);
            fields[i] = Add(101+i, "Edit", "", 0x00810080, 148, y, 490, 34);
        }
        Add(401,"Button","保存",0x10000,396,236,110,38);
        Add(402,"Button","放弃",0x10000,528,236,110,38);
        Add(205,"Static","历史记录",0x200,30,300,105,34);
        history = Add(301,"Edit","",0x00A00804,148,300,490,120);
        Reload();
        if(owner==null) Enabled=false;
    }
    IntPtr Add(int id,string kind,string caption,int flags,int x,int y,int w,int h) {
        var child=CreateWindowExW(0,kind,caption,0x50000000|flags,x,y,w,h,Handle,
                                   (IntPtr)id,IntPtr.Zero,IntPtr.Zero);
        if (child==IntPtr.Zero) throw new InvalidOperationException();
        SendMessageW(child,0x30,font,(IntPtr)1);
        return child;
    }
    string[] ReadJournal() {
        return File.Exists(log) ? File.ReadAllLines(log,Encoding.UTF8) : new string[0];
    }
    void Reload() {
        string[] rows=ReadJournal();
        SetWindowTextW(history,rows.Length.ToString()+(rows.Length==0 ? "" : "\r\n"+String.Join("\r\n",rows)));
    }
    void Complete(bool save) {
        if(owner==null) return;
        var values=new string[4];
        for(int i=0;i<4;i++) {
            var text=new StringBuilder(256);
            GetWindowTextW(fields[i],text,text.Capacity);
            values[i]=text.ToString();
            if(values[i].Length==0 || values[i].Length>80 || values[i].Contains("|")) return;
        }
        foreach(string row in ReadJournal()) if(row.Split('|')[1]==values[0]) return;
        File.AppendAllText(log,(save ? "SAVED|" : "DISCARDED|")+String.Join("|",values)+"\r\n",Encoding.UTF8);
        foreach(var field in fields) SetWindowTextW(field,"");
        Reload();
    }
    protected override void WndProc(ref Message m) {
        if (m.Msg==0x111 && (m.WParam.ToInt64()==401 || m.WParam.ToInt64()==402)) {
            Complete(m.WParam.ToInt64()==401);
            return;
        }
        base.WndProc(ref m);
    }
    [STAThread] static void Main(string[] args) {
        Application.EnableVisualStyles();
        Application.Run(new DispatchDesk(args.Length>0 ? args[0] : "发运登记 · 隔离练习",
                                          args.Length>1 && args[1]=="reorder"));
    }
}
