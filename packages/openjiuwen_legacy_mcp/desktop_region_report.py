"""Create traceable overlays from the exact frozen PNG. Local documents have no network access."""
from __future__ import annotations

from html import escape
import io
from PIL import Image, ImageDraw, ImageFont

from .desktop_scan_archive import png_data

COLORS={"W":"#1262cf","U":"#008359","V":"#c04f00","R":"#743bb7"}
KIND={"input":"输入框","action":"操作按钮","choice":"选择器","grid":"表格","display":"只读区域",
      "unknown":"待判定","editor":"编辑区","search":"搜索区","send":"发送入口","navigation":"导航",
      "toggle":"开关","menu":"菜单","list":"列表","toolbar":"工具栏","dialog":"对话框","status":"状态区"}
STATE={"control":"结构控件","merged":"与原生控件合并","unbound":"未绑定","overlap":"位置重合",
       "conflict":"类别有分歧","duplicate":"疑似重复","ambiguous":"匹配不唯一","refined":"局部复看"}
PROBE={"supported":"两次命中，交互能力已核实","occluded":"遮挡，无法核实命中","unstable":"两次观察不一致",
       "no_target":"未命中独立控件","no_pattern":"未证实交互能力","disabled":"不可用或受保护",
       "unavailable":"探测不可用","timeout":"探测超时","moved":"窗口已变化","not_requested":"未请求交互复核",
       "changed":"区域画面已变化，未进行验证","capture_failed":"无法重新核对现场画面",
       "not_selected":"未选作复核目标","out_of_scope":"目标不属于此窗口","not_run":"未探测"}
METHOD={"zoom":"局部复看","probe":"现场探测","both":"复看与探测","skip":"保留线索"}


