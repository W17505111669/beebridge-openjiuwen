import type {Version} from "./planSteps";

export const keys=["shipment_no","recipient","city","carrier","tracking_no"] as const;
export const options={city:["苏州","宁波","杭州","上海","南京"],carrier:["东海物流","晨星运输"]};
type Key=typeof keys[number];
export type Values=Record<Key,string>;
type Mode="fill"|"submit";
export type TransferInput={mode:Mode} & (
  {source:"manual";values:Values} |
  {source:"desktop"|"web";all_rows:boolean} |
  {source:"excel";worksheet:string;include_hidden:boolean;file:File}
);
export type TransferCommand="pause"|"resume"|"reconcile";

function invalid():never {throw new Error("Inconsistent shipment response")}
function ensure(ok:boolean):asserts ok {if (!ok) invalid()}
const record=(v:unknown)=>v && typeof v==="object" && !Array.isArray(v)?v as Record<string,unknown>:invalid();
const list=(v:unknown):unknown[]=>Array.isArray(v)?v:invalid();
const text=(v:unknown)=>typeof v==="string"?v:invalid();
const required=(v:unknown)=>text(v).trim()?text(v):invalid();
const positive=(v:unknown)=>typeof v==="number" && Number.isSafeInteger(v) && v>0?v:invalid();
function choice<const T extends string>(v:unknown,...allowed:T[]) {
  return allowed.find(k=>v===k)??invalid();
}
export function transferId(v:unknown) {
  return typeof v==="string" && /^[0-9a-f]{32}$/.test(v)?v:invalid();
}
function five(raw:unknown,read:(v:unknown)=>string):Values {
  const fields=record(raw);
  ensure(Object.keys(fields).length===keys.length);
  return Object.fromEntries(keys.map(k=>[k,read(fields[k])])) as Values;
}
function equal(a:Values,b:Values) {
  return keys.every(k=>a[k]===b[k]);
}

export function readTransferInput(form:FormData):TransferInput {
  const mode=choice(form.get("mode"),"fill","submit");
  const source=choice(form.get("source"),"manual","desktop","web","excel");
  if(source==="manual")return {source,mode,values:Object.fromEntries(keys.map(k=>[k,text(form.get(k))])) as Values};
  if(source==="excel") {
    const file=form.get("file");
    if(!(file instanceof File))invalid();
    return {source,mode,file,worksheet:required(form.get("worksheet")),include_hidden:form.has("include_hidden")};
  }
  return {source,mode,all_rows:form.has("all_rows")};
}

function sameInput(a:TransferInput,b:TransferInput) {
  if(a.mode!==b.mode || a.source!==b.source)return false;
  if(a.source==="manual")return b.source==="manual" && equal(a.values,b.values);
  if(a.source==="excel")return b.source==="excel" && a.file===b.file &&
    a.worksheet===b.worksheet && a.include_hidden===b.include_hidden;
  return "all_rows" in b && a.all_rows===b.all_rows;
}

export function transferPayload(id:string,revision:number,input:TransferInput) {
  const {source,mode}=input;
  if(source==="excel"){
    const body=new FormData();
    body.set("file",input.file);
    body.set("id",id);
    body.set("revision",String(revision));
    body.set("mode",mode);
    body.set("worksheet",input.worksheet);
    body.set("include_hidden",String(input.include_hidden));
    return body;
  }
  const scope={id,revision,source,mode};
  return source==="manual"?{...scope,values:Object.fromEntries(keys.map(k=>[k,input.values[k]]))}:
    {...scope,all_rows:input.all_rows};
}

function parseRow(raw:unknown) {
  const r=record(raw);
  const status=choice(r.status,"READY","EXISTING","REUSED","CONFLICT","BLOCKED","EXCLUDED","RUNNING",
    "HANDOFF","UNVERIFIED","VERIFIED","REVIEW_REQUIRED","INPUT_UNVERIFIED");
  const fields=five(r.fields,s=>choice(s,"ATTEMPTED","MATCH","DIFFERENT","UNKNOWN","NOT_STARTED"));
  const values=five(r.values,text);
  if(status==="EXCLUDED") ensure(keys.every(k=>!values[k]));
  return {line:positive(r.line),values,status,fields,reason:text(r.reason),ticket:text(r.ticket),
    actions:list(r.actions).map(required),audit_sha256:text(r.audit_sha256)};
}
function reference(d:Record<string,unknown>) {
  return {id:transferId(d.id),revision:positive(d.revision),source:choice(d.source,"manual","desktop","web","excel"),
    mode:choice(d.mode,"fill","submit")};
}
function snapshot(d:Record<string,unknown>) {
  const rows=list(d.rows).map(parseRow);
  ensure(rows.length>0 && rows.length<=1000 && new Set(rows.map(r=>r.line)).size===rows.length);
  return {...reference(d),plan_version:required(d.plan_version),account:required(d.account),
    source_revision:required(d.source_revision),window_title:required(d.window_title),reason:text(d.reason),rows};
}
function header(d:Record<string,unknown>) {
  return {batch_id:transferId(d.batch_id),state:choice(d.state,"RUNNING","PAUSED","FROZEN","HANDOFF","FINISHED")};
}

