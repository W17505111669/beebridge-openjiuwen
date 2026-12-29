using System;
using System.Drawing;
using System.Diagnostics;
using System.Windows.Forms;
using System.Collections.Generic;

namespace FormLab {
    internal sealed class Hub:Form{
        readonly Ledger db;
        readonly float d;
        readonly Dictionary<string,Form> open=new Dictionary<string,Form>();
        int S(int n){return (int)Math.Round(n*d);}
        Rectangle R(int x,int y,int w,int h){return new Rectangle(S(x),S(y),S(w),S(h));}
        public Hub(Ledger ledger){
            db=ledger;
            using(var g=Graphics.FromHwnd(IntPtr.Zero))d=g.DpiX/96f;
            Text="FormLab Pro · 业务流程测试台";
            Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            AutoScaleMode=AutoScaleMode.None;StartPosition=FormStartPosition.CenterScreen;
            var area=Screen.PrimaryScreen.WorkingArea;
            ClientSize=new Size(Math.Min(S(992),area.Width-32),Math.Min(S(690),area.Height-65));
            MinimumSize=new Size(Math.Min(S(780),area.Width-28),Math.Min(S(550),area.Height-42));
            AutoScroll=true;BackColor=Ui.Bg;
            var canvas=new Palette{BackColor=Ui.Bg,Size=new Size(S(984),S(666))};
            Controls.Add(canvas);
            string[] hints={"父窗回填  /  同名字段  /  并行单据","基本信息  /  交付  /  结算","申请  /  复核  /  终审","滚动明细  /  单元格编辑  /  差异复核"};
            string[] tags={"多窗口","多标签页","嵌套弹窗","自绘表格"};
            string[] desc={"在独立窗口登记承运商，核对回填对象和单据归属。","分页填写合同，检查隐藏页的必填字段及同名联系人。","逐级复核付款信息，验证确认、退回与驳回路径。","在手绘网格中录入实盘数，核对首行和末行。"};
            Color[] accents={Ui.Teal,Ui.C("#365BA1"),Ui.C("#96552D"),Ui.C("#7050A1")};
            canvas.Paint+=delegate(object sender,PaintEventArgs e){
                var g=e.Graphics;
                using(var brush=new SolidBrush(Ui.Navy))g.FillRectangle(brush,R(0,0,984,78));
                Ui.Box(g,R(31,20,38,38),Ui.Teal,Ui.Teal,S(8));
                g.FillRectangle(Brushes.White,R(40,29,20,4));g.FillRectangle(Brushes.White,R(40,36,5,13));
                g.FillRectangle(Brushes.White,R(48,36,12,5));g.FillRectangle(Brushes.PaleTurquoise,R(48,44,12,5));
                Ui.Text(g,"FormLab Pro",R(82,0,222,78),Color.White,S(22),true);
                Ui.Text(g,"桌面自动化测试台",R(254,0,240,78),Ui.C("#C9DDE6"),S(14));
                Ui.Text(g,"业务流程",R(33,94,190,41),Ui.Ink,S(26),true);
                Ui.Text(g,"打开场景即创建独立测试轮次。保存记录和操作事件仅写入本地。",R(34,137,906,26),Ui.Muted,S(14));
                for(int i=0;i<4;i++){
                    int x=33+465*(i%2),y=180+199*(i/2);
                    Ui.Box(g,R(x,y,448,181),Color.White,Ui.Stroke,S(12));
                    Ui.Box(g,R(x+21,y+20,45,40),Ui.Faint,Ui.Faint,S(9));
                    Ui.Text(g,"0"+(i+1),R(x+21,y+20,45,40),accents[i],S(16),true,true);
                    Ui.Text(g,LabSession.Titles[i],R(x+80,y+16,210,46),Ui.Ink,S(20),true);
                    Ui.Text(g,tags[i],R(x+330,y+20,100,34),accents[i],S(13),true,true);
                    Ui.Text(g,desc[i],R(x+22,y+71,403,28),Ui.Muted,S(13));
                    Ui.Text(g,hints[i],R(x+22,y+117,287,39),accents[i],S(12),true);
                }
                Ui.Text(g,"经典模板库",R(34,578,220,36),Ui.Ink,S(17),true);
                Ui.Text(g,"保留采购、员工、库存、报销及其他可编辑表格。",R(34,611,580,24),Ui.Muted,S(13));
            };
            AddButton(canvas,"验收记录",R(821,21,130,36),delegate{
                var recent=db.Query("SELECT id FROM runs ORDER BY rowid DESC LIMIT 1");
                if(recent.Count==0)MessageBox.Show(this,"请先打开任意场景。","验收记录");
                else LabSession.ShowReview(db,recent[0][0]);
            },false);
            AddButton(canvas,"打开数据目录",R(668,21,140,36),delegate{Process.Start(new ProcessStartInfo(Program.Root){UseShellExecute=true});},false);
            for(int i=0;i<4;i++){
                string key=LabSession.Keys[i];
                AddButton(canvas,"打开场景",R(351+465*(i%2),298+199*(i/2),109,37),()=>Launch(key),true);
            }
            AddButton(canvas,"打开模板库",R(810,586,140,41),()=>Launch("classic"),false);
            Resize+=delegate{canvas.Location=new Point(Math.Max(0,(ClientSize.Width-canvas.Width)/2),0);};
            FormClosing+=delegate(object o,FormClosingEventArgs e){
                foreach(Form w in new List<Form>(open.Values)){
                    if(w.IsDisposed)continue;
                    if(!w.Enabled){e.Cancel=true;MessageBox.Show(this,"请先处理当前场景中的弹窗。","FormLab Pro");break;}
                    w.Close();
                    if(!w.IsDisposed){e.Cancel=true;break;}
                }
            };
        }
        void AddButton(Control parent,string title,Rectangle rect,Action click,bool main){
            var b=Ui.Btn(title,click,S(13),main);b.Bounds=rect;parent.Controls.Add(b);
        }
        void Launch(string key){
            Form target;
            if(!open.TryGetValue(key,out target)||target.IsDisposed){
                target=LabSession.Open(db,key,"");open[key]=target;target.Show(this);
            }else{
                if(target.WindowState==FormWindowState.Minimized)target.WindowState=FormWindowState.Normal;
                target.Activate();
            }
        }
    }
}
