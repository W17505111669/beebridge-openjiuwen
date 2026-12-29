using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Windows.Forms;
namespace FormLab {
    static class Ui {
        public static readonly Color Bg=C("#F1F5F8"),Navy=C("#18344B"),Ink=C("#193044"),Muted=C("#63778B"),
            Teal=C("#087F72"),Mint=C("#DCF4EE"),Stroke=C("#D3DFE6"),Faint=C("#F0F5F7"),Red=C("#B84331");
        public static Color C(string hex){return ColorTranslator.FromHtml(hex);}
        public static Font FontAt(int px,bool bold=false){return new Font("Microsoft YaHei UI",px,bold?FontStyle.Bold:FontStyle.Regular,GraphicsUnit.Pixel);}
        public static void Box(Graphics g,Rectangle r,Color fill,Color line,int radius) {
            if(r.Width<=1||r.Height<=1)return;
            g.SmoothingMode=SmoothingMode.AntiAlias;
            using(var path=new GraphicsPath()){
                int a=Math.Max(1,Math.Min(Math.Min(r.Height-1,r.Width-1),radius*2));
                path.AddArc(r.Left,r.Top,a,a,180,90);
                path.AddArc(r.Right-a-1,r.Top,a,a,270,90);
                path.AddArc(r.Right-a-1,r.Bottom-a-1,a,a,0,90);
                path.AddArc(r.Left,r.Bottom-a-1,a,a,90,90);
                path.CloseFigure();
                using(var b=new SolidBrush(fill))g.FillPath(b,path);
                using(var p=new Pen(line))g.DrawPath(p,path);
            }
        }
        public static void Text(Graphics g,string s,Rectangle r,Color c,int px,bool bold=false,bool center=false){
            using(var font=FontAt(px,bold))
            TextRenderer.DrawText(g,s,font,r,c,TextFormatFlags.VerticalCenter|TextFormatFlags.SingleLine|TextFormatFlags.EndEllipsis|TextFormatFlags.NoPrefix|TextFormatFlags.NoPadding|(center?TextFormatFlags.HorizontalCenter:TextFormatFlags.Left));
        }
        public static Button Btn(string label,Action click,int px,bool main=false){
            var b=new Button {Text=label,BackColor=main?Teal:Color.White,ForeColor=main?Color.White:Ink,
                Font=FontAt(px,true),FlatStyle=FlatStyle.Flat,Cursor=Cursors.Hand,UseVisualStyleBackColor=false};
            b.FlatAppearance.BorderSize=1;
            b.FlatAppearance.BorderColor=main?Teal:Stroke;
            b.FlatAppearance.MouseOverBackColor=main?Navy:Mint;
            b.Click+=delegate{click();};
            return b;
        }
    }
    internal sealed class Palette : Panel {
        public Palette(){DoubleBuffered=true;}
    }
    internal sealed class Nav : Button {
        public bool Active,Hover;
        public int Index;
        public float D;
        int S(int n){return (int)Math.Round(n*D);}
        public Nav(){FlatStyle=FlatStyle.Flat;FlatAppearance.BorderSize=0;Cursor=Cursors.Hand;DoubleBuffered=true;}
        protected override void OnMouseEnter(EventArgs e){Hover=true;Invalidate();base.OnMouseEnter(e);}
        protected override void OnMouseLeave(EventArgs e){Hover=false;Invalidate();base.OnMouseLeave(e);}
        protected override void OnPaint(PaintEventArgs e){
            var g=e.Graphics;
            g.Clear(Color.White);
            Color bg=Active?Ui.Mint:Hover?Ui.Faint:Color.White;
            Ui.Box(g,ClientRectangle,bg,bg,S(7));
            Color c=Active?Ui.Teal:Ui.Muted;
            var b=new Rectangle(S(15),Height/2-S(8),S(16),S(16));
            using(var p=new Pen(c,Math.Max(1,D*1.4f))){
                int x=b.X,y=b.Y,w=b.Width,h=b.Height;
                if(Index==1){
                    g.DrawEllipse(p,x+w/4,y,w/2,h/2);
                    g.DrawArc(p,x,y+h*2/3,w,h*2/3,180,180);
                }else if(Index==2){
                    int u=S(6);for(int i=0;i<4;i++)g.DrawRectangle(p,x+i%2*S(10),y+i/2*S(10),u,u);
                }else{
                    g.DrawRectangle(p,x,y,w,h);g.DrawLine(p,x+S(3),y+S(5),x+w-S(3),y+S(5));
                    g.DrawLine(p,x+S(3),y+S(10),x+w-S(6),y+S(10));
                    if(Index==3)g.DrawLine(p,x+w-S(2),y+h-S(4),x+w-S(2),y+h);
                }
                if(Active)g.DrawLines(p,new[]{new Point(Width-S(21),Height/2-S(4)),new Point(Width-S(17),Height/2),new Point(Width-S(21),Height/2+S(4))});
            }
            Ui.Text(g,Text,new Rectangle(S(44),0,Width-S(67),Height),Active?Ui.Teal:Ui.Ink,S(14),Active);
            if(Focused&&ShowFocusCues)ControlPaint.DrawFocusRectangle(g,Rectangle.Inflate(ClientRectangle,-3,-3));
        }
    }
}
