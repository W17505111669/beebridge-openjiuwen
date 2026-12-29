import React,{useState} from "react";
import {ArrowLeft, ChevronDown, ChevronUp, FileSpreadsheet, RefreshCw, Stamp, Table2, TriangleAlert, Monitor, Globe, BookOpen} from "lucide-react";
import type {Lang, OrderBatch, PendingInterrupt, OrderSummary} from "../types";
import type {Issue,ReadState,Review} from "../lib/inbox";
import {batchStats} from "../lib/inbox";
import {orderText} from "../lib/orderText";
import type {Jump} from "./OfficeShell";

type Props={
  scope?: import("../types").ConsoleScope;
  lang:Lang; dev:boolean; items:Issue[]; batch:OrderBatch|null; recent:OrderSummary[];
  approvals:PendingInterrupt[]; reviews:Review[]; read:ReadState; batchRead:ReadState;
  chooseBatch:(id:string)=>void; retry:()=>void; orders:(jump?:Jump)=>void;
  approve:(id?:import("../lib/inbox").ApprovalFocus)=>void; add:(kind:"web"|"desktop")=>void; help:()=>void
};
export function OfficeInbox(p:Props){
 const {lang,items,batch}=p,t=(zh:string,en:string)=>lang==="zh"?zh:en;
 const [key,setKey]=useState(""),[mobile,setMobile]=useState(false),[part,setPart]=useState(0);
 const index=Math.max(0,items.findIndex(i=>i.key===key));
 const selected=items[index],row=selected?.row,a=selected?.approval;
 const status=(i:Issue)=>i.row?.business_state??"PENDING_APPROVAL";
 const title=(i:Issue)=>{
  switch(status(i)){
   case "SENDING":return t("等待订单回执","Await receipt");
   case "UNVERIFIED":return t("核实订单回执","Check the receipt");
   case "INVALID":return t("检查输入字段","Review input");
   case "REVIEW_REQUIRED":return t("核对订单差异","Review discrepancy");
   case "PENDING_APPROVAL":return i.approval?.tool_name==="erp.create_order"?t("审批高额订单","Review order"):t("审批请求","Approval request");
   case "FAILED":return t("查看失败原因","Review failure");
   default:return orderText(lang,status(i));
  }
 };
 const ref=(i:Issue)=>i.row?.raw.business_id||String(i.approval?.payload.business_id||i.approval?.idempotency_key||i.approval?.interrupt_id||"—");
 const amount=(i:Issue)=>{
  if(i.row)return i.row.raw.amount||"—";
  const v=i.approval?.payload;
  if(typeof v?.amount_minor==="number")return (v.amount_minor/100).toFixed(2);
  return typeof v?.amount==="number"?String(v.amount):"";
 };
 const line=(name:string,value:React.ReactNode)=><div className="of-kv"><dt>{name}</dt><dd>{value||"—"}</dd></div>;
 const choose=(i:number)=>{if(!items[i])return;setKey(items[i].key);setMobile(true);setPart(0);
  requestAnimationFrame(()=>document.getElementById("issue-"+i)?.scrollIntoView({block:"nearest"}))};
 const rowText=(n:number)=>t("第 "+n+" 行","Row "+n);
 const ready=p.read==="ready"&&p.batchRead==="ready";
 const fresh=ready&&!p.reviews.length;
 const stats=batchStats(batch);
 const pending=row&&["UNVERIFIED","SENDING"].includes(row.business_state);
 const openRow=()=>{if(row&&batch)p.orders({batchId:batch.batch_id,sourceRow:row.source_row})};
 const statusLabel=(i:Issue)=><small className={"of-state "+status(i)}>{orderText(lang,status(i))}</small>;
 const noData=p.read==="mismatch"?t("批次与审批列表尚未同步，请刷新核对。","Batch and approvals are out of sync. Refresh to check."):p.read==="loading"||p.batchRead==="loading"?t("正在核对待办…","Checking tasks…"):t("待办状态未知，请刷新核对。","Task status unknown. Refresh to check.");
 return <div className={"of-mail"+(mobile&&selected?" of-show":"")} onKeyDown={e=>{
  if(e.target instanceof HTMLSelectElement||!["ArrowDown","ArrowUp"].includes(e.key))return;
  e.preventDefault();choose(index+(e.key==="ArrowDown"?1:-1));
 }}>
  <section className="of-tasks">
   <div className="of-listhead"><h1>{t("我的待办","My tasks")} <small>{ready?items.length:"—"}</small></h1>
    <button onClick={p.retry} title={t("刷新待办","Refresh tasks")} aria-label={t("刷新待办","Refresh tasks")}><RefreshCw size={16}/></button>
   </div>
   {p.recent.length>0&&<select className="of-batchselect" aria-label={t("当前批次","Current batch")} value={batch?.batch_id??""} onChange={e=>{p.chooseBatch(e.target.value);setKey("");setPart(0)}}>
    {p.recent.map(b=><option key={b.batch_id} value={b.batch_id}>{b.target} · {b.batch_id.slice(0,9)} · {orderText(lang,b.state)}</option>)}
   </select>}
   {!ready&&<p className="of-note" role="status">{noData}</p>}
   {p.reviews.length>0&&<button className="of-note" onClick={()=>p.approve()}>{t("审批记录需复核","Approvals needing review")} · {p.reviews.length}</button>}
   <div className="of-list">
   {items.map((i,k)=><button id={"issue-"+k} className="of-task" key={i.key} onClick={()=>choose(k)} aria-pressed={k===index}>
    <span><b>{title(i)}</b>{statusLabel(i)}</span>
    <span>{ref(i)}{amount(i)&&"　·　¥"+amount(i)}</span>
    <small>{i.row?<><FileSpreadsheet size={15}/>{batch?.worksheet} · {rowText(i.row.source_row)}<span>{i.row.raw.customer_id}</span></>:<><Stamp size={15}/>{t("审批中心","Approval center")}</>}</small>
   </button>)}
   {!items.length&&fresh&&<p>{t("当前范围没有待办","No tasks in this view")}</p>}
   </div>
   <footer>{t("当前批次异常与全部待审批","Current batch issues and all approvals")}</footer>
  </section>
  <section className="of-reader">
   <div className="of-readerbar">
    <button className="of-back" aria-label={t("返回待办","Back to tasks")} onClick={()=>setMobile(false)}><ArrowLeft size={18}/></button>
    {row&&batch?<button onClick={openRow}><FileSpreadsheet size={17}/>{batch.worksheet}　/　{rowText(row.source_row)}</button>:a?t("审批中心","Approval center"):t("工作区","Workspace")}
    <span className="of-fill"/>
    {selected&&<><button disabled={index===0} aria-label={t("上一条","Previous")} onClick={()=>choose(index-1)}><ChevronUp size={18}/></button>
    <button disabled={index===items.length-1} aria-label={t("下一条","Next")} onClick={()=>choose(index+1)}><ChevronDown size={18}/></button></>}
   </div>
   <div className="of-paper" key={selected?.key}>
    {selected?<><div className="of-title"><h2>{row?t("订单 ","Order "):""}{ref(selected)}</h2>{statusLabel(selected)}</div>
     <p className="of-meta">{row&&batch?[batch.target,batch.worksheet,rowText(row.source_row)].join("　/　"):String(a?.payload.display_name||a?.tool_name||"")}</p>
     {!ready&&<p role="alert" className="of-note">{noData}</p>}
     {(pending||row?.blocked||batch?.state==="FROZEN"&&row)&&<div className="of-note"><TriangleAlert size={17}/><span>
      {batch?.state==="FROZEN"&&t("批次已冻结。","Batch frozen. ")}
      {pending?t("订单可能已发送。请只读查账，不要重复提交或更换单号。","Order may have been sent. Check read-only. Do not retry or change the ID."):t("先核对批次中的未决项，审批不能解除冻结。","Check unresolved rows first. Approval cannot release a freeze.")}
     </span></div>}
     <dl>{amount(selected)&&line(t("金额","Amount"),<strong>¥{amount(selected)}</strong>)}
      {row&&batch?<>{line(t("客户编码","Customer"),row.raw.customer_id)}{line(t("订单日期","Order date"),row.raw.order_date)}{line(t("目标账套","Account"),batch.target)}
       {line(t("来源","Source"),batch.worksheet+"　/　"+rowText(row.source_row))}
       {(row.error||row.reason_code)&&line(t("原因","Reason"),orderText(lang,row.error||row.reason_code))}</>:
       a&&<>{line(t("目标","Target"),String(a.payload.vendor||a.payload.goal||a.payload.profile_id||"—"))}{line(t("原因","Reason"),a.reason)}</>}
     </dl>
     <div className="of-actions">
      {row&&<button className="of-primary" onClick={openRow}><Table2 size={16}/>{pending?t("定位原行并核对","Review source row"):t("在表格中查看","Show in sheet")}</button>}
      {status(selected)==="PENDING_APPROVAL"&&<button className="of-primary" onClick={()=>p.approve(a?.interrupt_id??(row&&batch?{batchId:batch.batch_id,sourceRow:row.source_row,businessId:row.order?.business_id??row.raw.business_id,target:batch.target}:undefined))}><Stamp size={16}/>{t("查看审批","Review approval")}</button>}
      <button onClick={p.help}>{t("使用教程","Tutorials")}</button>
     </div>
     <div className="of-tabs">{[t("核验记录","Verification"),t("来源详情","Source details"),t("协作分工","Roles")].map((s,i)=><button key={s} aria-pressed={part===i} onClick={()=>setPart(i)}>{s}</button>)}</div>
     {part===0?<dl>{line(t("业务状态","Business state"),orderText(lang,status(selected)))}
       {row&&<>{line(t("目标单号","Target ID"),row.erp_id)}{line(t("回执","Receipt"),row.receipt_ref)}{line(t("核验时间","Verified at"),row.verified_at)}{line(t("审计摘要","Audit digest"),row.evidence_ref)}</>}
       {p.dev&&line(t("运行编号","Run ID"),row?.run_id||a?.run_id)}{p.dev&&row&&line(t("动作编号","Action ID"),row.action_id)}</dl>:
      part===1?<dl>{row&&batch&&stats&&<>{line(t("批次编号","Batch ID"),batch.batch_id+" · r"+batch.revision)}
       {line(t("已核验 / 源行","Verified / rows"),stats.verified+" / "+batch.rows.length)}{line(t("本次新增","Created"),String(stats.created))}
       {line(t("结果副本","Workbook"),orderText(lang,batch.export_state))}</>}{a&&line(t("审批编号","Approval ID"),a.interrupt_id)}</dl>:
      <dl>{["Leader","Scout","Guardian","Runner","Auditor","Weaver"].map((v,i)=>line(v,t(["安排任务和检查点","识别目标与回执","裁决风险与许可","按许可执行","核验目标记录","生成隔离修复候选"][i],["Plan checkpoints","Inspect target and receipt","Check permits","Execute with permit","Verify records","Propose isolated repairs"][i])))}
      <p>{t("这里列出职责。实际参与情况请查看操作台事件。","Responsibilities only. See workspace events for actual activity.")}</p></dl>}
    </>:<>
      <h2>{!fresh?p.reviews.length?t("审批记录需复核","Review approval records"):noData:batch?t("当前批次","Current batch"):t("开始工作","Get started")}</h2>
      <p>{batch?batch.target+" · "+batch.worksheet+" · "+orderText(lang,batch.state):t("先选择要处理的任务。首次使用建议从本机练习开始。","Choose a task. Start with a local exercise if you are new.")}</p>
      <div className="of-links">
       {p.reviews.length>0&&<button onClick={()=>p.approve()}><Stamp/>{t("检查审批记录","Review approval records")}</button>}
       <button onClick={()=>p.orders(batch?{batchId:batch.batch_id}:undefined)}><FileSpreadsheet/>{batch?t("查看批次明细","View batch"):t("预检 Excel 订单","Preview Excel orders")}</button>
        {p.scope==="main" && <button onClick={()=>p.add("web")}><Globe/>{t("添加网页应用","Add web app")}</button>}
        {p.scope==="main" && <button onClick={()=>p.add("desktop")}><Monitor/>{t("添加桌面软件","Add desktop app")}</button>}
       <button onClick={p.help}><BookOpen/>{t("使用教程 · FormLab Pro","Tutorials · FormLab Pro")}</button>
      </div></>}
   </div>
  </section>
 </div>
}