export function parseTransferList(raw:unknown) {
  return list(record(raw).items).map(record).map(d=>({...reference(d),...header(d),count:positive(d.count)}));
}
export function parseTransferPreview(raw:unknown) {
  const d=record(raw);
  return {...snapshot(d),token:text(d.token),allowed:d.allowed===true,current:five(d.current,text),hidden:list(d.hidden).map(positive)};
}
export function parseTransferBatch(raw:unknown,bid?:string,original?:ReturnType<typeof snapshot>) {
  const d=record(raw);
  const result={...snapshot(d),...header(d),
    allowed_actions:list(d.allowed_actions).map(a=>choice(a,"export","pause","resume","reconcile"))};
  if(bid)ensure(result.batch_id===bid);
  if(original) {
    const fixed=["id","revision","plan_version","source","mode","account","source_revision","window_title"] as const;
    ensure(fixed.every(k=>original[k]===result[k]) && result.rows.length===original.rows.length &&
      result.rows.every((row,i)=>row.line===original.rows[i].line && equal(row.values,original.rows[i].values)));
  }
  const seen=new Set<string>(), repeated=new Set<string>();
  const refs=(row:typeof result.rows[number])=>[
    ...row.actions.map(a=>"action/"+a), "ticket/"+row.ticket, "seal/"+row.audit_sha256,
    "shipment/"+row.values.shipment_no.toUpperCase(),
  ];
  for(const row of result.rows) {
    if(row.status!=="VERIFIED")continue;
    for(const ref of refs(row)) {
      if(seen.has(ref))repeated.add(ref);
      seen.add(ref);
    }
  }
  for(const row of result.rows) {
    if(row.status!=="VERIFIED")continue;
    // A returned ticket alone is no proof. A manual posting has no automatic save action.
    const manual=result.mode==="fill";
    if(refs(row).some(k=>repeated.has(k)) || !row.ticket || !/^sha256:[0-9a-f]{64}$/.test(row.audit_sha256) || row.actions.length!==(manual?2:3) ||
      (manual?row.reason!=="MANUAL":!!row.reason) || keys.some(k=>row.fields[k]!=="MATCH" || !row.values[k])) {
      row.status="UNVERIFIED";row.reason="UNCERTAIN";
    }
  }
  return result;
}
export type TransferPreview=ReturnType<typeof parseTransferPreview>;
export type TransferBatch=ReturnType<typeof parseTransferBatch>;
export type TransferSummary=ReturnType<typeof parseTransferList>[number];
export type TransferRow=ReturnType<typeof parseRow>;

export function canTransfer({id,version}:{id:string;version:Version},p:TransferPreview,saved:TransferInput,live:TransferInput) {
  if(!sameInput(saved,live) || !version.published || version.flow.template!=="shipping" ||
     version.flow.target!=="dispatch-lab" || p.window_title!=="发运工作台 B · 隔离练习" ||
     !p.allowed || p.reason || !/^[a-f0-9]{64}$/.test(p.token) || p.id!==id || p.revision!==version.revision ||
     p.plan_version!==version.plan_version || p.mode!==saved.mode || p.source!==saved.source ||
     keys.some(k=>p.current[k]) || !p.rows.some(r=>r.status==="READY"))return false;
  if(saved.source==="excel"){
    if(p.account!==saved.worksheet || p.rows.some(r=>r.line<2 ||
        (r.status==="EXCLUDED")!==(!saved.include_hidden && p.hidden.includes(r.line))))return false;
  } else {
    const count=saved.source!=="manual" && saved.all_rows ? 10 : 1;
    if(p.hidden.length || p.rows.length!==count || p.rows.some((r,i)=>r.line!==i+1 || r.status==="EXCLUDED"))return false;
    if(saved.source==="manual" && !equal(saved.values,p.rows[0].values))return false;
  }
  const included=p.rows.filter(r=>r.status!=="EXCLUDED");
  if(p.mode==="fill" && included.length!==1)return false;
  const seen=new Map<string,Values>();
  return included.every(({status,reason,values:v,ticket,actions,fields})=>{
    if(actions.length || keys.some(k=>!v[k].trim() || fields[k]!=="NOT_STARTED") ||
        !/^[A-Z0-9][A-Z0-9_-]{0,47}$/.test(v.shipment_no) ||
        !options.city.includes(v.city) || !options.carrier.includes(v.carrier))return false;
    const first=seen.get(v.shipment_no);
    if(first)return status==="REUSED" && reason==="DUPLICATE" && equal(first,v);
    seen.set(v.shipment_no,v);
    return !reason && (status==="READY" && !ticket || status==="EXISTING" && !!ticket);
  });
}

export function mayAct(batch:TransferBatch,action:TransferCommand|"export") {
  if(!batch.allowed_actions.includes(action))return false;
  if(action==="pause")return batch.state==="RUNNING";
  if(action==="resume")return batch.state==="PAUSED" && !batch.reason &&
    batch.rows.some(r=>r.status==="READY") &&
    batch.rows.every(r=>["READY","VERIFIED","EXISTING","REUSED","EXCLUDED"].includes(r.status));
  return action==="export" || action==="reconcile" && ["RUNNING","HANDOFF","FROZEN"].includes(batch.state);
}
