using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Globalization;
using System.Text;
using System.Windows.Forms;

namespace FormLab {
    static class Program {
        public static string Root;
        public static void Seed(string dest){
            var assembly=typeof(Program).Assembly;
            foreach(string folder in new[]{"templates","cases","flows"}){
                string path=Path.Combine(dest,folder);
                Directory.CreateDirectory(path);
                foreach(string res in assembly.GetManifestResourceNames().Where(s=>s.StartsWith(folder+".",StringComparison.Ordinal))){
                    string to=Path.Combine(path,res.Substring(folder.Length+1));
                    if(File.Exists(to))continue;
                    using(var input=assembly.GetManifestResourceStream(res))
                    using(var output=new FileStream(to,FileMode.CreateNew,FileAccess.Write))input.CopyTo(output);
                }
            }
        }
        public static void Error(Exception ex){
            MessageBox.Show(ex.Message,"FormLab · 操作未完成",MessageBoxButtons.OK,MessageBoxIcon.Warning);
        }
        [STAThread]
        static void Main(string[] args){
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.ThreadException+=(sender,e)=>Error(e.Exception);
            Root=Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"data");
            string template="purchase",scene="base",flow="home",tag="";
            for(int i=0;i+1<args.Length;i+=2){
                switch(args[i]){
                    case "--data": Root=Path.GetFullPath(args[i+1]);break;
                    case "--template": template=args[i+1];flow="classic";break;
                    case "--scenario": scene=args[i+1];flow="classic";break;
                    case "--flow": flow=args[i+1];break;
                    case "--tag": tag=args[i+1];break;
                }
            }
            try {
                Seed(Root);
                using(var db=new Ledger(Root))
                using(var form=LabSession.Open(db,flow,tag,template,scene))Application.Run(form);
            }catch(Exception ex){Error(ex);}
        }
    }
    internal sealed partial class MainWindow : Form {
        readonly Ledger db;
        readonly string dir=Path.Combine(Program.Root,"templates");
        readonly string[] builtins={"purchase","employee","stock","expense"};
        readonly string[] sceneKeys={"base","grid","reorder","rename","missing","locked","confirm","delay","reject"};
        readonly string[] scenes={"基准 · 逐格标签","常规 · 公共列头","调整次序","更换字段名称","缺少目标控件","只读与禁用","二次确认","延迟回执 · 2 秒","强制拒绝保存"};
        readonly float dpi;
        int S(int n){return (int)Math.Round(n*dpi);}
        readonly Palette top=new Palette(),side=new Palette(),head=new Palette(),foot=new Palette();
        readonly Panel scroll=new Panel(),navList=new Panel();
        readonly ComboBox sceneBox=new ComboBox();
        readonly List<Nav> navs=new List<Nav>();
        readonly Dictionary<string,string> draft=new Dictionary<string,string>();
        readonly Timer reflow=new Timer{Interval=140},delay=new Timer{Interval=2000};
        Sheet board;
        Button next,review,snapshot,reload,open,restore;
        Template current;
        string file,runId,info="";
        bool quiet,dirty,pending,showError,ready;
        int scenario,lastWidth,rowSerial,saveCount;
        Action delayedSave;
        public MainWindow(Ledger ledger,string template,string scene) {
            db=ledger;
            AutoScaleMode=AutoScaleMode.None;
            using(var g=Graphics.FromHwnd(IntPtr.Zero))dpi=g.DpiX/96f;
            Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            BackColor=Ui.Bg;
            Font=Ui.FontAt(S(14));
            StartPosition=FormStartPosition.CenterScreen;
            var work=Screen.PrimaryScreen.WorkingArea;
            MinimumSize=new Size(Math.Min(S(910),work.Width),Math.Min(S(550),work.Height));
            ClientSize=new Size(Math.Min(S(1190),work.Width-S(30)),Math.Min(S(752),work.Height-S(76)));
            KeyPreview=true;
            top.BackColor=Ui.Navy;side.BackColor=foot.BackColor=Color.White;
            head.BackColor=Ui.Bg;
            navList.AutoScroll=scroll.AutoScroll=true;
            board=new Sheet(dpi);
            scroll.Controls.Add(board);
            board.Changed=OnChanged;
            board.Reveal=Reveal;
            Controls.AddRange(new Control[]{top,side,head,scroll,foot});
            next=Ui.Btn("+  新测试",()=>TrySwitch(file,scenario),S(13),true);
            review=Ui.Btn("验收记录",()=>Inspect(false),S(13));
            snapshot=Ui.Btn("核对当前值",()=>Inspect(true),S(13));
            reload=Ui.Btn("重新加载模板",Reload,S(13));
            open=Ui.Btn("打开模板目录",()=>OpenFolder(dir),S(13));
            restore=Ui.Btn("恢复出厂副本",Restore,S(13));
            top.Controls.AddRange(new Control[]{next,review});
            side.Controls.AddRange(new Control[]{navList,reload,open,restore});
            foot.Controls.Add(snapshot);
            sceneBox.DropDownStyle=ComboBoxStyle.DropDownList;
            sceneBox.FlatStyle=FlatStyle.Flat;
            sceneBox.Items.AddRange(scenes);
            sceneBox.SelectedIndexChanged+=delegate{if(!quiet&&ready)TrySwitch(file,sceneBox.SelectedIndex);};
            head.Controls.Add(sceneBox);
            LoadNav();
            top.Paint+=PaintTop;side.Paint+=PaintSide;head.Paint+=PaintHead;foot.Paint+=PaintFoot;
            Resize+=delegate{if(ready&&WindowState!=FormWindowState.Minimized)LayoutShell();};
            reflow.Tick+=delegate{reflow.Stop();RefreshSheet();};
            delay.Tick+=delegate{delay.Stop();if(delayedSave!=null)delayedSave();};
            FormClosing+=delegate(object sender,FormClosingEventArgs ev){
                if(!CanDiscard())ev.Cancel=true;
            };
            KeyDown+=delegate(object sender,KeyEventArgs e){
                if(e.KeyCode==Keys.F5){e.SuppressKeyPress=true;Reload();}
                if(e.Control&&e.KeyCode==Keys.N){e.SuppressKeyPress=true;TrySwitch(file,scenario);}
                if(e.Control&&e.KeyCode==Keys.S){e.SuppressKeyPress=true;Save();}
            };
            ready=true;
            LayoutShell();
            int index=Array.IndexOf(sceneKeys,scene);
            if(!navs.Any(n=>(string)n.Tag==template))template="purchase";
            if(!TrySwitch(template,Math.Max(0,index))){
                string fresh=Path.Combine(Program.Root,"restore",Guid.NewGuid().ToString("N"));
                Program.Seed(fresh);
                LoadTemplate("purchase",0,Path.Combine(fresh,"templates","purchase.json"),true);
                Status("模板有误，暂用出厂副本。修正后请重新加载。",true);
            }
        }
        void LoadNav(){
            foreach(var old in navs)old.Dispose();
            navs.Clear();
            var names=Directory.GetFiles(dir,"*.json").Select(x=>Path.GetFileNameWithoutExtension(x)).OrderBy(x=>x);
            foreach(string k in builtins.Concat(names).Distinct(StringComparer.OrdinalIgnoreCase)){
                string key=k;
                string name=k;
                try{name=Engine.Load(Path.Combine(dir,k+".json")).name;}catch(Exception){name=k+"  !";}
                var n=new Nav{Text=name,Tag=key,D=dpi,Index=navs.Count,Active=k==file};
                n.Click+=delegate{if(file!=key)TrySwitch(key,0);};
                navList.Controls.Add(n);navs.Add(n);
            }
            LayoutNav();
        }
        void LayoutNav(){
            navList.AutoScrollPosition=Point.Empty;
            int w=navList.ClientSize.Width-S(5);
            for(int i=0;i<navs.Count;i++)navs[i].SetBounds(0,i*S(49),Math.Max(10,w),S(43));
        }
        void LayoutShell(){
            int w=ClientSize.Width,h=ClientSize.Height,a=S(188),b=S(64),c=S(89),z=S(72);
            top.SetBounds(0,0,w,b);
            next.SetBounds(w-S(128),S(15),S(104),S(34));
            review.SetBounds(w-S(244),S(15),S(104),S(34));
            side.SetBounds(0,b,a,h-b);
            navList.SetBounds(S(13),S(52),a-S(22),Math.Max(S(55),side.Height-S(258)));
            LayoutNav();
            int k=side.Height-S(151);
            foreach(var item in new[]{reload,open,restore}){
                item.SetBounds(S(16),k,a-S(32),S(35));k+=S(44);
            }
            head.SetBounds(a+S(24),b,w-a-S(24),c);
            sceneBox.SetBounds(head.Width-S(220),S(29),S(195),S(32));
            foot.SetBounds(a,h-z,w-a,z);
            snapshot.SetBounds(foot.Width-S(142),S(18),S(117),S(36));
            scroll.SetBounds(a+S(24),b+c,w-a-S(46),h-z-b-c);
            int newWidth=scroll.Width;
            if(newWidth!=lastWidth&&current!=null){reflow.Stop();reflow.Start();}
            lastWidth=newWidth;
            top.Invalidate();side.Invalidate();head.Invalidate();foot.Invalidate();
        }
        void PaintTop(object o,PaintEventArgs e){
            var g=e.Graphics;
            Ui.Box(g,new Rectangle(S(23),S(15),S(34),S(34)),Ui.Teal,Ui.Teal,S(8));
            foreach(var r in new[]{new Rectangle(30,23,20,4),new Rectangle(30,30,5,12),new Rectangle(38,30,12,4),new Rectangle(38,38,12,4)})
                g.FillRectangle(Brushes.White,S(r.X),S(r.Y),S(r.Width),S(r.Height));
            Ui.Text(g,"FormLab",new Rectangle(S(68),0,S(115),top.Height),Color.White,S(21),true);
            Ui.Text(g,"桌面自动化测试台",new Rectangle(S(211),0,S(220),top.Height),Color.White,S(15),true);
            Ui.Text(g,"●   本地账本",new Rectangle(top.Width-S(369),0,S(112),top.Height),Ui.C("#82E6D0"),S(12),true);
        }
        void PaintSide(object o,PaintEventArgs e){
            Ui.Text(e.Graphics,"业务模板",new Rectangle(S(26),S(18),S(120),S(24)),Ui.Muted,S(12),true);
            Ui.Text(e.Graphics,"模板管理",new Rectangle(S(26),side.Height-S(190),S(130),S(24)),Ui.Muted,S(12),true);
        }
        void PaintHead(object o,PaintEventArgs e){
            if(current==null)return;
            var g=e.Graphics;
            Ui.Text(g,current.name,new Rectangle(0,S(10),head.Width-S(334),S(40)),Ui.Ink,S(23),true);
            Ui.Text(g,"模板 v"+current.version+"     /     测试编号  "+runId,new Rectangle(S(2),S(50),head.Width-S(330),S(22)),Ui.Muted,S(12));
            Ui.Text(g,"测试场景",new Rectangle(head.Width-S(302),S(26),S(73),S(30)),Ui.Muted,S(13),true);
        }
        void PaintFoot(object o,PaintEventArgs e){
            int w=foot.Width-S(188);
            Ui.Text(e.Graphics,info,new Rectangle(S(24),S(9),w,S(25)),showError?Ui.Red:Ui.Ink,S(14),true);
            string stats=String.Format("已保存 {0} 笔     ·     {1} 行明细     ·     {2}",saveCount,current==null?0:current.rows.Count,dirty?"有未保存输入":"本轮记录独立保存");
            Ui.Text(e.Graphics,stats,new Rectangle(S(24),S(36),w,S(24)),Ui.Muted,S(12));
        }
        void Reveal(Rectangle target){
            var off=scroll.AutoScrollPosition;
            int x=-off.X,y=-off.Y;
            if(target.Bottom>y+scroll.ClientSize.Height)y=target.Bottom-scroll.ClientSize.Height+S(12);
            if(target.Top<y)y=Math.Max(0,target.Top-S(12));
            if(target.Right>x+scroll.ClientSize.Width)x=target.Right-scroll.ClientSize.Width+S(12);
            if(target.Left<x)x=Math.Max(0,target.Left-S(12));
            scroll.AutoScrollPosition=new Point(x,y);
        }
        void Status(string s,bool error=false){info=s;showError=error;foot.Invalidate();}
        void OpenFolder(string path){Process.Start(new ProcessStartInfo(path){UseShellExecute=true});}
        void Restore(){
            string copy=Path.Combine(Program.Root,"restore",DateTime.Now.ToString("yyyyMMdd-HHmmss-fff"));
            Program.Seed(copy);OpenFolder(copy);Status("出厂模板已另存。原模板保持不变。");
        }
        void Reload(){if(TrySwitch(file,scenario))LoadNav();}
        bool CanDiscard(){
            if(pending){Status("正在等待回执，请稍后再试。",true);return false;}
            return !dirty||MessageBox.Show(this,"当前输入尚未保存。放弃本次输入吗？","FormLab",MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)==DialogResult.Yes;
        }
        void ResetScene(int i){quiet=true;sceneBox.SelectedIndex=i;quiet=false;}
        bool TrySwitch(string key,int index){
            try{
                if(CanDiscard()){LoadTemplate(key,index,Path.Combine(dir,key+".json"));return true;}
            }catch(Exception ex){Program.Error(ex);}
            ResetScene(scenario);
            return false;
        }
        void LoadTemplate(string key,int index,string path,bool fallback=false){
            Template t=Engine.Load(path);
            string caseFile=Path.Combine(fallback?Directory.GetParent(Path.GetDirectoryName(path)).FullName:Program.Root,"cases",key+".json");
            string expected="";
            if(File.Exists(caseFile)){
                try{
                    var values=Ledger.Parse(File.ReadAllText(caseFile,Encoding.UTF8));
                    if(values==null)throw new InvalidDataException("预期值应为键值对象");
                    expected=Ledger.Json(values);
                }catch(Exception ex){throw new InvalidDataException(key+".json 用例错误 · "+ex.Message);}
            }
            var editable=t.fields.Concat(t.columns).Where(f=>!f.readOnly&&!f.disabled&&!f.hidden&&f.id!=t.key).ToList();
            if(index==2){
                t.fields.Reverse();t.rows.Reverse();
                if(t.columns.Count>=2){int n=t.columns.Count;var last=t.columns[n-1];t.columns[n-1]=t.columns[n-2];t.columns[n-2]=last;}
            }
            if(index==3){
                t.button="确认提交";
                if(editable.Count>0)editable[0].label="新"+editable[0].label;
            }
            if(index==4 && editable.Count>0)editable[0].hidden=true;
            if(index==5)Engine.Protect(t);
            string id=db.Start(t,scenes[index],expected);
            current=t;runId=id;scenario=index;file=key;ResetScene(index);
            Text="FormLab · "+t.name+" — 桌面自动化测试台";
            dirty=false;saveCount=0;rowSerial=t.rows.Count;
            draft.Clear();foreach(var p in Engine.Initial(t))draft[p.Key]=p.Value;
            foreach(var n in navs){n.Active=(string)n.Tag==file;n.Invalidate();}
            reflow.Stop();
            DrawSheet();
            head.Invalidate();
            Status(index==4?"缺少目标控件。检查自动化是否会停止保存。":index==5?"保护字段已启用。检查只读与禁用值。":"待录入   ·   可手动填写或使用 BeeBridge 自动填写");
        }
        protected override void Dispose(bool disposing){
            if(disposing){delay.Dispose();reflow.Dispose();}
            base.Dispose(disposing);
        }
    }
}
