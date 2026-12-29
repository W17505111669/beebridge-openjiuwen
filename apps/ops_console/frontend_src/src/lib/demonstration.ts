import {api,ApiError} from "./api.ts";
import {importFlow, type Flow, type PlanCatalog, type PlanNode, type Validation} from "./planSteps.ts";

export type DemoMode="step"|"continuous";
export type DemoOp="arm"|"confirm"|"pause"|"resume"|"finish"|"split"|"merge"|"undo";
export type DemoField="shipment_no"|"recipient"|"city"|"carrier"|"tracking_no";
export type DemoAction=DemoField|"ship_open"|"ship_apply";
export type DemoStep={
  action:"fill"|"ship_open"|"ship_apply"; fields:DemoField[]; window:"current"|"child"; confirmed:boolean;
};
export type Demo={
  token:string; mode:DemoMode; revision:number; steps:DemoStep[];
  state:"ready"|"armed"|"recording"|"confirm"|"review"|"paused"|"blocked";
  expected:DemoAction|"";
  reason:""|"focus"|"paused"|"timeout"|"gap"|"target"|"unsafe"|"incomplete";
  can_undo:boolean; can_resume:boolean;
};

export const sequence:DemoAction[]=["shipment_no","recipient","city","ship_open","carrier","tracking_no","ship_apply"];
const fields=sequence.filter(a=>a!=="ship_open" && a!=="ship_apply");

// Keep only the protocol's structural vocabulary. Never surface window text or arbitrary errors.
export function validDemo(d:Demo,previous?:Demo) {
  return !!d && Object.keys(d).length===9 && typeof d.token==="string" && /^[a-f0-9]{64}$/.test(d.token) &&
    ["step","continuous"].includes(d.mode) && Number.isSafeInteger(d.revision) && d.revision>0 &&
    (!previous || d.token===previous.token && d.mode===previous.mode && d.revision>=previous.revision) &&
    ["ready","armed","recording","confirm","review","paused","blocked"].includes(d.state) &&
    ["","focus","paused","timeout","gap","target","unsafe","incomplete"].includes(d.reason) &&
    (d.expected==="" || sequence.includes(d.expected)) &&
    typeof d.can_undo==="boolean" && typeof d.can_resume==="boolean" &&
    Array.isArray(d.steps) && d.steps.length<=sequence.length && d.steps.every(step=>
      !!step && Object.keys(step).length===4 && typeof step.confirmed==="boolean" &&
      ["current","child"].includes(step.window) && Array.isArray(step.fields) &&
      (step.action==="fill" ? step.fields.length>0 && step.fields.length<=3 && step.fields.every(field=>fields.includes(field))
        : ["ship_open","ship_apply"].includes(step.action) && step.fields.length===0));
}

export function canReview(d:Demo) {
  if (!validDemo(d) || d.state!=="review" || d.expected || d.reason) return false;
  let i=0;
  for (const step of d.steps) {
    if (!step.confirmed || step.window!==(i<4?"current":"child")) return false;
    for (const action of step.action==="fill" ? step.fields : [step.action]) {
      if (sequence[i++]!==action) return false;
    }
  }
  return i===sequence.length;
}

export type DemoView={demo?:Demo;busy:boolean;error?:"start"|"stale"|"lost"|"expired"};

// Only the catalog template plus the two declared readiness waits belongs in the editor.
export function reviewedFlow(result:Validation & {flow:Flow},catalog:PlanCatalog) {
  const template=catalog.templates.find(f=>f.template==="shipping");
  const flow=importFlow(JSON.stringify(result.flow),catalog);
  if (!template || flow.template!=="shipping" || flow.name!==template.name || flow.max_rows!==1 ||
    result.ok!==false || result.issues.length!==1 || result.issues[0].code!=="target_required" ||
    !Object.entries(template.input_mapping).every(([k,v])=>flow.input_mapping[k]===v)) throw new Error();
  const expected:PlanNode[]=[];
  for (const node of template.nodes) {
    if (node.op==="APPLY" || node.op==="SAVE") {
      expected.push({id:"wait_"+node.id,op:"WAIT",window:"current",action:"",page:"",timeout_s:5,on_failure:"stop"});
    }
    expected.push(node);
  }
  if (flow.nodes.length!==expected.length || expected.some((n,i)=>
    Object.entries(n).some(([field,value])=>flow.nodes[i][field as keyof PlanNode]!==value))) throw new Error();
  return flow;
}

// Each modal has a single owner. A user command supersedes any read already in flight.
export function demoSession(notify:(view:DemoView)=>void) {
  let demo:Demo|undefined, error:DemoView["error"];
  let busy=false, polling=false, closed=false, epoch=0;
  const emit=()=>{if(!closed)notify({demo,busy,error})};
  function discard(token:string) {
    if (/^[a-f0-9]{64}$/.test(token)) void api.demoDiscard(token).catch(()=>{});
  }
  function dispose() {
    if (closed) return;
    closed=true;
    if (demo) discard(demo.token);
    demo=undefined;
  }
  function receive(next:Demo) {
    if (!validDemo(next,demo)) throw new Error();
    if (demo?.revision===next.revision && JSON.stringify(demo)!==JSON.stringify(next)) throw new Error();
    demo=next;
    error=undefined;
  }
  async function refresh() {
    if (closed || !demo || busy || polling) return;
    const before=epoch;
    polling=true;
    try {
      const next=await api.demoStatus(demo.token);
      if (!closed && before===epoch) receive(next);
    } catch (failure) {
      if (before!==epoch || closed) return;
      if (failure instanceof ApiError && failure.status===409) {
        demo=undefined;
        error="expired";
      } else error="lost";
    } finally {
      polling=false;
      if (before===epoch) emit();
    }
  }
  async function change(source:Demo|undefined,perform:()=>Promise<void>) {
    if (closed || busy || error || source?.token!==demo?.token || source?.revision!==demo?.revision) return;
    epoch++;
    busy=true;
    emit();
    try {await perform()}
    catch {error=source?"stale":"start"}
    finally {busy=false;emit()}
  }
  function start(mode:DemoMode) {
    return change(undefined,async()=>{
      const next=await api.demoStart(mode);
      if (closed || !validDemo(next) || next.mode!==mode) {
        if (next?.token) discard(next.token);
        throw new Error();
      }
      receive(next);
    });
  }
  function command(source:Demo,op:DemoOp,index?:number) {
    return change(source,async()=>{
      const next=await api.demoCommand(source,op,index);
      if (!closed) receive(next);
    });
  }
  function draft(source:Demo,reviewed:boolean,declared:boolean,catalog:PlanCatalog,accept:(flow:Flow)=>void) {
    if (!reviewed || !declared || !canReview(source)) return;
    return change(source,async()=>{
      const flow=reviewedFlow(await api.demoDraft(source),catalog);
      if (closed) return;
      closed=true; // Successful draft generation already consumed the token.
      demo=undefined;
      accept(flow);
    });
  }
  return {start,refresh,command,dispose,draft};
}
