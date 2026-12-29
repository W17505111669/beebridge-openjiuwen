import React, { useEffect, useRef, useState } from "react";
import { MousePointer2, Loader2, Check, Scan } from "lucide-react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import type { DesktopAppProfile, Lang, VisualRegion } from "../types";
import "./visualInput.css";

const labels:Record<string,[string,string]>={
  input:["输入框","Text field"],editor:["编辑区","Editor"],choice:["选择器","Selector"],
  action:["按钮","Button"],grid:["表格","Grid"],display:["只读区域","Display"],
  search:["搜索框","Search"],send:["发送入口","Send"],list:["列表","List"],
  navigation:["导航","Navigation"],toolbar:["工具栏","Toolbar"],dialog:["对话框","Dialog"],
  toggle:["开关","Toggle"],menu:["菜单","Menu"],status:["状态区","Status"],unknown:["待确认","Unknown"]
};

function valid(r:VisualRegion){
  return /^V[0-9]{2}$/.test(r.id) && Array.isArray(r.bounds) && r.bounds.length===4 &&
    r.bounds.every(n=>Number.isInteger(n) && n>=0 && n<=1000) && r.bounds[2]>0 && r.bounds[3]>0;
}

type Props={
  profile:DesktopAppProfile; lang:Lang; disabled:boolean; workspace?:boolean;
  onBusy:(b:boolean)=>void;
  onPending?:(b:boolean)=>void;
  onAdded:(p:DesktopAppProfile)=>void|Promise<void>;
};

