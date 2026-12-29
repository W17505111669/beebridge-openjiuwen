using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Text;
using System.Windows.Forms;

namespace FormLab {
    internal sealed class LabSession {
        internal static readonly string[] Keys={"windows","tabs","dialogs","grid"};
        internal static readonly string[] Titles={"多窗口发运","合同建档","付款审批","仓库盘点"};
        readonly Ledger db;
        readonly string flow,tag;
        public string RunId {get;private set;}
        public int SaveCount {get;private set;}
        public LabSession(Ledger db,string flow,string tag){
            this.db=db;this.tag=tag;this.flow=flow;
            var idx=Array.IndexOf(Keys,flow);
            if(idx<0)throw new ArgumentException("无法识别的场景 "+flow);
            var path=Path.Combine(Program.Root,"flows",flow+".json");
            var values=Ledger.Parse(File.ReadAllText(path,new UTF8Encoding(false,true)));
            if(values==null || values.Count==0)throw new InvalidDataException("请检查验收文件 "+path);
            var model=new Template{id=flow,name=Titles[idx],version="3.0",button="保存"};
            RunId=db.Start(model,"流程 · "+Titles[idx],Ledger.Json(values));
            Log("开始测试",new Dictionary<string,string>{{"flow",flow},{"tag",tag}});
        }
        public string Title(string caption){return "FormLab Pro · "+caption+(String.IsNullOrWhiteSpace(tag)?"":" ["+tag+"]");}
        public void Log(string action,Dictionary<string,string> state) {
            db.Query("INSERT INTO flow_events VALUES(?,?,?,?)",RunId,Ledger.Stamp,action,Ledger.Json(state??new Dictionary<string,string>()));
        }
        public void Reject(string reason,Dictionary<string,string> values) {
            db.Attempt(RunId,"拒绝",reason,values);
            Log("拒绝 · "+reason,values);
        }
        public bool Save(string businessId,Dictionary<string,string> values){
            if(String.IsNullOrWhiteSpace(businessId)){Reject("缺少单号",values);return false;}
            bool ok=db.Post(RunId,businessId.Trim(),values,values);
            if(ok)SaveCount++;
            Log(ok?"保存完成":"重复拦截",values);
            return ok;
        }
        public void Review(){ShowReview(db,RunId);}
        public LabSession Peer(){return new LabSession(db,flow,tag);}
        public static void ShowReview(Ledger db,string id){
            using(var g=Graphics.FromHwnd(IntPtr.Zero))
            using(var dlg=new Review(db,id,Program.Root,g.DpiX/96f))dlg.ShowDialog();
        }
        public static Form Open(Ledger db,string flow,string tag,string template="purchase",string scene="base"){
            if(flow=="home")return new Hub(db);
            if(flow=="classic")return new MainWindow(db,template,scene);
            if(!Keys.Contains(flow))throw new ArgumentException("未知场景 "+flow);
            string name="FormLab."+Char.ToUpperInvariant(flow[0])+flow.Substring(1)+"Flow";
            var type=typeof(Program).Assembly.GetType(name,true);
            var lab=new LabSession(db,flow,tag);
            var window=(Form)Activator.CreateInstance(type,lab);
            window.Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            window.FormClosed+=delegate{lab.Log("结束窗口",null);};
            return window;
        }
    }
}