def overlay(png,items):
    with Image.open(io.BytesIO(png)) as source:
        image=source.convert("RGB")
    width,height=image.size
    draw=ImageDraw.Draw(image)
    scale=max(1,min(4,round(max(width,height)/1250)))
    try:
        font=ImageFont.truetype("segoeuib.ttf",14*scale)
    except OSError:
        font=ImageFont.load_default(size=14*scale)
    badges=[]
    for item in items:
        if not item.get("pixels"):
            continue
        x,y,w,h=item["pixels"]
        tag=item["id"]
        color=COLORS[tag[0]]
        # Inset nested sources slightly so coincident native and visual borders stay visible.
        inset=min({"W":0,"U":2,"V":4,"R":6}[tag[0]]*scale,(min(w,h)-1)//3)
        draw.rectangle((x+inset,y+inset,x+w-1-inset,y+h-1-inset),outline=color,width=2*scale)
        label=tag+(" ?" if item["state"] in {"conflict","unbound","ambiguous"} else "")
        tw=int(draw.textlength(label,font=font))+10*scale
        th=22*scale
        choices=[(x,y-th),(x,y),(x+w-tw,y-th),(x+w-tw,y+h-th),(x,y+h),(x+w,y)]
        choices.extend((x+i*tw,y) for i in range(1,6))
        for left_px,t in choices:
            left_px=max(0,min(left_px,width-tw))
            t=max(0,min(t,height-th))
            if not any(left_px<r and left_px+tw>a and t<b and t+th>c for a,c,r,b,_,_ in badges):
                break
        badges.append((left_px,t,left_px+tw,t+th,color,label))
    for left_px,t,r,b,color,label in badges:
        draw.rounded_rectangle((left_px,t,r,b),radius=3*scale,fill=color)
        draw.text((left_px+4*scale,t+2*scale),label,fill="white",font=font)
    return png_data(image)


def esc(v):
    return escape(str(v),quote=True)


def shell(title,body):
    return """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>"""+esc(title)+"""</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f6f8;color:#14283c;font:15px/1.65 "Segoe UI","Microsoft YaHei",sans-serif}
header{background:#112d43;color:white;padding:14px 4vw;font-weight:600;letter-spacing:.04em}
main{max-width:1700px;margin:auto;padding:22px 4vw 42px}h1,h2,p{margin:0 0 12px}h1{font-size:25px}h2{font-size:18px;margin-top:22px}
a{color:#005fb7;text-decoration:none}a:hover{text-decoration:underline}small,.sub{color:#4e6578;font-size:13px}
nav{display:flex;flex-wrap:wrap;gap:10px 22px;align-items:center;margin:14px 0}
.panel{background:white;border:1px solid #d2dde4;border-radius:10px;overflow:auto}table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:10px 14px;border-bottom:1px solid #e5ecf0;vertical-align:top}th{color:#40586d;background:#edf3f6;white-space:nowrap}
tr:last-child td{border-bottom:0}code{font:13px Consolas,monospace;white-space:nowrap}button{border:1px solid #b5c6d2;background:white;font:inherit;color:#184a71;cursor:pointer;border-radius:6px;padding:3px 10px}
button:hover,tr.on td{background:#e1f1ff}#canvas{position:relative;isolation:isolate}img{width:100%;display:block}
.mark{position:absolute;border:2px solid var(--c);color:white;pointer-events:none}.mark b{background:var(--c);font:600 12px/18px Consolas,monospace;padding:1px 4px;position:absolute;top:0;left:0;white-space:nowrap}
.mark.on{z-index:2;outline:3px solid white;box-shadow:0 0 0 9999px #081c3277}.tag{font:bold 14px Consolas,monospace}label{font-weight:600;cursor:pointer}
#stage{max-height:66vh}summary{cursor:pointer}details{margin:14px 0}td:first-child{white-space:nowrap}
</style><header>BeeBridge　/　桌面识别档案</header><main>"""+body+"</main></html>"


def index_html(items):
    rows=[]
    for item in items:
        key=esc(item["scan_id"])
        info=item.get("summary")
        if not isinstance(info,dict):
            info={}
        mode={"layout":"窗口识别","change":"变化复核","explicit":"视觉增强","cua":"CUA 放大",
              "field_registration":"文字框登记 · 未点击","left_click":"旧版登记 · 左键","right_click":"旧版登记 · 右键",
              "cua_input":"CUA 预检" if item.get("status")=="DRY_RUN" else "CUA 定向操作"}.get(item.get("mode"),"识别")
        created=str(item.get("created") or "")[:19].replace("T"," ")
        rows.append(f'<tr><td><a href="{key}/report.html">{esc(created)}</a></td>'
                    f'<td>{esc(item.get("profile") or "桌面窗口")}</td><td>{mode}</td>'
                    f'<td>{esc(info.get("summary") or item.get("status",""))}</td><td><a href="{key}/report.html">查看详情</a></td></tr>')
    return shell("识别历史",'<h1>识别历史</h1><p class="sub">按本机时间排列。扫描完成后刷新此页。原图可能包含业务资料，请仅在本机查看。</p>'
        '<div class="panel"><table><thead><tr><th>扫描时间</th><th>应用</th><th>类型</th><th>识别摘要</th><th>档案</th></tr></thead><tbody>'
        +"".join(rows)+"</tbody></table></div>")


def report_html(info):
    summary=info.get("summary",{})
    files=set(info["files"])
    regions=info.get("regions",[])
    controls=info.get("controls",[])
    extra=info.get("refinements",[])
    parts=['<a href="../index.html">← 所有扫描</a>',
           f'<h1>{esc(info.get("profile") or "桌面窗口")} · {esc(info["created"][:19].replace("T"," "))}</h1>',
           f'<p>{esc(summary.get("summary") or info["status"])}</p>',
           f'<p class="sub">编号 {esc(info["scan_id"])}　图像 {esc(info.get("image_size","—"))}　状态 {esc(info["status"])}</p>']
    if info.get("rejected"):
        parts.append("<p>以下区域的结构或坐标无效，原始回答已保留，未进行标注和探测。"+
                     esc("、".join(info["rejected"]))+"</p>")
    if info.get("archive_incomplete"):
        parts.append("<p>部分文件写入失败，请核对档案完整性。</p>")
    links=[("scan.json","完整记录"),("original.png","原图"),("annotated.png","带编号原图"),("layout.png","模型布局图"),
           ("overview.png","规划布局图"),("zoom.png","二次识别图")]
    for row in info.get("cua",[]):
        ref=row.get("region","")
        if ref and ref[0] in "VUW" and ref[1:].isdigit():
            links.append(("zoom-"+ref.lower()+".png","放大 "+ref))
    parts.append("<nav>"+"".join(f'<a href="{n}">{s}</a>' for n,s in links if n=="scan.json" or n in files)+"</nav>")
    if info.get("mode")=="field_registration":
        rec=info.get("receipt",{})
        parts.append(f'<h2>{esc(rec.get("region","—"))} · 已登记文字框</h2>')
        parts.append('<p>只保存了字段名与区域。登记和预检没有点击、聚焦或输入。实际执行结果请看操作台回读报告。</p>')
        return shell("文字框登记", "".join(parts))
    if info.get("mode")=="left_click":
        rec=info.get("receipt",{})
        parts.append('<h2>CUA 左键单击</h2><div class="panel"><table><tr><th>区域</th><th>工具</th><th>派发</th><th>点击后焦点</th><th>输入文字</th></tr>')
        parts.append(f'<tr><td>{esc(rec.get("region","—"))}</td><td>openJiuwen · click · 左键一次</td>'
                     f'<td>{"已派发" if rec.get("dispatched") else "待核实"}</td>'
                     f'<td>{"已观察到" if rec.get("focus_observed") else "未确认"}</td><td>否</td></tr></table></div>')
        parts.append('<p class="sub">本次只登记命名文字框。实际填写结果请查看操作台回读报告。</p>')
        return shell("文字框登记", "".join(parts))
    if info.get("mode")=="right_click":
        rec=info.get("receipt",{})
        parts.append('<h2>CUA 右键操作</h2><div class="panel"><table><tr><th>区域</th><th>工具</th><th>派发</th><th>检测到标准菜单</th><th>选择菜单项</th></tr>')
        parts.append(f'<tr><td>{esc(rec.get("region","—"))}</td><td>openJiuwen · right_click</td>'
                     f'<td>{"已派发" if rec.get("dispatched") else "待核实"}</td>'
                     f'<td>{"是" if rec.get("menu_observed") else "未观察到"}</td><td>否</td></tr></table></div>')
        parts.append('<p class="sub">右键派发记录不表示文字已写入。实际填写结果请查看操作台回读报告。</p>')
        return shell("视觉文字框登记", "".join(parts))
    if info.get("mode")=="cua_input":
        parts.append('<h2>主模型计划</h2><div class="panel"><table><tr><th>资料</th><th>目标</th><th>控件</th><th>操作顺序</th></tr>')
        labels={t["target"]:t["label"] for t in info.get("targets",[])}
        for p in info.get("plan",[]):
            parts.append(f'<tr><td>{esc(p["field"])}</td><td>{esc(p["target"])}</td>'
                         f'<td>{esc(labels.get(p["target"],""))}</td><td>{esc(" → ".join(p["tools"]))}</td></tr>')
        parts.append('</table></div><h2>实际记录</h2><p class="sub">请求不代表已执行。点击仅用于聚焦编辑器，回读一致不代表已保存。</p>'
                     '<div class="panel"><table><tr><th>工具或步骤</th><th>目标</th><th>定向通道</th><th>状态</th></tr>')
        states={"requested":"已请求","verified":"已核实","blocked":"未派发","unconfirmed":"未核实"}
        for r in info.get("receipts",[]):
            parts.append(f'<tr><td>{esc(r["tool"])}</td><td>{esc(r.get("target_ref","—"))}</td>'
                         f'<td>{esc(r.get("port","—"))}</td><td>{esc(states.get(r["status"],r["status"]))}</td></tr>')
        parts.append('</table></div>')
        return shell("CUA 定向操作", "".join(parts))
    if "original.png" in files:
        parts.append('<nav>'+''.join(f'<label style="color:{COLORS[k]}"><input type="checkbox" data-layer="{k}" checked> {k} {name}</label>'
                     for k,name in [("W","Win32"),("U","UI Automation"),("V","视觉初识"),("R","局部复看")])+
                     '<button id="all">显示全部</button><button id="size">切换原始尺寸</button></nav>')
        parts.append('<div class="panel" id="stage"><div id="canvas"><img src="original.png" alt="此次识别原图">')
        for row in controls+regions+extra:
            x,y,w,h=row["box"]
            code=row["id"]
            parts.append(f'<span class="mark" id="m{code}" data-kind="{code[0]}" style="--c:{COLORS[code[0]]};left:{x*100:.5f}%;top:{y*100:.5f}%;width:{w*100:.5f}%;height:{h*100:.5f}%"><b>{code}</b></span>')
        parts.append("</div></div>")
    parts.append('<p class="sub">点编号单独高亮。坐标以本次原图左上角为原点，按左、上、宽、高排列。模型判断和命中探测均不授予写入权。</p>')
    for heading,items in (("视觉区域",regions),("局部复看",extra),("结构控件",controls)):
        if not items:
            continue
        parts.append(f'<h2>{heading} · {len(items)}</h2><div class="panel"><table><tr><th>编号</th><th>类型</th><th>原图像素</th><th>匹配</th><th>主模型判断与计划</th><th>现场验证</th></tr>')
        for row in items:
            code=row["id"]
            match=STATE.get(row["state"],row["state"])+" "+row.get("target",row.get("parent",row.get("duplicate_of","")))
            if "iou" in row:
                match+=f' · IoU {row["iou"]:.2f}'
            plan=row.get("plan",{})
            conclusion=row.get("analysis",{})
            method=METHOD.get(plan.get("method"),"")
            if plan.get("source")=="local":
                method="本机回退 · "+method
            if row.get("zoom_source"):
                method+=" · "+("CUA 放大已核验" if row["zoom_source"]=="openjiuwen.cua" else "本机裁图")
            judgment=KIND.get(conclusion.get("role",plan.get("role")),"")
            reason=conclusion.get("note") or plan.get("note","")
            probe=row.get("probe",{})
            result=PROBE.get(probe.get("status"),probe.get("status","—"))
            proof=" · ".join(probe.get("patterns",[]))
            if probe.get("target"):
                proof=probe["target"]+" "+proof
            if probe.get("via"):
                proof=probe["via"]+" "+proof
            parts.append(f'<tr data-id="{code}"><td><button class="tag" style="color:{COLORS[code[0]]}">{code}</button></td>'
                         f'<td>{esc(KIND.get(row["kind"],row["kind"]))}</td><td><code>{esc(row.get("pixels","—"))}</code></td>'
                         f'<td>{esc(match)}</td><td>{esc(judgment)} {esc(method)}<br><small>{esc(reason)}</small></td>'
                         f'<td>{esc(result)}<br><small>{esc(proof)}</small></td></tr>')
        parts.append("</table></div>")
    parts.append('<h2>模型调用</h2><div class="panel"><table><tr><th>步骤</th><th>模型</th><th>状态</th><th>耗时</th><th>用量</th><th>返回记录</th></tr>')
    for row in info["calls"]:
        file=esc(row["file"])
        parts.append(f'<tr><td>{esc(row["stage"])}</td><td>{esc(row["model"])}</td><td>{esc(row["status"])}</td>'
                     f'<td>{esc(row.get("ms","—"))} ms</td><td>{esc(row.get("tokens","—"))}</td><td><a href="{file}">{file}</a></td></tr>')
    parts.append("""</table></div><script>
const $=s=>document.querySelector(s), each=(s,f)=>document.querySelectorAll(s).forEach(f);
function show(id){
 each('tr[data-id]',t=>t.classList.toggle('on',t.dataset.id===id));
 each('.mark',m=>{const on=m.id==='m'+id;m.classList.toggle('on',on);
 m.hidden=id?!on:!$('[data-layer="'+m.dataset.kind+'"]').checked});
 if(id && $('#m'+id))$('#m'+id).scrollIntoView({block:'center',inline:'center'});
}
if($('#canvas')){
 each('tr[data-id] button',b=>b.onclick=()=>show(b.closest('tr').dataset.id));
 each('input[data-layer]',c=>c.onchange=()=>show(''));
 $('#all').onclick=()=>{each('input[data-layer]',c=>c.checked=true);show('')};
 $('#size').onclick=()=>{const a=$('#canvas');a.style.width=a.style.width?'':$('img').naturalWidth+'px'};
}
</script>""")
    return shell("识别详情","".join(parts))
