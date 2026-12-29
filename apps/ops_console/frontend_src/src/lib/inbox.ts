import type { OrderBatch, OrderSummary, PendingInterrupt, UserRuntimeSettings } from "../types";
export type Row = OrderBatch["rows"][number];
export type Issue = {key:string; row?:Row; approval?:PendingInterrupt};
export type ReadState = "loading" | "ready" | "failed" | "degraded" | "mismatch";
export type Review = {interrupt_id:string;run_id:string;reason_code:string};

export function latestOnly(){
  let revision = 0;
  return async function read<T>(load:()=>Promise<T>,apply:(value:T)=>void,failed:()=>void){
    const request = ++revision;
    try {
      const value = await load();
      if (request === revision) apply(value);
    } catch {
      if (request === revision) failed();
    }
  };
}

export function readApprovals(data:{items:PendingInterrupt[];checkpointer_available?:boolean;review_required?:Review[]}){
  if (typeof data.checkpointer_available!=="boolean" || !Array.isArray(data.items) || data.items.some(x=>!x?.interrupt_id || !x.payload || !x.tool_name)
      || (data.review_required !== undefined && (!Array.isArray(data.review_required)||data.review_required.some(r=>!r?.interrupt_id||!r.reason_code||!r.run_id)))) throw new Error("Invalid queue");
  return {items:data.items,reviews:data.review_required ?? [],degraded:data.checkpointer_available===false};
}

export function batchSelection(items:OrderSummary[], wanted:string){
  const match=wanted?items.find(b=>b.batch_id===wanted):items[0];
  if(wanted&&!match)throw new Error("Selected batch missing");
  return match;
}
export function validateSnapshot(expected:OrderSummary,next:OrderBatch){
  if(expected.batch_id!==next.batch_id||next.revision<expected.revision)throw new Error("Stale batch");
  return next;
}
// The global queue and the current workbook arrive independently. Never infer an
// authoritative count by adding, subtracting or replacing records from one feed.
export function queueState(global:ReadState, workbook:ReadState, synced:boolean):ReadState{
  if(global!=="ready") return global;
  // A valid global view cannot authorize the UI to rely on an obsolete local workbook.
  // Mismatch guards batch decisions only. Web and desktop rely on their own approvals.
  if (workbook !== "ready") return workbook==="loading" ? "loading" : "failed";
  return synced ? "ready" : "mismatch";
}

export function approvalBadgeCurrent(batch:OrderBatch|null, pending:PendingInterrupt[]){
  if(!batch)return true;
  const here=pending.filter(p=>p.tool_name==="erp.create_order"&&p.payload.batch_id===batch.batch_id);
  const rows=batch.rows.filter(r=>r.business_state==="PENDING_APPROVAL");
  return rows.length===here.length&&rows.every(r=>!!findApproval({
    batchId:batch.batch_id,sourceRow:r.source_row,target:batch.target,
    businessId:r.order?.business_id??r.raw.business_id
  },here));
}

export function batchStats(batch:OrderBatch|null) {
  if (!batch) return null;
  const verified=batch.rows.filter(r=>r.business_state==="VERIFIED");
  return {verified:verified.length,created:verified.filter(r=>r.disposition==="CREATED").length,
    unresolved:batch.rows.filter(r=>["UNVERIFIED","SENDING"].includes(r.business_state)).length};
}

export type ApprovalFocus = string | {batchId:string;sourceRow:number;businessId:string;target:string};
export function findApproval(focus:ApprovalFocus, pending:PendingInterrupt[]){
  const found=pending.filter(p=>typeof focus==="string"?p.interrupt_id===focus:
    p.tool_name==="erp.create_order" && p.payload.batch_id===focus.batchId &&
    p.payload.source_row===focus.sourceRow && p.payload.business_id===focus.businessId &&
    p.payload.profile_id===focus.target);
  return found.length===1?found[0]:undefined;
}
export function editedSettings(before:UserRuntimeSettings, draft:UserRuntimeSettings):Partial<UserRuntimeSettings> {
  return Object.fromEntries(Object.entries(draft).filter(([k,v])=>v!==before[k as keyof UserRuntimeSettings]));
}

// Never join on order number alone. Another batch or account can have the same reference.
export function buildQueue(batch: OrderBatch|null, pending:PendingInterrupt[]):Issue[]{
  const remaining=new Set(pending);
  const issues:Issue[]=[];
  const order=["UNVERIFIED","SENDING","PENDING_APPROVAL","REVIEW_REQUIRED","INVALID","FAILED","APPROVED_NOT_EXECUTED"];
  if(batch) for(const row of batch.rows){
    if(!row.blocked && !order.includes(row.business_state)) continue;
    const approval=row.business_state==="PENDING_APPROVAL"?findApproval({batchId:batch.batch_id,
      sourceRow:row.source_row,businessId:row.order?.business_id??row.raw.business_id,target:batch.target},pending):undefined;
    if(approval) remaining.delete(approval);
    issues.push({key:batch.batch_id+":"+row.source_row,row,approval});
  }
  for(const approval of remaining) issues.push({key:"approval:"+approval.interrupt_id,approval});
  const rank=(i:Issue)=>i.row?.blocked?-1:order.indexOf(i.row?.business_state??"PENDING_APPROVAL");
  return issues.sort((a,b)=>rank(a)-rank(b));
}
