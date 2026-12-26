import React, {useEffect, useRef, useState} from "react";
import {PanelLeft, Plus, ChevronDown, Search, X, Inbox, Stamp, Table2, History, Blocks, Settings, Globe,
  Monitor, BookOpen, CircleHelp, LockKeyhole, Laptop, PlayCircle, FileSpreadsheet, WifiOff, Code2, Workflow} from "lucide-react";
import type {AppKind, Lang, NavSection, OrderBatch, OrderSummary, PendingInterrupt} from "../types";
import type {ReadState} from "../lib/inbox";
import {orderText} from "../lib/orderText";
export type Jump={batchId:string;sourceRow?:number;newBatch?:boolean};
export type Shortcut={id:string;kind:AppKind;name:string};
type Props={
 lang:Lang; nav:NavSection; children:React.ReactNode; go:(page:NavSection)=>void;
 setLang:(l:Lang)=>void; add:(k:AppKind)=>void; help:()=>void; auth:()=>void; dev:boolean;
 local:boolean; connected:boolean; authorized:boolean; apps:Shortcut[]; open:(k:AppKind,id:string)=>void;
 approve:(id:string)=>void; orders:(selection?:Jump)=>void; batch:OrderBatch|null; recent:OrderSummary[]; queueCount:number;
 approvals:PendingInterrupt[]; approvalState:ReadState; batchState:ReadState; version:string;
};
export function OfficeShell(p:Props){
 const {lang,nav}=p, t=(zh:string,en:string)=>lang==="zh"?zh:en;
 const [collapse,setCollapse]=useState(false), [mobile,setMobile]=useState(false);
 const [mode,setMode]=useState<"new"|"search"|null>(null),[query,setQuery]=useState("");
 const popup=useRef<HTMLDialogElement>(null), navRef=useRef<HTMLElement>(null);
 const show=(m:"new"|"search")=>{setQuery("");setMobile(false);setMode(m)};
 const close=()=>{popup.current?.close();setMode(null);setMobile(false)};
 const go=(v:NavSection)=>{close();p.go(v)};
 const order=(s?:Jump)=>{close();p.orders(s)};
 useEffect(()=>{
  if(mode){popup.current?.showModal();popup.current?.querySelector("input")?.focus()}
 },[mode]);
 useEffect(()=>{
  if(mobile)navRef.current?.querySelector("button")?.focus();
  const key=(e:KeyboardEvent)=>{
   if(document.querySelector("dialog[open], [aria-modal=true]"))return;
   if(e.key==="Escape"&&mobile)close();
   if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="k"){e.preventDefault();show("search")}
  };
  window.addEventListener("keydown",key);
  return ()=>window.removeEventListener("keydown",key);
 },[mobile]);
 const navBtn=(v:NavSection,name:string,Icon:typeof Inbox,count?:number,ok=true)=>
   <button key={v} type="button" data-testid={"nav-"+v} className="of-navitem" aria-current={nav===v?"page":undefined} aria-label={name}
     onClick={()=>v==="orders"?order():go(v)}><Icon size={18}/><span>{name}</span>
     {count!==undefined&&<small>{ok?count:"—"}</small>}</button>;
 const choose=(a:Shortcut)=>{close();p.open(a.kind,a.id)};
 const q=query.trim().toLowerCase();
 const matches=(...fields:unknown[])=>fields.join(" ").toLowerCase().includes(q);
 const list=[
  ...p.apps.map(a=>({label:a.name,sub:a.kind==="web"?"Web":"Windows",open:()=>choose(a)})),
  ...p.recent.map(b=>({label:b.target+" · "+b.batch_id.slice(0,12),sub:orderText(lang,b.state),open:()=>order({batchId:b.batch_id})})),
  ...p.approvals.map(a=>({label:String(a.payload.business_id||a.payload.vendor||a.payload.goal||a.interrupt_id),sub:t("待审批","Pending approval"),open:()=>{close();p.approve(a.interrupt_id)}})),
  ...(p.batch?.rows??[]).map(r=>({label:r.raw.business_id||"—",sub:[r.raw.customer_id,t("源行","Row"),r.source_row,orderText(lang,r.business_state)].join(" "),open:()=>order({batchId:p.batch!.batch_id,sourceRow:r.source_row})}))
 ].filter(i=>matches(i.label,i.sub));
 const newItems=[
  {title:t("Excel 批量订单","Excel batch"),icon:FileSpreadsheet,action:()=>order({batchId:"",newBatch:true})},
  {title:t("添加网页应用","Add web app"),icon:Globe,action:()=>p.add("web")},
  {title:t("添加桌面软件","Add desktop app"),icon:Monitor,action:()=>p.add("desktop")},
  {title:t("查看使用教程","Open tutorials"),icon:BookOpen,action:p.help}
 ];
 const unknown=p.approvalState!=="ready";
 return <div className="office">
  <a href="#office-main" className="of-skip">{t("跳至正文","Skip to content")}</a>
  <header className="of-top">
   <div className="of-brand"><button aria-label={t("切换导航","Toggle navigation")} onClick={()=>matchMedia("(max-width:960px)").matches?setMobile(!mobile):setCollapse(!collapse)}><PanelLeft size={18}/></button>
   <svg viewBox="0 0 40 40" width="31" height="31" aria-hidden><path d="M7 5h16c9 0 12 9 6 15 9 6 2 16-5 16H7l5-10h11c3 0 3-3 0-3H7l5-8h10c3 0 3-3 0-3H4Z" fill="#ee8e05"/><path fill="#ffbe16" d="M7 5h17c7 0 10 7 7 12-2-4-5-5-9-5H4Z"/><path d="M12 15h12c6 0 10 4 10 10-2-2-6-2-11-2H7Z" fill="#ffb610"/><path d="M4 26h9L7 36H1Z" fill="#202328"/></svg><b>BeeBridge</b></div>
   <button className="of-search" aria-label={t("搜索","Search")} onClick={()=>show("search")}><Search size={16}/><span>{t("搜索单号、客户和应用","Search orders, clients and apps")}</span><kbd>Ctrl K</kbd></button>
   <div className="of-icons">
    {!p.connected&&<span role="status" className="of-offline" title={t("事件流未连接，请手动刷新","Event stream offline. Refresh manually.")}><WifiOff size={16}/>{t("未连接","Offline")}</span>}
    {p.local?<span className="of-local" data-testid="local-desktop-badge" title={t("本机免密演示，请勿使用真实资料","Local demo without authentication. Use synthetic data only.")}><Laptop size={16}/>{t("本机模式","Local mode")}</span>:
     <button onClick={p.auth} aria-label={t("控制台鉴权","Authentication")}><LockKeyhole size={17}/>{p.authorized?t("已鉴权","Signed in"):t("鉴权","Sign in")}</button>}
    <button onClick={()=>p.setLang(lang==="zh"?"en":"zh")}>{lang==="zh"?"EN":"中文"}</button>
    <button data-testid="open-tutorial-btn" onClick={p.help} title={t("使用教程","Tutorials")} aria-label={t("使用教程","Tutorials")}><CircleHelp size={18}/></button>
    <button onClick={()=>go("settings")} aria-label={t("打开设置","Open settings")} title={t("打开设置","Open settings")}><Settings size={18}/></button>
   </div>
  </header>
  <div className={"of-frame"+(collapse?" of-fold":"")+(mobile?" of-mobile":"")}>
   {mobile&&<button className="of-mask" aria-label={t("关闭导航","Close navigation")} onClick={close}/>}
   <nav ref={navRef} className="of-nav" aria-label={t("工作区","Workspace navigation")}>
    <button className="of-new" onClick={()=>show("new")}><Plus size={18}/>{t("新建","New")}<ChevronDown size={15}/></button>
    {navBtn("inbox",t("我的待办","My tasks"),Inbox,p.queueCount,!unknown&&p.batchState==="ready")}
    {navBtn("approvals",t("审批中心","Approval center"),Stamp,p.approvals.length,!unknown)}
    {navBtn("orders",t("批量订单","Batch orders"),Table2)}
    {navBtn("workspace",t("操作台","Workspace"),PlayCircle)}
    {navBtn("plans",t("流程","Workflows"),Workflow)}
    {navBtn("insights",t("历史与审计","History & audit"),History)}
    <div className="of-rule"/>
    {p.recent.length>0&&<><div className="of-navlabel">{t("最近批次","Recent batches")}</div>
    {p.recent.slice(0,4).map(b=><button className="of-shortcut" key={b.batch_id} title={b.target+" · "+b.batch_id} onClick={()=>order({batchId:b.batch_id})}>
      <FileSpreadsheet size={17}/><span>{b.target} · {b.batch_id.slice(0,6)}<small>{orderText(lang,b.state)}</small></span></button>)}</>}
    <div className="of-navlabel">{t("应用","Apps")}<button title={t("添加应用","Add App")} aria-label={t("添加应用","Add App")} onClick={()=>{close();p.add("web")}}><Plus size={17}/></button></div>
    {navBtn("apps",t("应用目录","Applications"),Blocks)}
    {p.apps.slice(0,8).map(a=><button className="of-shortcut" key={a.kind+a.id} title={a.name} onClick={()=>choose(a)}>
     {a.kind==="web"?<Globe size={17}/>:<Monitor size={17}/>}<span>{a.name}</span></button>)}
    <div className="of-fill"/>
    <button className="of-navitem" onClick={()=>{close();p.help()}}><BookOpen size={18}/>{t("使用教程","Tutorials")}</button>
    {navBtn("settings",t("设置","Settings"),Settings)}
    <div className="of-base">{p.dev?<Code2 size={16}/>:<Laptop size={16}/>}{p.dev?t("开发者视图","Developer view"):t("工作区","Workspace")}<small>{p.version}</small></div>
   </nav>
   <main id="office-main" tabIndex={-1} className={"of-main of-"+nav}>{p.children}</main>
  </div>
  <dialog className="of-picker" aria-label={mode==="new"?t("新建","New"):t("搜索","Search")} ref={popup} onClose={()=>setMode(null)}>
   <div className="of-row"><strong>{mode==="new"?t("新建","New"):t("搜索工作区","Search workspace")}</strong><button onClick={close} aria-label={t("关闭","Close")}><X size={18}/></button></div>
   {mode==="new"?newItems.map(({title,icon:Icon,action})=><button key={title} onClick={()=>{close();action()}}><Icon size={18}/>{title}</button>):<>
    <input type="search" aria-label={t("关键词","Keyword")} value={query} onChange={e=>setQuery(e.target.value)} placeholder={t("当前批次、待审批、应用和最近批次","Current batch, approvals, apps and recent batches")}/>
    <p>{t("在已读取的记录中查找。显示前 60 项。","Search loaded records. First 60 matches.")}</p>
    {list.slice(0,60).map((i,k)=><button key={k} onClick={i.open}><b>{i.label}</b><small>{i.sub}</small></button>)}
    {!list.length&&<p>{t("没有匹配项","No matches")}</p>}</>}
  </dialog>
 </div>
}
