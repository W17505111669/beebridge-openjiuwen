using System;
using System.Collections.Generic;
using System.Drawing;
using System.Linq;
using System.Windows.Forms;

namespace FormLab {
    internal sealed class TabsFlow : Form {
        readonly LabSession lab;
        readonly float dpi;
        readonly TabControl tabs = new TabControl();
        readonly Sheet[] sheets = new Sheet[3];
        readonly Sheet footer;
        readonly string[] names = { "基本信息", "交付", "结算" };
        readonly string[] headings = { "签约信息", "交付安排", "结算信息" };
        readonly string[] hints = {
            "请填写签约联系人的姓名，并选择本合同的交付方式。",
            "请填写收货联系人，日期格式为 YYYY-MM-DD。",
            "请填写财务联系人，合同金额以人民币元为单位，最多两位小数。"
        };
        IntPtr status, previous, next;
        Cell address;
        bool pickup;

        int S(int n) { return (int)Math.Round(n*dpi); }
        Rectangle R(int x,int y,int w,int h) { return new Rectangle(S(x),S(y),S(w),S(h)); }

        public TabsFlow(LabSession lab) {
            this.lab = lab;
            AutoScaleMode = AutoScaleMode.None;
            var area = Screen.PrimaryScreen.WorkingArea;
            using(var g = Graphics.FromHwnd(IntPtr.Zero))
                dpi = Math.Min(g.DpiX/96f,Math.Min((area.Width-36)/740f,(area.Height-72)/496f));
            Text = lab.Title("合同建档");
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            ClientSize = new Size(S(740),S(496));
            BackColor = Ui.Bg;
            Font = Ui.FontAt(S(14));
            var top = new Palette { Bounds=R(0,0,740,62), BackColor=Ui.Navy };
            top.Paint += delegate(object sender, PaintEventArgs e) {
                Ui.Text(e.Graphics,"合同建档",R(26,0,150,62),Color.White,S(21),true);
                Ui.Text(e.Graphics,"请填写全部三页后保存",R(514,0,208,62),Ui.Mint,S(13),false,true);
            };
            Controls.Add(top);
            tabs.Bounds = R(22,80,696,314);
            tabs.SizeMode = TabSizeMode.Fixed;
            tabs.ItemSize = new Size(S(138),S(37));
            Controls.Add(tabs);
            for(int i=0; i<names.Length; i++) {
                var page = new TabPage(names[i]) { BackColor=Color.White };
                tabs.TabPages.Add(page);
                sheets[i] = new Sheet(dpi) { Dock=DockStyle.Fill, BackColor=Color.White, Building=true };
                page.Controls.Add(sheets[i]);
            }
            footer = new Sheet(dpi) { Bounds=R(0,406,740,90), BackColor=Color.White };
            Controls.Add(footer);
        }

        protected override void OnLoad(EventArgs e) {
            base.OnLoad(e);
            BuildPage(0,
                new Field { id="contractNo", label="合同编号", type="text" },
                new Field { id="customer", label="客户名称", type="text" },
                new Field { id="salesContact", label="联系人", type="text" },
                new Field { id="deliveryMode", label="交付方式", type="select",
                            options=new List<string>{"送货上门","客户自提"} });
            BuildPage(1,
                new Field { id="deliveryContact", label="联系人", type="text" },
                new Field { id="deliveryDate", label="交付日期", type="date" },
                new Field { id="address", label="交付地址", type="text" });
            BuildPage(2,
                new Field { id="billingContact", label="联系人", type="text" },
                new Field { id="payment", label="结算方式", type="select",
                            options=new List<string>{"现款","月结30天","月结60天"} },
                new Field { id="amount", label="合同金额", type="money", min="0.01" });
            address = sheets[1].Cells.Single(c=>c.Key=="address");
            sheets[1].Layers.Add(g=>Ui.Text(g,pickup?"客户自提，无需填写交付地址。":"送货上门时须填写交付地址。",
                R(145,207,500,32),Ui.Teal,S(13)));

            status = footer.Add("STATIC","尚未保存",950,R(24,4,690,30),0x200|0x80|0x4000);
            footer.ButtonAt("上一页",901,R(24,39,92,35),()=>MoveBy(-1));
            footer.ButtonAt("下一页",902,R(126,39,92,35),()=>MoveBy(1));
            footer.ButtonAt("复核",903,R(514,39,88,35),lab.Review);
            footer.ButtonAt("保存",900,R(612,39,104,35),SaveContract);
            previous = footer.Tabs[0];
            next = footer.Tabs[1];
            SetNavigation();
            foreach(var sheet in sheets) {
                sheet.Building = false;
                sheet.Changed = delegate(string key) {
                    if(key=="deliveryMode") SyncAddress();
                    Status("正在编辑，修改尚未保存");
                };
            }
            tabs.SelectedIndexChanged += delegate {
                SyncAddress();
                SetNavigation();
                lab.Log("切换标签页",new Dictionary<string,string>{{"page",tabs.SelectedTab.Text}});
            };
        }

