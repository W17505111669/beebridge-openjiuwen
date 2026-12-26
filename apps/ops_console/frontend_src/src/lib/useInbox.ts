import {useCallback, useEffect, useMemo, useRef, useState} from "react";
import {api} from "./api";
import {queueState,approvalBadgeCurrent,buildQueue,batchSelection,validateSnapshot,latestOnly,readApprovals,type ReadState,type Review} from "./inbox";
import type {NavSection,OrderBatch,OrderSummary,PendingInterrupt} from "../types";

export function useInbox(auth:boolean,nav:NavSection,allowOrders:boolean){
 const [pending,setPending]=useState<PendingInterrupt[]>([]);
 const [state,setState]=useState<ReadState>("loading");
 const [batchState,setBatchState]=useState<ReadState>("loading");
 const [reviews,setReviews]=useState<Review[]>([]);
 const [recent,setRecent]=useState<OrderSummary[]>([]);
 const [batch,setBatch]=useState<OrderBatch|null>(null);
 const chosen=useRef(sessionStorage.getItem("beebridge_order_batch")??"");
 const load=useMemo(latestOnly,[]),lookup=useMemo(latestOnly,[]);
 const refresh=useCallback((enter=false)=>{
   if(enter)setState("loading");
   return load(async()=>readApprovals(await api.getApprovals()),r=>{
     setPending(r.items);setReviews(r.reviews);setState(r.degraded?"degraded":"ready");
   },()=>setState("failed"));
 },[load]);
 const previousApprovals=useRef("");
 const received=useCallback((next:OrderBatch)=>{
   const signature=JSON.stringify([next.batch_id,...next.rows.filter(r=>r.business_state==="PENDING_APPROVAL").map(r=>r.source_row)]);
   if(signature!==previousApprovals.current){
     previousApprovals.current=signature;
     void refresh(true);
   }
   chosen.current=next.batch_id;
   setBatch(old=>old?.batch_id===next.batch_id&&old.revision>next.revision?old:next);
   setRecent(old=>[next,...old.filter(x=>x.batch_id!==next.batch_id)]);
   setBatchState("ready");
 },[refresh]);
 const reload=useCallback((selected?:string,enter=false)=>{
   if(!allowOrders){setBatch(null);setRecent([]);setBatchState("ready");return Promise.resolve()}
   if(enter||selected)setBatchState("loading");
   if(selected){chosen.current=selected;setBatch(null)}
   const wanted=chosen.current;
   return lookup(async()=>{
     const items=await api.orderBatches();
     const expected=batchSelection(items,wanted);
     const next=expected?validateSnapshot(expected,await api.orderBatch(expected.batch_id)):null;
     return {items,next};
   },({items,next})=>{
     if(wanted!==chosen.current)return;
     setRecent(items);
     setBatch(old=>old&&next&&old.batch_id===next.batch_id&&old.revision>next.revision?old:next);
     if(next)chosen.current=next.batch_id;
     setBatchState("ready");
   },()=>setBatchState("failed"));
 },[lookup,allowOrders]);
 useEffect(()=>{
  if(!auth)return;
  const check=(entry=false)=>{
   if(document.hidden&&!entry)return;
   void refresh(entry);
   if(nav==="inbox"||nav==="approvals"||entry&&nav!=="orders")void reload(undefined,entry);
  };
  check(true);
  const visible=()=>{if(!document.hidden)check(true)};
  const timer=window.setInterval(()=>check(),nav==="inbox"||nav==="approvals"?10000:30000);
  document.addEventListener("visibilitychange",visible);
  return ()=>{window.clearInterval(timer);document.removeEventListener("visibilitychange",visible)};
 },[auth,nav,refresh,reload]);
 const items=useMemo(()=>buildQueue(batch,pending),[batch,pending]);
 const synced=useMemo(()=>approvalBadgeCurrent(batch,pending),[batch,pending]);
 // Only reconcile a successful global read. A failed read must keep its own warning.
 const effective=queueState(state,batchState,synced);
 return {pending,state:effective,batchState,reviews,batch,recent,refresh,reload,received,items};
}
