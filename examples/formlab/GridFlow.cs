using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.Windows.Forms;

namespace FormLab {
    internal sealed class GridFlow : Form {
        readonly LabSession lab;
        readonly Sheet sheet;
        readonly StockGrid grid;
        readonly IntPtr receipt, save, review;
        bool error;
        int S(int n){return sheet.S(n);}

        public GridFlow(LabSession lab){
            this.lab=lab;
            Text=lab.Title("盘点");
            AutoScaleMode=AutoScaleMode.None;
            StartPosition=FormStartPosition.CenterScreen;
            Rectangle area=Screen.PrimaryScreen.WorkingArea;
            using(var g=Graphics.FromHwnd(IntPtr.Zero))
                sheet=new Sheet(Math.Min(g.DpiX/96f,Math.Min((area.Width-30)/730f,(area.Height-78)/450f)));
            MinimumSize=new Size(Math.Min(area.Width,S(730)),Math.Min(area.Height,S(450)));
            ClientSize=new Size(Math.Min(area.Width-S(28),S(948)),Math.Min(area.Height-S(78),S(660)));
            sheet.Dock=DockStyle.Fill;
            Controls.Add(sheet);
            sheet.Layers.Add(PaintSheet);
            Header("盘点单号","number",40,118,220);
            Header("仓库","warehouse",370,420,225);
            grid=new StockGrid(this);
            sheet.Controls.Add(grid);
            sheet.Tabs.Add(grid.Handle);
            receipt=sheet.Add("STATIC","待录入   ·   请填写单头和空白实盘数",990,Rectangle.Empty,0x4280);
            sheet.ButtonAt("保存盘点",900,Rectangle.Empty,Save);
            save=sheet.Tabs[3];
            sheet.ButtonAt("验收记录",901,Rectangle.Empty,lab.Review);
            review=sheet.Tabs[4];
            sheet.Changed=delegate{Status("正在录入   ·   尚未保存");};
            sheet.Resize+=delegate{LayoutSheet();};
            LayoutSheet();
            Shown+=delegate{Win.SetFocus(sheet.Tabs[0]);lab.Log("盘点单打开",Values());};
        }
        void Header(string title,string key,int left,int x,int width){
            sheet.LabelFor(title,new Rectangle(S(left),S(85),S(x-left-6),S(30)));
            sheet.Input(new Field{id=key,label=title,type="text"},key,"",
                new Rectangle(S(x),S(83),S(width),S(34)));
        }
        void Position(IntPtr h,Rectangle r){
            sheet.Boxes[h]=r;
            Win.MoveWindow(h,r.X,r.Y,r.Width,r.Height,true);
        }
        void LayoutSheet(){
            int w=sheet.Width,h=sheet.Height;
            grid.SetBounds(S(24),S(179),Math.Max(1,w-S(48)),Math.Max(S(80),h-S(267)));
            sheet.Boxes[grid.Handle]=grid.Bounds;
            Position(receipt,new Rectangle(S(40),h-S(54),Math.Max(1,w-S(320)),S(32)));
            Position(review,new Rectangle(w-S(260),h-S(56),S(102),S(36)));
            Position(save,new Rectangle(w-S(146),h-S(56),S(110),S(36)));
            sheet.Invalidate();
        }
        void PaintSheet(Graphics g){
            int w=sheet.Width,h=sheet.Height;
            using(var brush=new SolidBrush(Ui.Navy))g.FillRectangle(brush,0,0,w,S(54));
            Ui.Text(g,"FormLab Pro",new Rectangle(S(25),0,S(155),S(54)),Color.White,S(19),true);
            Ui.Text(g,"仓储盘点",new Rectangle(S(189),0,S(135),S(54)),Color.White,S(16),true);
            Ui.Text(g,"测试编号   "+lab.RunId,new Rectangle(w-S(246),0,S(222),S(54)),Ui.Mint,S(13),false,true);
            Ui.Box(g,new Rectangle(S(24),S(67),w-S(48),S(66)),Color.White,Ui.Stroke,S(8));
            if(w>=S(830)&&grid!=null){
                var countRect=new Rectangle(w-S(163),S(85),S(121),S(30));
                Ui.Box(g,countRect,Ui.Mint,Ui.Mint,S(15));
                Ui.Text(g,"已盘 "+grid.Completed+" / 12 行",countRect,Ui.Teal,S(13),true,true);
            }
            Ui.Text(g,"盘点明细  /  12 行",new Rectangle(S(26),S(134),S(170),S(45)),Ui.Ink,S(15),true);
            Ui.Text(g,"双击实盘数或按 F2 编辑    ·    Enter 确认    Tab 下一格    Esc 取消    End 末行",
                new Rectangle(S(188),S(134),w-S(210),S(45)),Ui.Muted,S(12));
            Ui.Box(g,new Rectangle(S(24),h-S(73),w-S(48),S(66)),Color.White,Ui.Stroke,S(8));
            using(var brush=new SolidBrush(error?Ui.Red:Ui.Teal))
                g.FillRectangle(brush,S(30),h-S(48),S(4),S(21));
        }
        void Status(string message,bool bad=false){
            error=bad;
            Win.SendMessage(receipt,12,IntPtr.Zero,message);
            sheet.Invalidate();
        }
        Dictionary<string,string> Values(){
            var values=sheet.Values();
            grid.Collect(values);
            return values;
        }
        void Save(){
            if(IsDisposed||!Win.IsWindowEnabled(Handle))return;
            var values=Values();
            string reason="";
            int missing=grid.Missing();
            if(!grid.Commit())reason=grid.Problem;
            else if(String.IsNullOrWhiteSpace(values["number"]))reason="请输入盘点单号";
            else if(String.IsNullOrWhiteSpace(values["warehouse"]))reason="请输入仓库";
            else if(missing>=0){
                reason="第 "+(missing+1)+" 行缺少实盘数";
                grid.Go(missing);
            }
            if(reason!=""){
                lab.Reject(reason,values);
                Status("校验失败   ·   "+reason,true);
                return;
            }
            values=Values();
            if(lab.Save(values["number"].Trim(),values))
                Status("已保存 #"+lab.SaveCount+"   ·   "+values["number"]+"   ·   12 行盘点明细");
            else Status("校验失败   ·   盘点单号重复，未再次保存",true);
        }

