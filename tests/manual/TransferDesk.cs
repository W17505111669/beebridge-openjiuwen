// Standalone exercise B. No network, automation API, focus-triggered saves or shared source process.
using System;
using System.IO;
using System.Text;
using System.Drawing;
using System.Windows.Forms;
using System.Runtime.InteropServices;

internal sealed class TransferDesk : Form {
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern IntPtr CreateWindowExW(int ex, string kind, string caption, int style,
        int x, int y, int w, int h, IntPtr owner, IntPtr id, IntPtr module, IntPtr data);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern bool SetWindowTextW(IntPtr handle, string text);
    [DllImport("user32.dll")]
    static extern bool DestroyWindow(IntPtr handle);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern int GetWindowTextW(IntPtr handle, StringBuilder text, int size);
    [DllImport("user32.dll")]
    static extern IntPtr SendMessageW(IntPtr handle, int msg, IntPtr param, IntPtr value);
    [DllImport("gdi32.dll")]
    static extern bool DeleteObject(IntPtr obj);

    static readonly string Home = AppDomain.CurrentDomain.BaseDirectory;
    static readonly string Ledger = Path.Combine(Home,"ledger.tsv");
    static readonly Encoding Utf8 = new UTF8Encoding(false,true);
    readonly IntPtr font = new Font("Microsoft YaHei UI",10).ToHfont();
    readonly IntPtr[] edits = new IntPtr[5];
    readonly TransferDesk parent;
    readonly IntPtr ticket;
    readonly IntPtr history;
    readonly IntPtr[] commands = new IntPtr[3];
    readonly FileStream writer;
    string draft;
    bool clearing;

