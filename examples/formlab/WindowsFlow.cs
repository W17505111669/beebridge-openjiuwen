using System;
using System.Collections.Generic;
using System.Drawing;
using System.Windows.Forms;

namespace FormLab {
    internal abstract class Desk:Form {
        protected readonly LabSession lab;
        protected readonly Sheet body;
        protected IntPtr receipt;
        protected int S(int x){return body.S(x);}
        protected Rectangle R(int x,int y,int w,int h){return new Rectangle(S(x),S(y),S(w),S(h));}
        protected Desk(LabSession session,string caption,string heading,string sub,int height) {
            lab=session;
            AutoScaleMode=AutoScaleMode.None;
            using(var g=Graphics.FromHwnd(IntPtr.Zero))body=new Sheet(g.DpiX/96f);
            body.Dock=DockStyle.Fill;body.Building=true;
            Controls.Add(body);
            Text=lab.Title(caption);
            FormBorderStyle=FormBorderStyle.FixedSingle;
            StartPosition=FormStartPosition.CenterScreen;
            ClientSize=new Size(S(760),S(height));
            MaximizeBox=false;
            body.Layers.Add(g=>{
                using(var b=new SolidBrush(Ui.Navy))g.FillRectangle(b,R(0,0,760,86));
                Ui.Text(g,heading,R(28,9,475,38),Color.White,S(21),true);
                Ui.Text(g,sub,R(28,46,605,26),Ui.C("#BCD5E4"),S(13));
                Ui.Text(g,"轮次  "+lab.RunId,R(530,13,208,25),Ui.C("#92E9D9"),S(12),true);
                Ui.Box(g,R(22,104,716,height-194),Color.White,Ui.Stroke,S(10));
            });
        }
        protected Cell FieldAt(string key,string caption,int y,bool frozen=false){
            var def=new Field{id=key,type="text",label=caption,readOnly=frozen};
            body.LabelFor(caption,R(48,y+4,102,28));
            body.Input(def,key,"",R(158,y,449,36));
            if(frozen)body.Layers.Add(g=>Ui.Text(g,"只读",R(625,y,78,36),Ui.Muted,S(12)));
            return body.Cells[body.Cells.Count-1];
        }
        protected void Footer(int y,string label,Action action,string other,Action second){
            receipt=body.Add("STATIC","等待录入",950,R(24,y+1,449,39),0x200|0x80);
            body.ButtonAt(other,903,R(481,y,114,40),second);
            body.ButtonAt(label,900,R(606,y,132,40),action);
            body.Building=false;
        }
        protected void Tell(string text){Win.SendMessage(receipt,12,IntPtr.Zero,text);}
    }

    internal sealed class WindowsFlow:Desk {
        readonly string code;
        readonly Cell carrier,tracking;
        CarrierDock picker;
        WindowsFlow peer;
        public WindowsFlow(LabSession session):this(session,"A"){}
        WindowsFlow(LabSession session,string code):base(session,"发运单 "+code,"调拨发运   /   单据 "+code,"一个发运单对应一个承运登记窗。登记承运信息后，回到本单保存。",574) {
            this.code=code;
            FieldAt("number","发运单号",128);
            FieldAt("customer","收货人",181);
            FieldAt("city","收货地",234);
            body.Layers.Add(g=>{
                using(var p=new Pen(Ui.Stroke))g.DrawLine(p,S(46),S(285),S(711),S(285));
                Ui.Text(g,"承运信息",R(48,296,160,37),Ui.Ink,S(15),true);
            });
            carrier=FieldAt("carrier","承运商",349,true);
            tracking=FieldAt("tracking","运单号",401,true);
            body.ButtonAt("登记承运商",901,R(480,298,127,36),Pick);
            if(code=="A")body.ButtonAt("打开并行单",902,R(329,298,139,36),OpenPeer);
            Footer(507,"保存发运单",SaveOrder,"验收记录",lab.Review);
        }
        void OpenPeer(){
            if(peer==null||peer.IsDisposed){
                peer=new WindowsFlow(lab.Peer(),"B");peer.Show(this);
                peer.Location=new Point(Left+S(48),Top+S(48));
            }else peer.Activate();
            lab.Log("打开并行单",new Dictionary<string,string>{{"peer",peer.lab.RunId}});
        }
        void Pick(){
            if(picker!=null&&!picker.IsDisposed){picker.Activate();return;}
            picker=new CarrierDock(lab,code,carrier.Read(),tracking.Read(),delegate(string c,string t){
                carrier.Set(c);tracking.Set(t);Tell("承运信息已带回，等待保存");lab.Log("带回 "+code,body.Values());
            });
            picker.Show(this);
            picker.Location=new Point(Math.Max(0,Math.Min(Left+S(350),Screen.FromControl(this).WorkingArea.Right-picker.Width)),Top+S(56));
            lab.Log("打开承运登记 "+code,body.Values());
        }
        void SaveOrder(){
            var data=body.Values();
            if(picker!=null&&!picker.IsDisposed){Tell("校验失败，登记窗口仍在编辑");lab.Reject("承运登记未结束",data);return;}
            foreach(var c in body.Cells)if(String.IsNullOrWhiteSpace(data[c.Key])){
                Tell("校验失败，请补充"+c.Def.label);lab.Reject(c.Def.label+"为空",data);return;
            }
            bool ok=lab.Save(data["number"],data);
            Tell(ok?"已保存 #"+lab.SaveCount+"   "+data["number"]:"重复写入已拦截");
        }
    }
    internal sealed class CarrierDock:Desk {
        public CarrierDock(LabSession lab,string code,string name,string number,Action<string,string> send)
            :base(lab,"承运登记 "+code,"承运登记   /   单据 "+code,"本窗口为非模态。应用后只更新对应发运单，仍需回到发运单保存。",332) {
            FieldAt("carrier","承运商",130).Set(name);
            FieldAt("tracking","运单号",185).Set(number);
            bool returned=false;
            body.ButtonAt("取消登记",901,R(342,265,125,40),Close);
            Footer(265,"应用承运商",delegate{
                var data=body.Values();
                if(String.IsNullOrWhiteSpace(data["carrier"])||String.IsNullOrWhiteSpace(data["tracking"])){
                    Tell("校验失败，缺少承运信息");lab.Log("登记内容不全",data);return;
                }
                lab.Log("应用登记 "+code,data);
                returned=true;send(data["carrier"],data["tracking"]);Close();
            },"验收记录",lab.Review);
            Win.MoveWindow(receipt,S(24),S(266),S(308),S(39),true);
            FormClosing+=delegate{if(!returned)lab.Log("取消登记 "+code,body.Values());};
        }
    }
}