        // All cells share one drawing surface. The EDIT exists only during an edit.
        sealed class StockGrid : Control, IMessageFilter {
            readonly GridFlow host;
            readonly string[] names={"标签纸","封箱胶带","文件夹","包装袋","护角条","防静电袋",
                "收纳盒","条码碳带","瓦楞纸箱","气泡膜","打包带","防潮垫"};
            readonly int[] book={48,30,72,60,42,28,36,50,84,32,25,16};
            readonly string[] qty=new string[12];
            readonly string[] titles={"序号","物料编码","物料名称","账面数","实盘数  *","差异"};
            readonly int[] stops={0,8,25,49,65,84,100};
            readonly VScrollBar scroll=new VScrollBar();
            readonly int header,line;
            IntPtr editor,font;
            int row;
            int S(int n){return host.S(n);}
            int VisibleRows{get{return Math.Max(1,Math.Min(qty.Length,(Height-header)/line));}}
            public int Completed{get{return Array.FindAll(qty,value=>value!="").Length;}}
            public string Problem{get{return "第 "+(row+1)+" 行实盘数应为 0 至 999999 的整数";}}
            public StockGrid(GridFlow host){
                this.host=host;
                Text=AccessibleName="盘点明细";
                BackColor=Color.White;
                TabStop=true;
                SetStyle(ControlStyles.Selectable|ControlStyles.StandardDoubleClick|
                    ControlStyles.UserPaint|ControlStyles.AllPaintingInWmPaint|ControlStyles.OptimizedDoubleBuffer,true);
                header=S(36);line=S(38);
                for(int i=0;i<qty.Length;i++)qty[i]=i<2||i==qty.Length-1?"":book[i].ToString();
                using(var f=Ui.FontAt(S(14)))font=f.ToHfont();
                scroll.TabStop=false;
                scroll.Maximum=qty.Length-1;
                scroll.ValueChanged+=delegate{Invalidate();};
                scroll.Scroll+=delegate(object sender,ScrollEventArgs e){
                    if(!Commit())e.NewValue=e.OldValue;
                };
                Controls.Add(scroll);
                Application.AddMessageFilter(this);
            }
            protected override void Dispose(bool disposing){
                if(disposing)Application.RemoveMessageFilter(this);
                base.Dispose(disposing);
                if(font!=IntPtr.Zero){Win.DeleteObject(font);font=IntPtr.Zero;}
            }
            public void Collect(Dictionary<string,string> values){
                for(int i=0;i<qty.Length;i++)
                    values["R"+(i+1)+".qty"]=i==row&&editor!=IntPtr.Zero?Win.Read(editor):qty[i];
            }
            public int Missing(){
                for(int i=0;i<qty.Length;i++)
                    if(qty[i]==""&&(editor==IntPtr.Zero||row!=i))return i;
                return -1;
            }
            Rectangle Cell(int index,int col){
                int width=Width-scroll.Width;
                return Rectangle.FromLTRB(width*stops[col]/100,header+(index-scroll.Value)*line,
                    width*stops[col+1]/100,header+(index-scroll.Value+1)*line);
            }
            protected override void OnResize(EventArgs e){
                base.OnResize(e);
                if(line==0)return;
                scroll.SetBounds(Width-S(17),header,S(17),Math.Max(1,Height-header));
                scroll.LargeChange=VisibleRows;
                scroll.Value=Math.Min(scroll.Value,qty.Length-VisibleRows);
                if(editor!=IntPtr.Zero){Go(row);PlaceEditor();}
                Invalidate();
            }
            public void Go(int target){
                row=Math.Max(0,Math.Min(qty.Length-1,target));
                if(row<scroll.Value)scroll.Value=row;
                if(row>=scroll.Value+VisibleRows)scroll.Value=row-VisibleRows+1;
                Invalidate();
            }
            void PlaceEditor(){
                var cell=Rectangle.Inflate(Cell(row,4),-S(5),-S(7));
                Win.MoveWindow(editor,cell.X,cell.Y,cell.Width,cell.Height,true);
            }
            void StartEdit(){
                if(editor!=IntPtr.Zero){Win.SetFocus(editor);return;}
                Go(row);
                editor=Win.CreateWindowEx(0,"EDIT",qty[row],0x50000081,0,0,0,0,Handle,new IntPtr(1100),IntPtr.Zero,IntPtr.Zero);
                if(editor==IntPtr.Zero)throw new System.ComponentModel.Win32Exception();
                Win.SendMessage(editor,0x30,font,new IntPtr(1));
                PlaceEditor();
                Win.SetFocus(editor);
                Win.Msg(editor,0xb1,0,-1);
                host.Status("正在编辑第 "+(row+1)+" 行   ·   "+names[row]+"   ·   实盘数");
                host.lab.Log("开始编辑 R"+(row+1)+".qty",host.Values());
            }
            void Finish(bool cancel){
                var h=editor;
                editor=IntPtr.Zero;
                Win.DestroyWindow(h);
                Invalidate();
                host.lab.Log((cancel?"取消编辑 ":"提交编辑 ")+"R"+(row+1)+".qty",host.Values());
                host.Status("第 "+(row+1)+" 行   ·   "+(cancel?"已取消编辑":"已录入，尚未保存"));
            }
            public bool Commit(){
                if(editor==IntPtr.Zero)return true;
                int n;
                string text=Win.Read(editor);
                if(text.Length>6||!int.TryParse(text,NumberStyles.None,CultureInfo.InvariantCulture,out n)){
                    host.Status("校验失败   ·   "+Problem,true);
                    Win.SetFocus(editor);
                    Win.Msg(editor,0xb1,0,-1);
                    return false;
                }
                qty[row]=n.ToString(CultureInfo.InvariantCulture);
                Finish(false);
                return true;
            }
            public bool PreFilterMessage(ref Message m){
                if(IsDisposed||!IsHandleCreated||m.Msg!=0x100)return false;
                Keys key=(Keys)m.WParam.ToInt32();
                if(editor!=IntPtr.Zero&&m.HWnd==editor){
                    if(key==Keys.Escape){Finish(true);Focus();return true;}
                    if(key!=Keys.Enter&&key!=Keys.Tab)return false;
                    if(!Commit())return true;
                    int delta=(ModifierKeys&Keys.Shift)!=0?-1:1;
                    int target=row+delta;
                    if(key==Keys.Tab&&(target<0||target>=qty.Length))
                        Win.SetFocus(target<0?host.sheet.Tabs[1]:host.save);
                    else {
                        Focus();
                        Go(target);
                        if(key==Keys.Tab)StartEdit();
                    }
                    return true;
                }
                if(m.HWnd!=Handle||editor!=IntPtr.Zero)return false;
                switch(key){
                    case Keys.Home:Go(0);break;
                    case Keys.End:Go(qty.Length-1);break;
                    case Keys.PageDown:Go(row+VisibleRows);break;
                    case Keys.PageUp:Go(row-VisibleRows);break;
                    case Keys.Down:Go(row+1);break;
                    case Keys.Up:Go(row-1);break;
                    case Keys.Enter:case Keys.F2:StartEdit();break;
                    default:return false;
                }
                return true;
            }
            protected override void WndProc(ref Message m){
                if(m.Msg==0x111&&editor!=IntPtr.Zero&&m.LParam==editor&&
                    ((m.WParam.ToInt64()>>16)&0xffff)==0x200){
                    var h=editor;
                    BeginInvoke((Action)delegate{
                        if(!IsDisposed&&editor==h&&Win.GetFocus()!=h)Commit();
                    });
                }
                base.WndProc(ref m);
            }
            protected override void OnMouseDown(MouseEventArgs e){
                base.OnMouseDown(e);
                if(e.Y<header||e.Button!=MouseButtons.Left||!Commit())return;
                int i=scroll.Value+(e.Y-header)/line;
                if(i>=scroll.Value+VisibleRows)return;
                Focus();
                if(!Cell(i,4).Contains(e.Location)){
                    host.Status("该列只读   ·   请双击实盘数");
                    return;
                }
                Go(i);
                if(e.Clicks==2)StartEdit();
            }
            protected override void OnMouseWheel(MouseEventArgs e){
                if(!Commit())return;
                scroll.Value=Math.Max(0,Math.Min(qty.Length-VisibleRows,scroll.Value-Math.Sign(e.Delta)*3));
            }
            protected override void OnGotFocus(EventArgs e){base.OnGotFocus(e);Invalidate();}
            protected override void OnLostFocus(EventArgs e){base.OnLostFocus(e);Invalidate();}
            protected override void OnPaint(PaintEventArgs e){
                var g=e.Graphics;
                using(var bg=new SolidBrush(Ui.Navy))g.FillRectangle(bg,0,0,Width,header);
                for(int c=0;c<titles.Length;c++){
                    var rect=Cell(scroll.Value,c);rect.Y=0;rect.Height=header;
                    Ui.Text(g,titles[c],rect,c==4?Ui.C("#8BE7D2"):Color.White,S(13),true,true);
                }
                using(var faint=new SolidBrush(Ui.Faint))
                using(var mint=new SolidBrush(Ui.Mint))
                using(var rule=new Pen(Ui.Stroke))
                using(var focus=new Pen(Ui.Teal,S(2))){
                    for(int i=scroll.Value;i<scroll.Value+VisibleRows;i++){
                        bool selected=i==row&&(Focused||editor!=IntPtr.Zero);
                        int delta=qty[i]==""?0:int.Parse(qty[i])-book[i];
                        string[] cells={(i+1).ToString("00"),"WH-"+(1001+i),names[i],book[i].ToString(),
                            qty[i]==""?"待盘点":qty[i],qty[i]==""?"—":delta.ToString("+0;-0;0")};
                        for(int c=0;c<cells.Length;c++){
                            var r=Cell(i,c);
                            if(selected||c==4)g.FillRectangle(selected?mint:faint,r);
                            Color color=c==4&&qty[i]!=""?Ui.Teal:c==5&&delta!=0?(delta>0?Ui.Teal:Ui.Red):
                                c==0||c>=4?Ui.Muted:Ui.Ink;
                            if(c!=4||i!=row||editor==IntPtr.Zero)
                                Ui.Text(g,cells[c],r,color,S(14),c==4&&qty[i]!="",true);
                            g.DrawLine(rule,r.Left,r.Bottom-1,r.Right,r.Bottom-1);
                            if(selected&&c==4)g.DrawRectangle(focus,Rectangle.Inflate(r,-S(1),-S(1)));
                        }
                    }
                }
            }
        }
    }
}
