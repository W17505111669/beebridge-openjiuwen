using System;
using System.Collections.Generic;
using System.Drawing;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace FormLab {
    // The automation target uses standard HWND classes, including individual grid cells.
    internal static class Win {
        [DllImport("user32", CharSet=CharSet.Unicode,SetLastError=true)]
        public static extern IntPtr CreateWindowEx(int ex,string cls,string text,int style,int x,int y,int w,int h,IntPtr parent,IntPtr id,IntPtr module,IntPtr data);
        [DllImport("user32")] public static extern bool DestroyWindow(IntPtr hwnd);
        [DllImport("user32")] public static extern bool EnableWindow(IntPtr hwnd,bool yes);
        [DllImport("user32")] public static extern IntPtr SetFocus(IntPtr hwnd);
        [DllImport("user32")] public static extern IntPtr GetFocus();
        [DllImport("user32")] public static extern bool MoveWindow(IntPtr hwnd,int x,int y,int w,int h,bool redraw);
        [DllImport("user32")] public static extern bool IsWindowEnabled(IntPtr hwnd);
        [DllImport("user32",CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr hwnd,StringBuilder value,int capacity);
        [DllImport("user32",CharSet=CharSet.Unicode)] public static extern int GetWindowTextLength(IntPtr hwnd);
        [DllImport("user32",CharSet=CharSet.Unicode)] public static extern IntPtr SendMessage(IntPtr hwnd,int msg,IntPtr w,IntPtr l);
        [DllImport("user32",CharSet=CharSet.Unicode)] public static extern IntPtr SendMessage(IntPtr hwnd,int msg,IntPtr w,string l);
        [DllImport("gdi32")] public static extern bool DeleteObject(IntPtr obj);
        [DllImport("gdi32")] public static extern IntPtr GetStockObject(int index);
        [DllImport("gdi32")] public static extern int SetBkColor(IntPtr dc,int color);
        [DllImport("gdi32")] public static extern int SetDCBrushColor(IntPtr dc,int color);
        [DllImport("gdi32")] public static extern int SetTextColor(IntPtr dc,int color);
        public static int Msg(IntPtr h,int m,int p=0,int q=0){return SendMessage(h,m,new IntPtr(p),new IntPtr(q)).ToInt32();}
        public static string Read(IntPtr h) {
            var s=new StringBuilder(GetWindowTextLength(h)+1);
            GetWindowText(h,s,s.Capacity);
            return s.ToString();
        }
    }

    internal sealed class Cell {
        public Field Def;
        public string Key;
        public List<IntPtr> Parts=new List<IntPtr>();
        public string Read(){
            IntPtr h=Parts[0];
            if(Def.type=="check")return Win.Msg(h,0xf0)==1?"true":"false";
            if(Def.type=="radio"){
                for(int i=0;i<Parts.Count;i++)if(Win.Msg(Parts[i],0xf0)==1)return Def.options[i];
                return "";
            }
            if(Def.type=="select"){
                int i=Win.Msg(h,0x147);
                return i<0?"":Def.options[i];
            }
            return Win.Read(h);
        }
        public void Set(string value) {
            value=value??"";
            if(Def.type=="check")Win.Msg(Parts[0],0xf1,value=="true"?1:0);
            else if(Def.type=="radio")for(int i=0;i<Parts.Count;i++)Win.Msg(Parts[i],0xf1,Def.options[i]==value?1:0);
            else if(Def.type=="select")Win.Msg(Parts[0],0x14e,Def.options.IndexOf(value));
            else Win.SendMessage(Parts[0],12,IntPtr.Zero,value);
        }
    }

    internal sealed class Sheet : Panel, IMessageFilter {
        public List<Cell> Cells=new List<Cell>();
        readonly HashSet<IntPtr> headers=new HashSet<IntPtr>();
        public List<IntPtr> Tabs=new List<IntPtr>();
        public Dictionary<IntPtr,Rectangle> Boxes=new Dictionary<IntPtr,Rectangle>();
        public Dictionary<IntPtr,Cell> Map=new Dictionary<IntPtr,Cell>();
        public Dictionary<IntPtr,Action> Commands=new Dictionary<IntPtr,Action>();
        public List<Action<Graphics>> Layers=new List<Action<Graphics>>();
        public bool Building;
        public Action<string> Changed;
        public Action<Rectangle> Reveal;
        public readonly float D;
        IntPtr font;
        int serial;
        public int S(int n){return (int)Math.Round(n*D);}
        public Sheet(float dpi) {
            D=dpi;
            SetStyle(ControlStyles.UserPaint|ControlStyles.AllPaintingInWmPaint|ControlStyles.OptimizedDoubleBuffer,true);
            BackColor=Ui.Bg;
            using(var f=Ui.FontAt(S(14),false))font=f.ToHfont();
            Application.AddMessageFilter(this);
        }
        protected override void Dispose(bool disposing){
            if(disposing)Application.RemoveMessageFilter(this);
            base.Dispose(disposing);
            if(font!=IntPtr.Zero){Win.DeleteObject(font);font=IntPtr.Zero;}
        }
        public void ClearAll(){
            Building=true;
            foreach(var h in Boxes.Keys)Win.DestroyWindow(h);
            Boxes.Clear();Cells.Clear();Map.Clear();Tabs.Clear();Layers.Clear();Commands.Clear();headers.Clear();serial=0;
        }
        public IntPtr Add(string cls,string text,int id,Rectangle r,int style,bool tab=false) {
            var h=Win.CreateWindowEx(0,cls,text??"",0x50000000|style|(tab?0x10000:0),r.X,r.Y,r.Width,r.Height,Handle,new IntPtr(id),IntPtr.Zero,IntPtr.Zero);
            if(h==IntPtr.Zero)throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            Win.SendMessage(h,0x30,font,new IntPtr(1));
            Boxes[h]=r;
            if(tab)Tabs.Add(h);
            return h;
        }
        public void LabelFor(string label,Rectangle r,bool header=false) {
            var h=Add("STATIC",label,30000+Boxes.Count,r,0x4000|0x200|0x80);
            if(header)headers.Add(h);
        }
        public void Input(Field f,string key,string value,Rectangle r) {
            var cell=new Cell{Def=f,Key=key};
            Cells.Add(cell);
            bool enabled=!f.disabled && !f.readOnly;
            int id=1000+serial++;
            bool edit=false;
            if(f.type=="radio") {
                int unit=r.Width/f.options.Count;
                for(int i=0;i<f.options.Count;i++)
                    cell.Parts.Add(Add("BUTTON",f.options[i],i==0?id:20000+Boxes.Count,new Rectangle(r.X+unit*i,r.Y,unit,r.Height),4,enabled));
            } else if(f.type=="check")cell.Parts.Add(Add("BUTTON","是",id,r,3,enabled));
            else if(f.type=="select"){
                var h=Add("COMBOBOX","",id,new Rectangle(r.X,r.Y,r.Width,S(230)),0x200003,enabled);
                foreach(string opt in f.options)Win.SendMessage(h,0x143,IntPtr.Zero,opt);
                Win.Msg(h,0x153,-1,r.Height-S(6));
                Boxes[h]=r;
                cell.Parts.Add(h);
            } else {
                edit=true;
                bool multi=f.type=="memo";
                var inner=new Rectangle(r.X+S(8),r.Y+S(6),r.Width-S(16),r.Height-S(10));
                var h=Add("EDIT","",id,inner,(multi?0x201044:0x80)|(f.readOnly?0x800:0),enabled);
                cell.Parts.Add(h);
                if(f.type=="date")Win.SendMessage(h,0x1501,IntPtr.Zero,"YYYY-MM-DD");
                Layers.Add(g=>{
                    var border=Win.GetFocus()==h?Ui.Teal:Ui.Stroke;
                    Ui.Box(g,r,enabled?Color.White:Ui.Faint,border,S(5));
                });
            }
            foreach(var h in cell.Parts){
                Map[h]=cell;
                if(f.disabled||(!edit&&f.readOnly))Win.EnableWindow(h,false);
            }
            cell.Set(value);
        }
        public void ButtonAt(string text,int id,Rectangle r,Action command) {
            IntPtr h=Add("BUTTON",text,id,r,0x0b,true);
            Commands[h]=command;
        }
        public Dictionary<string,string> Values(){
            return Cells.ToDictionary(c=>c.Key,c=>c.Read());
        }
        public bool PreFilterMessage(ref Message m) {
            if(IsDisposed||m.Msg!=0x100||m.WParam.ToInt32()!=9)return false;
            int pos=Tabs.IndexOf(m.HWnd);
            if(pos<0)return false;
            int delta=(ModifierKeys & Keys.Shift)!=0?-1:1;
            for(int i=0;i<Tabs.Count;i++){
                pos=(pos+delta+Tabs.Count)%Tabs.Count;
                IntPtr h=Tabs[pos];
                if(!Win.IsWindowEnabled(h))continue;
                if(Reveal!=null)Reveal(Boxes[h]);
                Win.SetFocus(h);
                return true;
            }
            return true;
        }
        [StructLayout(LayoutKind.Sequential)]
        struct Draw {public uint type,id,item,action,state; public IntPtr hwnd,dc;public int l,t,r,b;public IntPtr data;}
        protected override void WndProc(ref Message m){
            if(m.Msg==0x2b&&m.LParam!=IntPtr.Zero){
                var d=(Draw)Marshal.PtrToStructure(m.LParam,typeof(Draw));
                if(d.type==4) {
                    using(var g=Graphics.FromHdc(d.dc)){
                        var r=new Rectangle(0,0,d.r,d.b);
                        bool main=d.id==900;
                        var color=(d.state&1)!=0?Ui.Navy:(main?Ui.Teal:Ui.Faint);
                        g.Clear(Color.White);
                        Ui.Box(g,r,color,(d.state&16)!=0?Ui.Navy:color,S(6));
                        Ui.Text(g,Win.Read(d.hwnd),r,(d.state&4)!=0?Ui.C("#91A3B3"):main||(d.state&1)!=0?Color.White:Ui.Ink,S(13),true,true);
                    }
                    m.Result=new IntPtr(1);return;
                }
            }
            if(m.Msg==0x138 || m.Msg==0x133 || m.Msg==0x135){
                Cell item;
                bool muted=Map.TryGetValue(m.LParam,out item)&&(item.Def.readOnly||item.Def.disabled);
                Color back=muted||headers.Contains(m.LParam)?Ui.Faint:Color.White;
                Win.SetBkColor(m.WParam,ColorTranslator.ToWin32(back));
                Win.SetTextColor(m.WParam,ColorTranslator.ToWin32(muted?Ui.Muted:Ui.Ink));
                Win.SetDCBrushColor(m.WParam,ColorTranslator.ToWin32(back));
                m.Result=Win.GetStockObject(18);return;
            }
            if(!Building && m.Msg==0x111 && m.LParam!=IntPtr.Zero){
                IntPtr h=m.LParam;
                int note=(int)((m.WParam.ToInt64()>>16)&0xffff);
                Action cmd;
                if(note==0&&Commands.TryGetValue(h,out cmd)){BeginInvoke(cmd);return;}
                Cell c;
                if(Map.TryGetValue(h,out c)){
                    if(note==0&&c.Def.type=="radio")c.Set(c.Def.options[c.Parts.IndexOf(h)]);
                    if(note==0x100||note==0x200)Invalidate();
                    if(note==0x300||note==1||note==0){
                        if(Changed!=null)Changed(c.Key);
                    }
                }
            }
            base.WndProc(ref m);
        }
        protected override void OnPaint(PaintEventArgs e){
            base.OnPaint(e);
            foreach(var draw in Layers)draw(e.Graphics);
        }
    }
}
