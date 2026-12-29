// Read-only standalone source. All fifty values are visible native labels.
// The only command rotates the view, increments the revision and records the operator action.
using System;
using System.IO;
using System.Text;
using System.Drawing;
using System.Windows.Forms;
using System.Runtime.InteropServices;

internal sealed class TransferSource : Form {
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern IntPtr CreateWindowExW(int ex, string kind, string caption, int style,
        int x, int y, int w, int h, IntPtr owner, IntPtr id, IntPtr module, IntPtr data);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern bool SetWindowTextW(IntPtr handle, string text);
    [DllImport("user32.dll")]
    static extern IntPtr SendMessageW(IntPtr handle, int msg, IntPtr param, IntPtr value);

    readonly IntPtr[,] cells = new IntPtr[10,5];
    readonly IntPtr revision;
    readonly IntPtr font = new Font("Microsoft YaHei UI", 10).ToHfont();
    readonly string[] cities = {"苏州","宁波","杭州","上海","南京"};
    long version;

    TransferSource() {
        Text = "出库查询 A · 隔离练习";
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        ClientSize = new Size(774, 480);
        BackColor = Color.White;
        Add(200,"Static","出库练习账套 · 第一行是当前单据",16,12,360);
        Add(201,"Static","修订",412,12,54);
        revision = Add(202,"Static","0",470,12,130);
        Add(401,"Button","下一单",618,12,136);
        string[] labels = {"出库关联号","收件单位","目的地","物流公司","面单号"};
        for(int c=0; c<5; ++c) {
            Add(210+c,"Static",labels[c],16+150*c,56,136);
            for(int r=0; r<10; ++r)
                cells[r,c] = Add(100+5*r+c,"Static","",16+150*c,92+37*r,136);
        }
        RefreshTable();
    }
    IntPtr Add(int id,string kind,string text,int x,int y,int w) {
        int style = 0x50000000 | (kind=="Static" ? 0x200 : 0x10000);
        IntPtr h = CreateWindowExW(0,kind,text,style,x,y,w,32,Handle,(IntPtr)id,IntPtr.Zero,IntPtr.Zero);
        if(h==IntPtr.Zero) throw new InvalidOperationException();
        SendMessageW(h,0x30,font,(IntPtr)1);
        return h;
    }
    void RefreshTable() {
        for(int r=0; r<10; ++r) {
            int i=(int)((version+r)%10);
            string[] row={"DO-"+(26017+i),"星洲实验室",cities[i%5],
                          i%2==0 ? "东海物流" : "晨星运输",(428901+i).ToString("D10")};
            for(int c=0; c<5; ++c) SetWindowTextW(cells[r,c],row[c]);
        }
        SetWindowTextW(revision,version.ToString());
    }
    protected override void WndProc(ref Message m) {
        if(m.Msg==0x111 && m.WParam.ToInt64()==401) {
            File.AppendAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"source.tsv"),
                               "next\r\n",new UTF8Encoding(false));
            ++version;
            RefreshTable();
            return;
        }
        base.WndProc(ref m);
    }
    [STAThread] static void Main() {
        Application.EnableVisualStyles();
        Application.Run(new TransferSource());
    }
}