    TransferDesk(TransferDesk owner) {
        parent = owner;
        bool child = owner!=null;
        Text = child ? "承运登记 B · 隔离练习" : "发运工作台 B · 隔离练习";
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = child ? FormStartPosition.CenterParent : FormStartPosition.CenterScreen;
        ClientSize = new Size(700, child ? 228 : 566);
        BackColor = Color.White;
        draft = child ? owner.draft : Guid.NewGuid().ToString("N");
        Add(200,"Static","发运练习账套",0x200,20,14,128);
        ticket = Add(300,"Static",draft,0x200,154,14,522);
        string[] labels = {"发运单号","收货人","收货地","承运商","运单号"};
        for(int i=child ? 3 : 0; i<5; ++i) {
            int y=60+(child ? i-3 : i)*46;
            Add(201+i,"Static",labels[i],0x200,20,y,128);
            bool locked = !child && i>=3;
            edits[i]=Add(101+i,"Edit",child ? owner.Read(i) : "",locked ? 0x00800880 : 0x00810080,154,y,522);
        }
        if(child) {
            Add(404,"Button","应用承运商",0x10000,340,168,156);
            Add(405,"Button","取消登记",0x10000,520,168,156);
        } else {
            AddCommands();
            Add(206,"Static","已保存 · 票号 / 发运单号 / 收货人 / 收货地 / 承运商 / 运单号",0x200,20,344,656);
            history=Add(301,"Edit","",0x00B008C4,20,384,656,162);
            try { writer=new FileStream(Ledger,FileMode.OpenOrCreate,FileAccess.Write,FileShare.Read); }
            catch(IOException) { Enabled=false; return; }
            writer.Seek(0,SeekOrigin.End);
            Reload();
        }
    }
    IntPtr Add(int id,string kind,string caption,int flags,int x,int y,int w,int h=34) {
        var handle=CreateWindowExW(0,kind,caption,0x50000000|flags,x,y,w,h,Handle,
                                   (IntPtr)id,IntPtr.Zero,IntPtr.Zero);
        if(handle==IntPtr.Zero) throw new InvalidOperationException();
        SendMessageW(handle,0x30,font,(IntPtr)1);
        return handle;
    }
    string Read(int i) {
        var text=new StringBuilder(258);
        GetWindowTextW(edits[i],text,text.Capacity);
        return text.ToString();
    }
    string[] Values() {
        var values=new string[5];
        for(int i=0; i<5; ++i) values[i]=(parent!=null && i<3 ? parent : this).Read(i);
        return values;
    }
    static void Log(string file,string line) {
        File.AppendAllText(Path.Combine(Home,file+".tsv"),line+"\r\n",Utf8);
    }
    static string[] Query() {
        using(var file=new FileStream(Ledger,FileMode.Open,FileAccess.Read,FileShare.ReadWrite))
        using(var reader=new StreamReader(file,Utf8)) {
            var lines=new System.Collections.Generic.List<string>();
            string line;
            while((line=reader.ReadLine())!=null) lines.Add(line);
            return lines.ToArray();
        }
    }
    void Reload() {
        string[] rows=Query();
        SetWindowTextW(history,rows.Length.ToString()+(rows.Length==0 ? "" : "\r\n"+String.Join("\r\n",rows)));
    }
    void AddCommands() {
        commands[0]=Add(401,"Button","登记承运商",0x10000,154,300,156);
        commands[1]=Add(402,"Button","保存发运单",0x10000,340,300,156);
        commands[2]=Add(403,"Button","放弃草稿",0x10000,520,300,156);
    }
    void ResetDraft() {
        // Model a fresh set of controls for each document. Delayed messages
        // sent to the previous HWNDs cannot land on a different shipment.
        clearing=true;
        foreach(var handle in commands) if(!DestroyWindow(handle)) { Enabled=false; return; }
        foreach(var handle in edits) if(!DestroyWindow(handle)) { Enabled=false; return; }
        draft=Guid.NewGuid().ToString("N");
        SetWindowTextW(ticket,draft);
        for(int i=0;i<5;++i)
            edits[i]=Add(101+i,"Edit","",i>=3 ? 0x00800880 : 0x00810080,154,60+46*i,522);
        AddCommands();
        clearing=false;
    }
    void Command(int id) {
        if(!Enabled || (parent==null && writer==null)) return;
        string[] values=Values();
        string row=draft+"\t"+String.Join("\t",values);
        if(parent!=null) {
            if(id==405) { Close(); return; }
            if(id!=404 || draft!=parent.draft) return;
            Log("attempts","ship_apply\t"+row);
            if(values[3].Length==0 || values[4].Length==0) return;
            for(int i=3; i<5; ++i) SetWindowTextW(parent.edits[i],values[i]);
            Close();
        } else if(id==401) {
            Log("attempts","ship_open\t"+row);
            var child=new TransferDesk(this);
            child.FormClosed += delegate { Enabled=true; };
            Enabled=false;
            child.Show(this);
        } else if(id==402) {
            Log("attempts","ship_save\t"+row);
            foreach(string value in values) {
                if(value.Trim().Length==0 || value.Length>256 || value!=value.Trim()) return;
                foreach(char c in value) if(Char.IsControl(c)) return;
            }
            foreach(string old in Query()) {
                var parts=old.Split('\t');
                if(parts.Length!=6 || parts[0]==draft || String.Equals(parts[1],values[0],StringComparison.OrdinalIgnoreCase))
                    return;
            }
            byte[] data=Utf8.GetBytes(row+"\r\n");
            writer.Write(data,0,data.Length);
            writer.Flush(true);
            Reload();
            ResetDraft();
        } else if(id==403) {
            ResetDraft();
        }
    }
    protected override void WndProc(ref Message m) {
        if(m.Msg==0x111) {
            int id=(int)(m.WParam.ToInt64()&0xffff);
            int code=(int)(m.WParam.ToInt64()>>16);
            if(code==0 && id>=401 && id<=405) {
                Command(id);
                return;
            }
            if(code==0x300 && !clearing && id>=101 && id<=(parent==null ? 103 : 105))
                Log("edits",draft+"\t"+id+"\t"+Read(id-101));
        }
        base.WndProc(ref m);
    }
    protected override void OnFormClosed(FormClosedEventArgs e) {
        if(writer!=null) writer.Dispose();
        DeleteObject(font);
        base.OnFormClosed(e);
    }
    [STAThread] static void Main() {
        Application.EnableVisualStyles();
        Application.Run(new TransferDesk(null));
    }
}
