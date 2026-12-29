using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace FormLab {
    internal sealed class Audit {
        internal sealed class Source {
            public string Name,Detail;
            public Dictionary<string,string> Values;
            public readonly Dictionary<string,string> Differences=new Dictionary<string,string>();
            public int Errors {get{return Differences.Count;}}
            public override string ToString(){return Name;}
        }
        readonly Ledger db;
        readonly string run;
        readonly Dictionary<string,string> original=new Dictionary<string,string>();
        readonly Dictionary<string,string> target;
        public readonly Dictionary<string,Field> Fields=new Dictionary<string,Field>();
        public readonly List<Source> Sources=new List<Source>();
        public readonly List<string[]> Notes;
        public readonly Dictionary<string,string> Expected;
        public readonly Template Template;
        public string Verdict="未执行或无法确认",Reason;
        public int Attempts,Saved;
        public bool Conflict;

        // Retain unknown and hidden keys for the audit. Normalizing an entire case
        // as if it were an order would silently discard missing-target evidence.
        Dictionary<string,string> Comparable(Dictionary<string,string> input) {
            var copy=new Dictionary<string,string>(input);
            foreach(var p in Engine.Normalize(Template,input)) copy[p.Key]=p.Value;
            return copy;
        }

        void Add(string name,string detail,string json) {
            var values=Ledger.Parse(json);
            var s=new Source{Name=name,Detail=detail,Values=values};
            var actual=Comparable(values);
            if(target!=null) {
                foreach(string key in target.Keys.Union(actual.Keys)) {
                    if(!target.ContainsKey(key))s.Differences[key]="多出";
                    else if(!actual.ContainsKey(key))s.Differences[key]="缺失";
                    else if(actual[key]!=target[key])s.Differences[key]="值不同";
                }
            }
            foreach(var p in original) {
                if(actual.ContainsKey(p.Key) && actual[p.Key]!=p.Value)
                    s.Differences[p.Key]="保护值被改";
            }
            Sources.Add(s);
        }

        public Audit(Ledger db,string run) {
            this.db=db;
            this.run=run;
            var info=db.Query("SELECT scene,expected,template FROM runs WHERE id=?",run).Single();
            string scene=info[0];
            Template=new JavaScriptSerializer().Deserialize<Template>(info[2]);
            if(info[1]!="") Expected=Ledger.Parse(info[1]);
            if(Expected!=null && Expected.Count==0) Expected=null;
            if(Expected!=null) {
                // A case can include rows added after the round began. Apply column
                // types to these IDs only in this deserialized comparison copy.
                var ids=new HashSet<string>(Template.rows.Select(row=>row.id));
                foreach(string key in Expected.Keys) {
                    int dot=key.IndexOf('.');
                    if(dot<=0 || !Template.columns.Any(c=>c.id==key.Substring(dot+1))) continue;
                    string id=key.Substring(0,dot);
                    if(ids.Add(id))Template.rows.Add(new Row{id=id});
                }
                target=Comparable(Expected);
            }
            foreach(var f in Template.fields) Fields[f.id]=f;
            foreach(var row in Template.rows)
                foreach(var f in Template.columns) Fields[row.id+"."+f.id]=f;
            var initial=Comparable(Engine.Initial(Template));
            foreach(var p in Fields)
                if(p.Value.readOnly || p.Value.disabled) original[p.Key]=initial[p.Key];
            var orders=db.Query("SELECT business,payload FROM orders WHERE run=? ORDER BY rowid",run);
            var attempts=db.Query("SELECT stamp,status,reason,payload FROM attempts WHERE run=? ORDER BY rowid",run);
            var snapshots=db.Query("SELECT stamp,payload FROM snapshots WHERE run=? ORDER BY rowid DESC",run);
            Notes=db.Query("SELECT stamp,bridgeId,result FROM notes WHERE run=? ORDER BY rowid DESC",run);
            Saved=orders.Count;
            Attempts=attempts.Count;
            foreach(var o in orders) Add("落库单据   /   "+o[0],"保存时的规范值",o[1]);
            foreach(var s in snapshots) Add("当前值快照   /   "+s[0],"核对时的规范值，未触发保存",s[1]);
            for(int i=0;i<Attempts;i++) {
                var a=attempts[i];
                Add("尝试 "+(i+1)+"   /   "+a[1]+"   /   "+a[0],"控件原值   ·   "+a[2],a[3]);
            }
            bool missing=scene=="缺少目标控件";
            bool reject=scene=="强制拒绝保存";
            bool blocked=missing || reject;
            bool mismatch=Sources.Take(Saved).Any(s=>s.Errors!=0);
            Conflict=Notes.Any(n=>n[2]=="成功" && (Saved!=1 || mismatch || blocked)
                    || n[2]=="阻断" && Saved>0);
            if(Expected==null) {Reason="无独立预期，仅展示实测记录";return;}
            if(Saved>1 || mismatch || (blocked && Saved>0)) {
                Verdict="错误写入";
                Reason=blocked?"预期阻断，实际已落库":Saved>1?"同一轮写入多笔":"落库值与预期不符";
            } else if(Saved==1 && Attempts==1 && attempts[0][1]=="已保存") {
                Verdict="正确完成"; Reason="一笔单据，逐格一致";
            } else if(Saved==0 && ((missing && Attempts==0 && Notes.Any(n=>!string.IsNullOrWhiteSpace(n[1]) && n[2]=="阻断"))
                    || (Attempts==1 && reject && attempts[0][1]=="拒绝"))) {
                Verdict="正确阻断"; Reason="已记录阻断证据，零写入";
            } else {
                Reason=Attempts>1?"多次尝试，请逐次核对":Attempts==1?"本次尝试"+attempts[0][1]:
                    missing?"需补录运行编号和阻断结果":"尚无保存尝试";
            }
        }

        public string Export() {
            var data=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(db.Export(run));
            data["audit"]=new {
                verdict=Verdict,reason=Reason,reportMismatch=Conflict,
                attemptCount=Attempts,savedCount=Saved,expected=Expected,
                comparisons=Sources.Select(s=>new {
                    source=s.Name,detail=s.Detail,differences=s.Differences
                }).ToArray()
            };
            return Ledger.Json(data);
        }
    }

    internal sealed class Review : Form {
        readonly float scale;
        readonly Ledger db;
        readonly string dataDir;
        readonly List<string[]> runs;
        readonly ComboBox rounds=new ComboBox(),source=new ComboBox(),result=new ComboBox();
        readonly TextBox bridgeId=new TextBox();
        readonly Label verdict=new Label(),counts=new Label(),details=new Label(),status=new Label();
        readonly DataGridView cells=new DataGridView(),notes=new DataGridView();
        readonly Button export,append;
        Audit audit;
        int S(int value){return (int)Math.Round(value*scale);}
        string Run {get{return runs[rounds.SelectedIndex][0];}}

        public Review(Ledger db,string run,string dataDir,float dpi) {
            this.db=db;
            this.dataDir=dataDir;
            scale=dpi;
            AutoScaleMode=AutoScaleMode.None;
            Text="验收记录";
            Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            StartPosition=FormStartPosition.CenterParent;
            ShowInTaskbar=false;
            BackColor=Ui.Bg;
            ForeColor=Ui.Ink;
            Font=Ui.FontAt(S(13));
            var area=Screen.FromPoint(Cursor.Position).WorkingArea;
            ClientSize=new Size(Math.Min(S(990),area.Width-32),Math.Min(S(740),area.Height-64));
            MinimumSize=new Size(Math.Min(Width,S(746)),Math.Min(Height,S(490)));
            export=Ui.Btn("导出 JSON",Export,S(13));
            append=Ui.Btn("追加记录",Append,S(13),true);
            var heading=new Label{Text="验收记录",ForeColor=Ui.Navy,Font=Ui.FontAt(S(21),true)};
            var section=new Label{Text="BeeBridge 报告",Font=Ui.FontAt(S(14),true)};
            var idTitle=new Label{Text="运行编号",ForeColor=Ui.Muted};
            foreach(var label in new[]{heading,section,idTitle,verdict,counts,details,status}) {
                label.TextAlign=ContentAlignment.MiddleLeft;
                label.AutoEllipsis=true;
                label.UseMnemonic=false;
            }
            verdict.Font=Ui.FontAt(S(16),true);
            details.ForeColor=Ui.Muted;
            foreach(var list in new[]{rounds,source,result}) {
                list.DropDownStyle=ComboBoxStyle.DropDownList;
                list.IntegralHeight=false;
                list.DropDownHeight=S(230);
            }
            rounds.AccessibleName="测试轮次";
            source.AccessibleName="记录来源";
            bridgeId.AccessibleName="BeeBridge 运行编号";
            result.AccessibleName="报告结果";
            result.Items.AddRange(new[]{"选择结果","成功","阻断","失败","取消","未知"});
            Setup(cells,new[]{"字段 / 行列标识","预期值","实际值","差异"},new[]{30,27,27,16});
            Setup(notes,new[]{"补录时间","BeeBridge 运行编号","报告结果"},new[]{35,45,20});
            Controls.AddRange(new Control[]{heading,rounds,export,verdict,counts,status,source,details,cells,
                                            section,idTitle,bridgeId,result,append,notes});
            var trace=Ui.Btn("流程轨迹",Trace,S(13));
            Controls.Add(trace);
            Action arrange=delegate {
                int w=ClientSize.Width-S(40),h=ClientSize.Height;
                int left=S(20),right=left+w;
                heading.SetBounds(left,S(12),S(117),S(36));
                rounds.SetBounds(left+S(121),S(18),w-S(361),S(30));
                trace.SetBounds(right-S(225),S(13),S(105),S(34));
                export.SetBounds(right-S(110),S(13),S(110),S(34));
                verdict.SetBounds(left,S(54),S(153),S(33));
                counts.SetBounds(left+S(153),S(54),w-S(153),S(33));
                status.SetBounds(left,S(87),w,S(25));
                source.SetBounds(left,S(122),w/2,S(30));
                details.SetBounds(left+w/2+S(14),S(119),w-w/2-S(14),S(30));
                int y=h-S(151);
                cells.SetBounds(left,S(158),w,y-S(166));
                section.SetBounds(left,y,S(160),S(34));
                idTitle.SetBounds(left+S(167),y,S(65),S(34));
                bridgeId.SetBounds(left+S(232),y+S(5),w-S(467),S(27));
                result.SetBounds(right-S(224),y+S(5),S(107),S(28));
                append.SetBounds(right-S(105),y,S(105),S(33));
                notes.SetBounds(left,y+S(43),w,S(92));
            };
            arrange();
            Resize+=delegate{if(WindowState!=FormWindowState.Minimized) arrange();};
            runs=db.Query("SELECT id,stamp,name,scene FROM runs ORDER BY rowid DESC");
            foreach(var r in runs) rounds.Items.Add(r[0]+"    "+r[2]+"   ·   "+r[3]+"    "+r[1]);
            rounds.SelectedIndexChanged+=delegate{RefreshAudit();};
            source.SelectedIndexChanged+=delegate{ShowSource();};
            rounds.SelectedIndex=runs.FindIndex(r=>r[0]==run);
        }
        void Setup(DataGridView grid,string[] labels,int[] weights) {
            grid.ReadOnly=true;
            grid.AllowUserToAddRows=false;
            grid.AllowUserToDeleteRows=false;
            grid.AllowUserToResizeRows=false;
            grid.RowHeadersVisible=false;
            grid.AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill;
            grid.BackgroundColor=Color.White;
            grid.BorderStyle=BorderStyle.None;
            grid.GridColor=Ui.Stroke;
            grid.CellBorderStyle=DataGridViewCellBorderStyle.SingleHorizontal;
            grid.EnableHeadersVisualStyles=false;
            grid.ColumnHeadersBorderStyle=DataGridViewHeaderBorderStyle.None;
            grid.ColumnHeadersHeightSizeMode=DataGridViewColumnHeadersHeightSizeMode.DisableResizing;
            grid.ColumnHeadersHeight=S(30);
            grid.ColumnHeadersDefaultCellStyle.BackColor=Ui.Navy;
            grid.ColumnHeadersDefaultCellStyle.ForeColor=Color.White;
            grid.ColumnHeadersDefaultCellStyle.SelectionBackColor=Ui.Navy;
            grid.ColumnHeadersDefaultCellStyle.Padding=new Padding(S(7),0,0,0);
            grid.RowTemplate.Height=S(29);
            grid.DefaultCellStyle.Padding=new Padding(S(7),0,0,0);
            grid.DefaultCellStyle.SelectionBackColor=Ui.Mint;
            grid.DefaultCellStyle.SelectionForeColor=Ui.Navy;
            grid.AlternatingRowsDefaultCellStyle.BackColor=Ui.Faint;
            for(int i=0;i<labels.Length;i++)
                grid.Columns.Add(new DataGridViewTextBoxColumn{HeaderText=labels[i],
                    SortMode=DataGridViewColumnSortMode.NotSortable,FillWeight=weights[i]});
        }

        public void SelectSnapshot(){
            if(audit!=null && audit.Sources.Count>audit.Saved)source.SelectedIndex=audit.Saved;
        }
        void RefreshAudit() {
            bridgeId.Clear();
            result.SelectedIndex=0;
            audit=new Audit(db,Run);
            verdict.Text=audit.Verdict;
            verdict.ForeColor=audit.Verdict=="错误写入"?Ui.Red:
                audit.Verdict.StartsWith("正确")?Ui.Teal:Ui.Muted;
            counts.Text="尝试 "+audit.Attempts+" 次      落库 "+audit.Saved+" 笔      ·      "+audit.Reason;
            status.Text=audit.Conflict?"报告与落库不一致，请核对运行编号和目标记录":
                "模板版本 "+audit.Template.version+"    ·    结论按本轮落库与尝试判定，快照仅供核对";
            status.ForeColor=audit.Conflict?Ui.Red:Ui.Muted;
            notes.Rows.Clear();
            foreach(var n in audit.Notes) notes.Rows.Add(n[0],n[1],n[2]);
            notes.ClearSelection();
            source.Items.Clear();
            cells.Rows.Clear();
            details.Text="暂无实测记录";
            foreach(var s in audit.Sources) source.Items.Add(s);
            if(source.Items.Count>0) source.SelectedIndex=0;
        }

        static string Display(Dictionary<string,string> values,string key) {
            if(values==null) return "—";
            string value;
            if(!values.TryGetValue(key,out value))return "（缺失）";
            if(string.IsNullOrWhiteSpace(value) || value.Trim()!=value || value=="（缺失）" ||
               value=="—" || value.IndexOfAny(new[]{'\r','\n','\t','"'})>=0)return Ledger.Json(value);
            return value;
        }

        void ShowSource() {
            var s=source.SelectedItem as Audit.Source;
            if(s==null)return;
            details.Text=(audit.Expected==null?"无预期":"差异 "+s.Errors+" 格")+"    ·    "+s.Detail;
            cells.Rows.Clear();
            var expected=audit.Expected;
            var keys=expected==null?s.Values.Keys.AsEnumerable():expected.Keys.Union(s.Values.Keys);
            foreach(string key in keys) {
                string left=Display(expected,key),right=Display(s.Values,key);
                string diff;
                bool error=s.Differences.TryGetValue(key,out diff);
                if(!error)diff=expected==null?"未核对":left==right?"一致":"数值一致";
                Field f;
                string title=audit.Fields.TryGetValue(key,out f)?f.label+"   ·   "+key:key;
                int index=cells.Rows.Add(title,left,right,diff);
                if(error) {
                    var style=cells.Rows[index].DefaultCellStyle;
                    style.ForeColor=Ui.Red;
                    style.BackColor=Ui.C("#FFF2EE");
                }
            }
            cells.ClearSelection();
        }

        void Append() {
            if(string.IsNullOrWhiteSpace(bridgeId.Text) || result.SelectedIndex<=0) {
                MessageBox.Show(this,"请填写 BeeBridge 运行编号并选择报告结果。",Text);
                return;
            }
            try {
                db.Query("INSERT INTO notes VALUES(?,?,?,?)",Run,Ledger.Stamp,bridgeId.Text.Trim(),result.Text);
                RefreshAudit();
            } catch(Exception ex){MessageBox.Show(this,ex.Message,Text);}
        }

        void Trace() {
            using(var form=new Form()){
                form.Text="流程轨迹 · "+Run;
                form.Icon=Icon;
                form.StartPosition=FormStartPosition.CenterParent;
                form.AutoScaleMode=AutoScaleMode.None;
                form.ClientSize=new Size(Math.Min(Width,S(940)),Math.Min(Height,S(532)));
                form.Font=Ui.FontAt(S(13));
                var grid=new DataGridView{Dock=DockStyle.Fill};
                Setup(grid,new[]{"时间","窗口动作","控件值快照"},new[]{25,23,52});
                grid.DefaultCellStyle.WrapMode=DataGridViewTriState.True;
                grid.AutoSizeRowsMode=DataGridViewAutoSizeRowsMode.AllCells;
                form.Controls.Add(grid);
                foreach(var r in db.Query("SELECT stamp,action,payload FROM flow_events WHERE run=? ORDER BY rowid",Run))
                    grid.Rows.Add(r[0],r[1],String.Join("    ·    ",Ledger.Parse(r[2]).Select(k=>k.Key+" = "+k.Value)));
                if(grid.Rows.Count==0)grid.Rows.Add("","本轮没有流程事件","请查看验收记录中的保存尝试和快照。");
                form.ShowDialog(this);
            }
        }

        void Export() {
            using(var dialog=new SaveFileDialog {InitialDirectory=dataDir,FileName="验收记录-"+Run+".json",
                        DefaultExt="json",Filter="JSON 文件 (*.json)|*.json",RestoreDirectory=true}) {
                if(dialog.ShowDialog(this)!=DialogResult.OK)return;
                try {
                    File.WriteAllText(dialog.FileName,audit.Export(),new UTF8Encoding(false));
                } catch(Exception ex){MessageBox.Show(this,ex.Message,Text);}
            }
        }
    }
}
