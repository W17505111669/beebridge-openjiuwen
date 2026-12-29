using System;
using System.Collections.Generic;
using System.Drawing;
using System.Windows.Forms;

namespace FormLab {
    internal sealed class DialogsFlow : Form {
        readonly LabSession lab;
        readonly Page entry;
        readonly float scale;
        string reviewer = "", comment = "";

        // Each page owns a separate Sheet. Native IDs are scoped to that page.
        sealed class Page {
            public readonly Sheet Board;
            public readonly Template Fields = new Template();
            readonly IntPtr notice;
            readonly Form host;
            readonly int width,height;
            bool busy;

            Rectangle R(int x,int y,int w,int h) {
                return new Rectangle(Board.S(x), Board.S(y), Board.S(w), Board.S(h));
            }
            public Page(Form owner,float scale,string title,string caption,int step,int w,int h,string hint) {
                host=owner;
                width=w;
                height=h;
                host.Text=title;
                host.AutoScaleMode=AutoScaleMode.None;
                host.FormBorderStyle=FormBorderStyle.FixedDialog;
                host.MaximizeBox=false;
                host.MinimizeBox=step==1;
                host.ShowInTaskbar=step==1;
                host.StartPosition=step==1?FormStartPosition.CenterScreen:FormStartPosition.CenterParent;
                Board=new Sheet(scale){Dock=DockStyle.Fill};
                host.ClientSize=new Size(Board.S(w),Board.S(h));
                host.Controls.Add(Board);
                Board.Layers.Add(g=>{
                    Ui.Box(g,R(16,16,w-32,h-32),Color.White,Ui.Stroke,Board.S(12));
                    Ui.Text(g,caption,R(40,28,w-228,38),Ui.Navy,Board.S(21),true);
                    Ui.Box(g,R(w-150,32,110,28),Ui.Mint,Ui.Mint,Board.S(12));
                    Ui.Text(g,"步骤   0"+step+" / 03",R(w-150,32,110,28),Ui.Teal,Board.S(13),true,true);
                    Ui.Text(g,hint,R(40,68,w-80,24),Ui.Muted,Board.S(13));
                    Ui.Box(g,R(40,h-115,w-80,1),Ui.Stroke,Ui.Stroke,1);
                });
                notice=Board.Add("STATIC","",950,R(40,h-107,w-80,25),0x4280);
                host.Shown+=delegate{Win.SetFocus(Board.Tabs[0]);};
            }
            public void Status(string text) {Win.SendMessage(notice,12,IntPtr.Zero,text);}
            public void Input(string key,string label,int y,string value="") {
                var f=new Field{id=key,label=label,type="text",required=true};
                if(key=="amount"){f.type="money";f.min="0.01";}
                Fields.fields.Add(f);
                Board.LabelFor(label,R(40,y+3,116,28));
                Board.Input(f,key,value,R(158,y,width-198,36));
            }
            public void Summary(Dictionary<string,string> values,Template fields,int y) {
                foreach(var f in fields.fields) {
                    Board.LabelFor(f.label,R(40,y,116,27),true);
                    Board.LabelFor(values[f.id],R(158,y,width-198,27));
                    y+=30;
                }
            }
            public void Button(string label,int id,int offset,Action action) {
                Board.ButtonAt(label,id,R(width-158-offset,height-70,118,36),delegate {
                    // Direct BM_CLICK messages may still arrive on descendants of a disabled owner.
                    if(busy||host.IsDisposed||!host.Visible||!Win.IsWindowEnabled(host.Handle))return;
                    busy=true;
                    try{action();}finally{busy=false;}
                });
            }
        }

        public DialogsFlow(LabSession lab) {
            this.lab=lab;
            using(var g=Graphics.FromHwnd(IntPtr.Zero))
                scale=Math.Min(g.DpiX/96f,Math.Min((Screen.PrimaryScreen.WorkingArea.Height-72)/460f,
                    (Screen.PrimaryScreen.WorkingArea.Width-32)/704f));
            entry=new Page(this,scale,lab.Title("付款申请"),"付款申请",1,704,460,
                "请填写全部信息。付款金额须大于零，最多保留两位小数。");
            entry.Input("paymentNo","付款单号",112);
            entry.Input("payee","收款单位",168);
            entry.Input("amount","付款金额（元）",224);
            entry.Input("purpose","付款用途",280);
            entry.Button("查看记录",901,130,()=>lab.Review());
            entry.Button("提交复核",900,0,Submit);
            entry.Status("待提交   ·   终审通过后才会保存到本地账本");
            entry.Board.Changed=key=>{
                reviewer=comment="";
                entry.Status("正在录入   ·   修改后需重新复核");
            };
            Shown+=delegate{lab.Log("打开付款申请",entry.Board.Values());};
        }