        void BuildPage(int index, params Field[] fields) {
            var sheet = sheets[index];
            sheet.Layers.Add(g=>{
                Ui.Text(g,headings[index],R(32,8,110,45),Ui.Navy,S(17),true);
                Ui.Text(g,hints[index],R(145,8,516,45),Ui.Muted,S(13));
            });
            for(int i=0;i<fields.Length;i++) {
                var field = fields[i];
                field.required = true;
                int y = 61+49*i;
                sheet.LabelFor(field.label,R(34,y,100,35));
                sheet.Input(field,field.id,"",R(145,y,508,35));
            }
        }

        void SetNavigation() {
            Win.EnableWindow(previous,tabs.SelectedIndex>0);
            Win.EnableWindow(next,tabs.SelectedIndex<names.Length-1);
        }

        void MoveBy(int delta) {
            int index = tabs.SelectedIndex+delta;
            if(index>=0 && index<names.Length) tabs.SelectedIndex = index;
        }

        void SyncAddress() {
            // Read the native selection again on navigation and save, even without CBN_SELCHANGE.
            pickup = sheets[0].Cells.Single(c=>c.Key=="deliveryMode").Read()=="客户自提";
            address.Def.disabled = pickup;
            Win.EnableWindow(address.Parts[0],!pickup);
            sheets[1].Invalidate(true);
        }

        void Status(string value) {
            Win.SendMessage(status,12,IntPtr.Zero,value);
        }

        void ShowProblem(int page,Cell field,string reason) {
            tabs.SelectedIndex = page;
            Win.SetFocus(field.Parts[0]);
            Status("校验失败  ·  "+names[page]+"  /  "+field.Def.label+"  "+reason);
        }

        void SaveContract() {
            SyncAddress();
            var values = sheets.SelectMany(s=>s.Cells).ToDictionary(c=>c.Key,c=>c.Read().Trim());
            // Retain the draft if the user switches back, but never post a stale address for pickup.
            if(pickup) values["address"] = "";
            var contract = new Template();
            for(int i=0;i<sheets.Length;i++) {
                foreach(var field in sheets[i].Cells) {
                    if(field.Def.disabled) continue;
                    var check = new Template();
                    check.fields.Add(field.Def);
                    var error = Engine.Validate(check,values).FirstOrDefault();
                    if(error!=null) {
                        var reason = error.Substring(error.IndexOf('）')+1);
                        lab.Reject(names[i]+" / "+field.Def.label+" "+reason,values);
                        ShowProblem(i,field,reason);
                        return;
                    }
                    contract.fields.Add(field.Def);
                }
            }
            var data = Engine.Normalize(contract,values);
            if(pickup) data["address"] = "";
            if(!lab.Save(data["contractNo"],data)) {
                ShowProblem(0,sheets[0].Cells[0],"已存在，请更换编号");
                return;
            }
            Status("已保存 #"+lab.SaveCount+"  ·  合同 "+data["contractNo"]+"  ·  "+data["customer"]);
        }
    }
}
