using System;
using System.Drawing;
using System.Globalization;
using System.Linq;
using System.Collections.Generic;
using System.Windows.Forms;

namespace FormLab {
    internal sealed partial class MainWindow {
        string shown;
        Rectangle summary;
        bool updating;
        IEnumerable<Field> VisibleFields(List<Field> fields){return fields.Where(f=>Engine.Visible(f,draft));}
        string Signature(){
            return String.Join(",",VisibleFields(current.fields).Select(f=>f.id))+"|"+String.Join(",",VisibleFields(current.columns).Select(f=>f.id));
        }
        void Collect(){foreach(var pair in board.Values())draft[pair.Key]=pair.Value;}
        void RefreshSheet(){
            if(current==null||board.Building)return;
            Collect();
            Point p=scroll.AutoScrollPosition;
            DrawSheet();
            scroll.AutoScrollPosition=new Point(-p.X,-p.Y);
        }
        void OnChanged(string key){
            if(updating||board.Building||current==null)return;
            dirty=true;
            if(!pending)Status("正在录入   ·   保存前可核对当前值");
            if(!summary.IsEmpty)board.Invalidate(summary);
            if(!current.fields.Concat(current.columns).Any(f=>f.when==key))return;
            Collect();
            if(Signature()!=shown){reflow.Stop();reflow.Start();}
        }
        void DrawSheet(){
            updating=true;
            scroll.SuspendLayout();
            try{
                scroll.AutoScrollPosition=Point.Empty;
                board.ClearAll();
                shown=Signature();
                var fields=VisibleFields(current.fields).ToList();
                var cols=VisibleFields(current.columns).ToList();
                bool grid=scenario==1;
                int available=scroll.Width-SystemInformation.VerticalScrollBarWidth-S(3);
                int minGrid=S(76)+cols.Sum(f=>S(Math.Max(grid?114:176,f.width)));
                int w=Math.Max(Math.Max(S(720),available),minGrid);
                int y=0, pad=S(20);
                int inner=w-2*pad;
                summary=Rectangle.Empty;
                if(fields.Count>0){
                    int perLine=fields.Count==3?3:2;
                    int gap=S(16), span=(inner+gap)/perLine;
                    int h=S(59);
                    for(int i=0;i<fields.Count;i+=perLine)
                        h+=fields.Skip(i).Take(perLine).Any(f=>f.type=="memo")?S(77):S(48);
                    var box=new Rectangle(0,y,w,h);
                    Card(box,current.id=="employee"?"员工信息":"基本信息",fields.Count+" 个字段");
                    int line=y+S(50);
                    for(int i=0;i<fields.Count;i+=perLine){
                        bool large=fields.Skip(i).Take(perLine).Any(f=>f.type=="memo");
                        for(int j=0;j<perLine&&i+j<fields.Count;j++){
                            var f=fields[i+j];
                            int x=pad+j*span;
                            int label=Math.Max(S(68),Math.Min(span/2,S(16+f.label.Length*14)));
                            int height=f.type=="memo"?S(63):S(34);
                            int area=i+j==fields.Count-1&&j==0?inner:span-gap;
                            if(f.required)Caption("*",new Rectangle(x,line+S(1),S(10),S(32)),Ui.Red,13,true);
                            board.LabelFor(f.label,new Rectangle(x+S(11),line+S(4),label-S(11),S(26)));
                            var rect=new Rectangle(x+label+S(6),line,area-label-S(6),height);
                            board.Input(f,f.id,draft[f.id],rect);
                        }
                        line+=large?S(77):S(48);
                    }
                    y+=h+S(15);
                }
                if(cols.Count>0) {
                    int lineH=cols.Any(f=>f.type=="memo")?S(77):S(49);
                    int n=current.rows.Count,h=S(106)+lineH*n;
                    Card(new Rectangle(0,y,w,h),"明细表",n+" 行  /  "+cols.Count+" 列");
                    board.ButtonAt("+  添加行",901,new Rectangle(w-pad-S(182),y+S(12),S(86),S(32)),()=>ChangeRows(true));
                    board.ButtonAt("删除末行",902,new Rectangle(w-pad-S(88),y+S(12),S(88),S(32)),()=>ChangeRows(false));
                    var banner=new Rectangle(pad,y+S(54),inner,S(34));
                    board.Layers.Add(g=>Ui.Box(g,banner,Ui.Faint,Ui.Faint,S(5)));
                    Caption("#",new Rectangle(pad,banner.Y,S(37),banner.Height),Ui.Muted,13,true,true);
                    int x=pad+S(38);
                    int[] widths=cols.Select(f=>S(Math.Max(grid?114:176,f.width))).ToArray();
                    int grow=Math.Max(0,(inner-S(38)-widths.Sum())/cols.Count);
                    for(int j=0;j<cols.Count;j++){
                        int span=widths[j]+grow;
                        var f=cols[j];
                        string title=f.label+(f.readOnly?"  ·  只读":f.disabled?"  ·  禁用":f.required?"  *":"");
                        board.LabelFor(title,new Rectangle(x+S(7),banner.Y+S(4),span-S(13),S(26)),true);
                        x+=span;
                    }
                    for(int i=0;i<n;i++){
                        x=pad+S(38);
                        for(int j=0;j<cols.Count;j++){
                            int span=widths[j]+grow;
                            var f=cols[j];
                            Row row=current.rows[i];
                            int line=banner.Bottom+i*lineH;
                            if(j==0){
                                Caption((i+1).ToString("00"),new Rectangle(pad,line,S(37),lineH),Ui.Muted,12,true,true);
                                int bottom=line+lineH;
                                board.Layers.Add(g=>{using(var p=new Pen(Ui.Faint))g.DrawLine(p,pad,bottom,w-pad,bottom);});
                            }
                            int label=grid?0:Math.Min(span/2,S(34+f.label.Length*12));
                            string key=row.id+"."+f.id;
                            if(!grid)board.LabelFor((i+1)+"行"+f.label,new Rectangle(x+S(6),line+(lineH-S(24))/2,label-S(4),S(24)));
                            int height=f.type=="memo"?S(60):S(32);
                            board.Input(f,key,draft[key],new Rectangle(x+label+S(5),line+(lineH-height)/2,span-label-S(12),height));
                            x+=span;
                        }
                    }
                    y+=h+S(15);
                }
                int bh=S(68);
                var action=new Rectangle(0,y,w,bh);
                board.Layers.Add(g=>Ui.Box(g,action,Color.White,Ui.Stroke,S(9)));
                summary=new Rectangle(pad,y+S(12),inner-S(180),S(44));
                board.Layers.Add(g=>Ui.Text(g,Summary(),summary,Ui.Teal,S(15),true));
                board.ButtonAt(current.button,900,new Rectangle(w-pad-S(148),y+S(14),S(148),S(40)),Save);
                y+=bh+S(19);
                board.SetBounds(0,0,w,y);
                scroll.AutoScrollMinSize=new Size(w,y);
                board.Invalidate(true);
            }finally{
                board.Building=false;updating=false;scroll.ResumeLayout(true);
            }
        }
        void Card(Rectangle box,string title,string detail) {
            board.Layers.Add(g=>Ui.Box(g,box,Color.White,Ui.Stroke,S(9)));
            var marker=new Rectangle(S(20),box.Y+S(19),S(4),S(16));
            board.Layers.Add(g=>Ui.Box(g,marker,Ui.Teal,Ui.Teal,2));
            Caption(title,new Rectangle(S(33),box.Y+S(10),S(75),S(34)),Ui.Ink,16,true);
            Caption(detail,new Rectangle(S(114),box.Y+S(11),S(200),S(34)),Ui.Muted,12);
        }
        void Caption(string text,Rectangle rect,Color color,int size,bool bold=false,bool centered=false){
            board.Layers.Add(g=>Ui.Text(g,text,rect,color,S(size),bold,centered));
        }
        string Summary(){
            if(current==null)return "";
            if(current.id!="purchase"&&current.id!="expense")return "核对信息后保存至本地账本";
            decimal sum=0;
            var v=board.Values();
            try{
                foreach(var row in current.rows){
                    decimal price,qty=1;
                    string key=row.id+".",s;
                    if(!v.TryGetValue(key+(current.id=="purchase"?"price":"amount"),out s))return "核对信息后保存";
                    if(!Decimal.TryParse(s,NumberStyles.Number,CultureInfo.InvariantCulture,out price))continue;
                    if(current.id=="purchase"&&(!v.TryGetValue(key+"qty",out s)||!Decimal.TryParse(s,NumberStyles.Number,CultureInfo.InvariantCulture,out qty)))continue;
                    sum+=qty*price;
                }
            }catch(OverflowException){return "合计超出可显示范围";}
            return "金额合计     ¥  "+sum.ToString("N2",CultureInfo.InvariantCulture);
        }
        void ChangeRows(bool add){
            if(pending)return;
            Collect();
            if(add){
                string id;
                do{id="R"+(++rowSerial);}while(current.rows.Any(r=>r.id==id));
                var row=new Row{id=id};
                current.rows.Add(row);
                foreach(var f in current.columns)draft[id+"."+f.id]=f.value;
            }else{
                if(current.rows.Count==0)return;
                int n=current.rows.Count-1;
                var last=current.rows[n];
                if(current.columns.Any(f=>!String.IsNullOrEmpty(draft[last.id+"."+f.id])&&draft[last.id+"."+f.id]!=f.value)
                    &&MessageBox.Show(this,"删除末行 "+last.id+" 的草稿？已保存记录会保留。","FormLab",MessageBoxButtons.YesNo,MessageBoxIcon.Question)!=DialogResult.Yes)return;
                current.rows.RemoveAt(n);
                foreach(var f in current.columns)draft.Remove(last.id+"."+f.id);
            }
            dirty=true;DrawSheet();Status(add?"已添加一行":"已删除末行");
            if(add && board.Cells.Count>0)Reveal(board.Boxes[board.Cells.Last().Parts[0]]);
        }
        void Inspect(bool snapshot){
            if(pending){Status("请等待本次回执。");return;}
            Collect();
            if(snapshot)db.Query("INSERT INTO snapshots VALUES(?,?,?)",runId,Ledger.Stamp,Ledger.Json(Engine.Normalize(current,draft)));
            using(var dlg=new Review(db,runId,Program.Root,dpi)){
                if(snapshot)dlg.SelectSnapshot();
                dlg.ShowDialog(this);
            }
        }
        void Save(){
            if(board.Building)return;
            Collect();
            var raw=board.Values();
            if(pending){db.Attempt(runId,"延迟拦截","等待上一次回执",raw);Status("已拦截重复点击，仍在等待回执。");return;}
            if(shown!=Signature()){
                db.Attempt(runId,"校验失败","条件字段已变化",raw);
                RefreshSheet();Status("条件字段已变化，请检查后再保存。",true);return;
            }
            var errors=Engine.Validate(current,draft);
            if(current.columns.Count>0&&current.rows.Count==0)errors.Add("请至少添加一行明细");
            if(errors.Count>0){
                db.Attempt(runId,"校验失败",String.Join("；",errors),raw);
                Status("校验失败   ·   "+errors[0]+(errors.Count>1?"   （共 "+errors.Count+" 项）":""),true);
                return;
            }
            if(scenario==8){
                db.Attempt(runId,"拒绝","强制拒绝保存",raw);Status("已按场景拒绝保存，本次未写入。",true);return;
            }
            if(scenario==6 && MessageBox.Show(this,"确认保存当前单据和 "+current.rows.Count+" 行明细？","确认提交",MessageBoxButtons.OKCancel,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)!=DialogResult.OK){
                db.Attempt(runId,"取消","取消二次确认",raw);Status("已取消。记录未写入。");return;
            }
            var normalized=Engine.Normalize(current,draft);
            string business=current.key==""?runId:normalized[current.key].Trim();
            int lines=current.rows.Count;
            Action write=delegate{
                try{
                    if(db.Post(runId,business,raw,normalized)){
                        saveCount++;
                        dirty=Engine.Diff(raw,board.Values()).Count>0;
                        Status("已保存  #"+saveCount+"    "+business+"    ·    "+lines+" 行明细");
                    }else Status("同一单号已保存，重复写入已拦截。",true);
                }catch(Exception ex){Status("保存失败   ·   "+ex.Message,true);}
                finally{pending=false;delayedSave=null;}
            };
            if(scenario==7){
                pending=true;delayedSave=write;delay.Start();Status("提交中   ·   2 秒后返回保存结果");
            }else write();
        }
    }
}