        Dictionary<string,string> ValidatePage(Page page) {
            var raw=page.Board.Values();
            var errors=Engine.Validate(page.Fields,raw);
            if(errors.Count>0){
                int begin=errors[0].IndexOf('（');
                page.Status("校验失败   ·   "+(begin<0?errors[0]:errors[0].Substring(begin)));
                lab.Reject(errors[0],raw);
                return null;
            }
            return Engine.Normalize(page.Fields,raw);
        }

        void Submit() {
            var payment=ValidatePage(entry);
            if(payment==null)return;
            lab.Log("提交付款申请",payment);
            using(var review=new Form()){
                var page=new Page(review,scale,lab.Title("付款复核"),"付款复核",2,642,460,
                    "付款申请窗口已锁定。请核对下列信息，再填写复核人和意见。");
                page.Summary(payment,entry.Fields,103);
                page.Input("reviewer","复核人",235,reviewer);
                page.Input("comment","复核意见",289,comment);
                page.Status("待复核   ·   取消可保留当前草稿");
                page.Board.Changed=key=>page.Status("正在复核   ·   提交后仍需手动确认");
                page.Button("取消复核",901,130,()=>review.DialogResult=DialogResult.Cancel);
                page.Button("提交终审",900,0,delegate{
                    var check=ValidatePage(page);
                    if(check==null)return;
                    var all=new Dictionary<string,string>(payment);
                    foreach(var pair in check)all.Add(pair.Key,pair.Value);
                    lab.Log("提交付款复核",all);
                    var decision=Decide(all,page.Fields,review);
                    if(decision==DialogResult.Cancel){
                        page.Status("已返回复核   ·   草稿已保留，尚未保存");
                        return;
                    }
                    if(decision==DialogResult.No){
                        lab.Reject("终审驳回",all);
                        entry.Status("校验失败   ·   终审驳回，草稿已保留");
                    }else if(decision==DialogResult.Yes){
                        if(lab.Save(all["paymentNo"].Trim(),all))
                            entry.Status("已保存 #"+lab.SaveCount+"   ·   "+all["paymentNo"]+"   ·   终审通过");
                        else entry.Status("校验失败   ·   付款单号已存在，未重复写入");
                    }
                    review.DialogResult=decision;
                });
                review.FormClosing+=delegate{
                    var draft=page.Board.Values();
                    reviewer=draft["reviewer"];
                    comment=draft["comment"];
                };
                review.Shown+=delegate{lab.Log("打开付款复核",payment);};
                if(review.ShowDialog(this)==DialogResult.Cancel){
                    var state=new Dictionary<string,string>(payment){{"reviewer",reviewer},{"comment",comment}};
                    lab.Log("取消付款复核",state);
                    entry.Status("已取消复核   ·   草稿已保留，尚未保存");
                }
            }
        }

        DialogResult Decide(Dictionary<string,string> all,Template check,Form review) {
            using(var final=new Form()){
                var page=new Page(final,scale,lab.Title("付款终审"),"付款终审",3,592,430,
                    "申请与复核窗口已锁定。请核对全部内容后作出决定。");
                page.Summary(all,entry.Fields,110);
                page.Summary(all,check,230);
                page.Status("仅“确认通过”会保存记录。驳回后返回申请窗口。");
                page.Button("返回修改",901,130,()=>final.DialogResult=DialogResult.Cancel);
                page.Button("驳回申请",902,354,()=>final.DialogResult=DialogResult.No);
                page.Button("确认通过",900,0,()=>final.DialogResult=DialogResult.Yes);
                final.Shown+=delegate{lab.Log("打开付款终审",all);};
                var decision=final.ShowDialog(review);
                lab.Log(decision==DialogResult.Yes?"终审通过":
                    decision==DialogResult.No?"终审驳回":"取消付款终审",all);
                return decision;
            }
        }
    }
}