export function VisualInputPicker({profile,lang,disabled,workspace,onBusy,onAdded,onPending}:Props){
  const grant=api.visualSelection(profile);
  const [queue,setQueue]=useState<string[]>([]);
  const [names,setNames]=useState<Record<string,string>>({});
  const [done,setDone]=useState<Record<string,string>>(()=>{
    const known:Record<string,string>={};
    for(const region of profile.ai_enhancement?.region_details??[]){
      if(!valid(region))continue;
      const bound=profile.controls.find(c=>c.class_name==="CUA:VisualEdit" && c.rel_bbox &&
        c.rel_bbox.every((v,i)=>Math.abs(v*1000-region.bounds[i])<=1));
      if(bound)known[region.id]=bound.control_name;
    }
    return known;
  });
  const [hover,setHover]=useState("");
  const [busy,setBusy]=useState(false);
  const [expanded,setExpanded]=useState(!workspace || !profile.controls.some(c=>c.action==="set_text"));
  const [expired,setExpired]=useState(false);
  const [notice,setNotice]=useState("");
  const [error,setError]=useState(false);
  const inFlight=useRef(false);
  const live=useRef(true);
  useEffect(()=>{
    live.current=true;
    return ()=>{live.current=false};
  },[]);
  useEffect(()=>{
    if (!grant) return;
    const timer=setTimeout(()=>setExpired(true),Math.max(0,grant.expires-Date.now()));
    return ()=>clearTimeout(timer);
  },[grant]);
  useEffect(()=>{
    onPending?.(!!grant && !expired && queue.length>0);
    return ()=>onPending?.(false);
  },[queue.length,grant,expired,onPending]);
  const candidates=(profile.ai_enhancement?.region_details ?? []).filter(valid);
  if(!candidates.length) return null;
  const t=(zh:string,en:string)=>tr(lang,zh,en);
  if(!grant || expired){
    return <p className="bb-visual-expired">{t("如需从视觉区域添加文字框，请重新识别当前窗口。","Re-scan this window to add text fields from visual regions.")}</p>;
  }
  const rows=candidates.filter(r=>grant.regions.includes(r.id));
  if(!rows.length)return null;
  const next=queue[0];
  const focus=hover || next || rows[0].id;
  const name=(names[next]||"").trim().normalize("NFKC");
  const duplicate=queue.some(id=>id!==next && (names[id]||"").trim().normalize("NFKC").toLowerCase()===name.toLowerCase());
  const canStart=Boolean(next && name && !duplicate && !disabled && !busy);
  function toggle(id:string){
    if(busy || disabled || done[id]) return;
    setQueue(prev=>prev.includes(id)?prev.filter(k=>k!==id):[...prev,id]);
    setNotice("");setError(false);
  }
  async function submit(){
    if(!canStart || inFlight.current)return;
    inFlight.current=true;
    setBusy(true);onBusy(true);setNotice("");setError(false);
    try{
      const answer=await api.addVisualField(profile,next,name);
      if(!live.current)return;
      if(answer.status!=="FIELD_REGISTERED" || answer.click_dispatched!==false || answer.region!==next)
        throw new Error(t("登记回执与请求不符，请核对字段列表。","Unexpected registration response. Check the fields."));
      setDone(a=>({...a,[next]:answer.control.control_name}));
      setQueue(a=>a.filter(v=>v!==next));
      setHover("");
      await onAdded({...answer.profile,display_name:profile.display_name});
      if(!live.current)return;
      const note=answer.stored?t("已加入操作台","Added to workspace"):t("已加入字段，请保存应用","Added to draft. Save the app to keep it");
      setNotice(next+" · "+answer.control.control_name+" · "+note+"。"+t(answer.message,
        "Location recorded. No click or typing until you run the task."));
    }catch(e){
      if(live.current){
        setError(true);
        setNotice(e instanceof Error ? e.message : t("登记结果未核实，请核对文字框列表。","Check whether the field was registered."));
      }
    }finally{
      inFlight.current=false;
      if(live.current)setBusy(false);
      onBusy(false);
    }
  }
  return <details className="bb-visual" open={expanded} onToggle={e=>setExpanded(e.currentTarget.open)}>
    <summary><Scan size={16}/>{t("从视觉区域添加文字框","Add text fields from visual regions")}
      <span>{rows.length} {t("个区域","regions")}</span></summary>
    <p className="bb-visual-help">{t("勾选区域并命名后添加。登记和预检不点击目标窗口。实际执行时，CUA 会先左键单击输入区，核实焦点后再输入。","Name and add a region. Registration and preflight never click. During execution CUA clicks the field once and checks focus before typing.")}</p>
    <div className="bb-visual-body">
      <div className="bb-visual-image">
        <div>
          <img alt={t("本次识别原图和区域位置","Current capture and region locations")} src={"data:image/png;base64,"+grant.image}/>
          {rows.filter(r=>r.id===focus || queue.includes(r.id) || done[r.id]).map(r=>{
            const [x,y,w,h]=r.bounds;
            return <span key={r.id} className={done[r.id]?"added":r.id===focus?"active":""}
              style={{left:x/10+"%",top:y/10+"%",width:w/10+"%",height:h/10+"%"}}>
              <b style={{top:y<100?0:-17,left:x>910?"auto":0,right:x>910?0:"auto"}}>{r.id}</b>
            </span>
          })}
        </div>
      </div>
      <div className="bb-visual-list" onMouseLeave={()=>setHover("")}>
        {rows.map(r=>{
          const state=!!done[r.id],checked=state||queue.includes(r.id);
          const kind=labels[r.role || ""] || labels[r.kind || ""] || labels.unknown;
          return <div className="bb-visual-row" key={r.id} data-active={r.id===focus} data-added={state}
              onMouseEnter={()=>setHover(r.id)} onFocus={()=>setHover(r.id)}>
            <label>
              <input type="checkbox" checked={checked} disabled={disabled||busy||state} onChange={()=>toggle(r.id)}/>
              <strong>{r.id}</strong><span>{t(...kind)}</span>
              {state && <span className="bb-visual-added"><Check size={13}/>{done[r.id]}</span>}
              {!state && r.id===next && <small>{t("下一项","Next")}</small>}
            </label>
            {!state && checked && <input type="text" aria-label={r.id+" "+t("字段名称","field name")}
              placeholder={t("输入字段名，如「消息内容」","Name this field")} disabled={busy||disabled}
              value={names[r.id]||""} maxLength={48} autoComplete="off"
              onKeyDown={e=>{if(e.key==="Enter"){e.preventDefault();e.stopPropagation()}}}
              onChange={e=>{setNames({...names,[r.id]:e.currentTarget.value});setError(false);setNotice("")}}/>}
          </div>;
        })}
      </div>
    </div>
    <div className="bb-visual-footer">
      <span>{duplicate && name?t("所选区域的字段名不能重复","Names must be unique"):next?
        t("待添加 "+queue.length+" 项 · 仅记录名称和位置。","Pending "+queue.length+" · Saves the field name and location only."):
        t("新字段可以在操作台按名称填写。","New fields are available by name in the workspace.")}</span>
      <button type="button" disabled={!canStart} onMouseEnter={()=>setHover("")} onClick={submit}>
        {busy?<Loader2 size={15} className="animate-spin"/>:<MousePointer2 size={15}/>}
        {busy?t("正在登记…","Registering…"):t("添加文字框","Add text field")+(next?" "+next:"")}
      </button>
    </div>
    {notice && <p role={error?"alert":"status"} className={error?"bb-visual-error":"bb-visual-ok"}>{notice}</p>}
  </details>
}
