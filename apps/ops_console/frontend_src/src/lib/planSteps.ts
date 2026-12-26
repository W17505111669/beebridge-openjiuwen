import type {Lang, OrderBatch, OrderPreview} from "../types";
import {canStart} from "./orders.ts";

export type Template = "orders" | "shipping" | "contract" | "inventory" | "payment";
export type Op = "LOOKUP" | "GATE" | "OPEN" | "APPLY" | "NEXT" | "SAVE" | "WAIT" | "VERIFY" | "OUTPUT" | "HANDOFF";
export type PlanNode = {
  id:string; op:Op; action:string; window:"current"|"child"|"parent"; page:string;
  timeout_s:number; on_failure:"stop"|"manual";
};
export type Edge = {source:string; dest:string; when:"next"|"exists"|"conflict"|"denied"|"pending"};
export type Flow = {
  name:string; template:Template; target:string; max_rows:number; input_mapping:Record<string,string>;
  nodes:PlanNode[]; edges:Edge[];
};
export type PlanAction = Pick<PlanNode, "id"|"op"|"window"|"page"> & {
  template:Template; goal:string; fields:Record<string,string>;
};
export type PlanField = {
  key:string; label:string; en:string; kind:"text"|"date"|"amount"|"integer"|"choice"; options:string[];
};
export type PlanCatalog = {
  templates:Flow[]; actions:PlanAction[]; fields:Record<Template,PlanField[]>;
  targets:{id:string; label:string; templates:Template[]}[];
};
export type Issue = {node:string; code:string; message:string; en:string};
export type Validation = {ok:boolean; issues:Issue[]; paths:Op[][]};
export type Version = {
  revision:number; flow:Flow; plan_version:string; skill_version:string; created_at:string; published:boolean;
};
export type PlanRecord = {id:string; head:number; published:number; versions:Version[]};
export type PlanPreview = {
  token:string; allowed:boolean; reason:string; en:string; plan_version:string;
  steps:{node:string; target:string; page:string; goal:string; params:Record<string,string>; wait_s:number; on_failure:string}[];
  report?:Record<string,unknown>; order?:OrderPreview;
};
export type PlanRun = {plan_version:string} & (
  {kind:"orders"; batch:OrderBatch} | {kind:"desktop"; report:Record<string,unknown>}
);

export const published = (r:PlanRecord) => r.versions.find(v=>r.published>0 && v.revision===r.published && v.published===true);
export const latest = (r:PlanRecord) => r.versions.find(v=>v.revision===r.head)!;
export const isDesktop = (t:Template) => t!=="orders" && t!=="payment";

export function canConfirm(version:Version, preview:PlanPreview, catalog?:PlanCatalog, values?:Record<string,string>) {
  const {flow} = version;
  if (version.published!==true || !flow.target || !version.plan_version || preview.allowed!==true ||
      !/^[a-f0-9]{64}$/.test(preview.token) || preview.plan_version!==version.plan_version || !Array.isArray(preview.steps)) return false;
  if (flow.template==="orders") {
    return flow.target==="qa-orders" && !!preview.order && preview.steps.length===0 && preview.order.rows.length<=flow.max_rows &&
      canStart(preview.order,[flow.target]);
  }
  const report=preview.report;
  if (!catalog || !values || !isDesktop(flow.template) || preview.order || report?.status!=="DRY_RUN" ||
      report.profile_id!==flow.target || !catalog.targets?.some(a=>a.id===flow.target && a.templates.includes(flow.template)) ||
      typeof report.window_title!=="string" || !report.window_title.trim() ||
      (report.suggestions!=null && (!Array.isArray(report.suggestions)||report.suggestions.length)) ||
      !preview.steps.length || flow.nodes.filter(n=>n.action).length!==preview.steps.length) return false;
  const documentKey=flow.template==="shipping"?"shipment_no":flow.template==="contract"?"contract_no":"stock_no";
  if (!values[documentKey] || report.business_id!==values[documentKey])return false;
  if (report.workflow_steps!=null) {
    if(!Array.isArray(report.workflow_steps)||report.workflow_steps.length!==1)return false;
    const first=report.workflow_steps[0];
    if (first?.status!=="DRY_RUN" || first.business_id!==report.business_id || first.window_title!==report.window_title ||
        first.goal!==preview.steps[0]?.goal || first.plan_node!==preview.steps[0]?.node)return false;
  }
  const actions=catalog.actions.filter(a=>a.template===flow.template);
  if (actions.length!==preview.steps.length)return false;
  const consumed=new Set<string>();
  let i=0;
  const matches=flow.nodes.every((n,index)=>{
    if(!n.action)return true;
    const action=actions[i];
    const step=preview.steps[i++],before=flow.nodes[index-1];
    if (action.id!==n.action || action.op!==n.op || action.goal!==step?.goal || action.window!==n.window ||
        action.page!==n.page || !step.params || typeof step.params!=="object" || Array.isArray(step.params))return false;
    const inputs=Object.entries(action.fields).filter(([k])=>
      !(flow.template==="contract" && values.delivery_mode==="客户自提" && k==="address"));
    if(Object.keys(step.params).length!==inputs.length)return false;
    for(const [key,control] of inputs){
      if(!Object.hasOwn(values,key) || !values[key] || step.params[control]!==values[key])return false;
      consumed.add(key);
    }
    return n.id===step?.node && n.window===step.target && n.page===step.page && n.on_failure===step.on_failure &&
      step.wait_s===(before?.op==="WAIT" ? before.timeout_s : 0);
  });
  return matches && consumed.size===Object.keys(values).length;
}

// Only structural edits rebuild edges. Imported edges must pass validation as received.
export function withNodes(flow:Flow, nodes:PlanNode[]):Flow {
  const edges:Edge[] = nodes.slice(1).map((n,i)=>({source:nodes[i].id,dest:n.id,when:"next"}));
  const end = nodes.find(n=>n.op==="OUTPUT");
  if (end) {
    for (const n of nodes) {
      const routes:Edge["when"][] = n.op==="LOOKUP" ? ["exists","conflict"] : n.op==="GATE" ? ["denied","pending"] : [];
      for (const when of routes) edges.push({source:n.id,dest:end.id,when});
    }
  }
  return {...flow,nodes,edges};
}

export function moveNode(flow:Flow, from:number, to:number) {
  if (from===to || !flow.nodes[from] || !flow.nodes[to]) return flow;
  const nodes = flow.nodes.slice();
  nodes.splice(to,0,...nodes.splice(from,1));
  return withNodes(flow,nodes);
}

export function addNode(flow:Flow, index:number, node:PlanNode) {
  let i=1;
  while (flow.nodes.some(n=>n.id==="n"+i)) i++;
  const nodes=flow.nodes.slice();
  nodes.splice(index,0,{...node,id:"n"+i});
  return withNodes(flow,nodes);
}

// Only server-checked structures may be downloaded. Never copy tokens, values, local targets or version metadata.
export function exportFlow(flow:Flow) {
  const {name,template,max_rows,input_mapping}=flow;
  return JSON.stringify({name,template,target:"",max_rows,input_mapping,
    nodes:flow.nodes.map(({id,op,action,window,page,timeout_s,on_failure})=>({id,op,action,window,page,timeout_s,on_failure})),
    edges:flow.edges.map(({source,dest,when})=>({source,dest,when}))},null,2);
}

export function importFlow(text:string,catalog:PlanCatalog):Flow {
  const data=JSON.parse(text);
  // The native parser validates syntax but silently keeps the last occurrence of a key.
  // Scan the valid input by object scope, decoding escapes before comparing key names.
  const scopes:Set<string>[]=[];
  for(const [token] of text.matchAll(/[{}]|"(?:\\.|[^"\\])*"\s*:?/g)){
    if(token==="{")scopes.push(new Set());
    else if(token==="}")scopes.pop();
    else if(token.endsWith(":")){
      const names=scopes.at(-1)!;
      const name=JSON.parse(token.slice(0,-1));
      if(names.has(name))throw new Error("Repeated workflow key");
      names.add(name);
    }
  }
  function exact(value:unknown, keys:string) {
    const expected=keys?keys.split(" "):[];
    if (typeof value!=="object" || !value || Array.isArray(value) || Object.keys(value).length!==expected.length ||
      !expected.every(k=>Object.hasOwn(value,k))) throw new Error("Unexpected fields");
  }
  exact(data,"name template target max_rows input_mapping nodes edges");
  const template=catalog.templates.find(f=>f.template===data.template);
  if (!template || data.target!=="" || !Array.isArray(data.nodes) || !Array.isArray(data.edges)) throw new Error("Invalid scope");
  exact(data.input_mapping,catalog.fields[template.template].map(f=>f.key).join(" "));
  if (!Object.values(data.input_mapping).every(v=>typeof v==="string")) throw new Error("Invalid mapping");
  for (const n of data.nodes) exact(n,"id op action window page timeout_s on_failure");
  for (const e of data.edges) exact(e,"source dest when");
  const expected=withNodes(data,data.nodes).edges;
  if (data.edges.length!==expected.length || expected.some(({source,dest,when},i)=>
    data.edges[i].source!==source || data.edges[i].dest!==dest || data.edges[i].when!==when)) throw new Error("Invalid routes");
  return data; // The server validates fields, action scope, limits and all paths before adoption.
}

export const translate = (lang:Lang)=>(zh:string,en:string)=>lang==="zh"?zh:en;

export function planText(lang:Lang) {
  const t=translate(lang);
  const op:Record<Op,string>={
    LOOKUP:t("登记与查重","Check for duplicates"), GATE:t("审批与许可","Approval and permit"),
    OPEN:t("打开子窗口","Open child window"), APPLY:t("应用并带回","Apply and return"),
    NEXT:t("填写并翻页","Fill and advance"), SAVE:t("填写并保存","Fill and save"),
    WAIT:t("等待就绪","Wait until ready"), VERIFY:t("独立核验","Verify independently"),
    OUTPUT:t("输出结果","Report outcome"), HANDOFF:t("交由人工处理","Hand off for review"),
  };
  const template:Record<Template,string>={
    orders:t("Excel 订单","Excel orders"), shipping:t("发运登记","Shipping"),
    contract:t("三页合同","Three-page contract"), inventory:t("库存盘点","Inventory count"),
    payment:t("模拟付款 · 仅人工","Payment · manual only"),
  };
  const windowName:Record<string,string>={
    current:t("当前窗口","Current window"),child:t("所属子窗","Child window"),parent:t("原父窗","Original parent"),
  };
  const when:Record<Edge["when"],string>={
    next:t("继续","Continue"), exists:t("已存在","Existing"), conflict:t("冲突","Conflict"),
    denied:t("驳回","Denied"), pending:t("待定","Pending"),
  };
  const failure=(n:PlanNode)=>n.on_failure==="manual"?t("停止并转人工","Stop for manual review"):t("停止","Stop");
  const scope=(n:PlanNode)=>[windowName[n.window],n.page].filter(Boolean).join(" · ");
  const action=(n:PlanNode,c:PlanCatalog)=>c.actions.find(a=>a.id===n.action);
  return {t,op,template,windowName,when,failure,scope,action};
}

export function planChanges(a:Flow,b:Flow,lang:Lang) {
  const {t,op,template,scope,failure,when}=planText(lang);
  const rows:{field:string; before:string; after:string}[]=[];
  function compare(field:string,before:string,after:string) {
    if (before!==after) rows.push({field,before,after});
  }
  compare(t("名称","Name"),a.name,b.name);
  compare(t("模板","Template"),template[a.template],template[b.template]);
  compare(t("目标","Target"),a.target,b.target);
  compare(t("行数上限","Row limit"),String(a.max_rows),String(b.max_rows));
  for (const k of new Set([...Object.keys(a.input_mapping),...Object.keys(b.input_mapping)]))
    compare(k,a.input_mapping[k],b.input_mapping[k]);
  function describe(n:PlanNode) {
    if (!n) return "";
    return [op[n.op],n.action,n.action&&scope(n),n.timeout_s?n.timeout_s+" s":"",failure(n),n.id].filter(Boolean).join(" · ");
  }
  for(let i=0;i<Math.max(a.nodes.length,b.nodes.length);i++)
    compare(t("步骤 ","Step ")+(i+1),describe(a.nodes[i]),describe(b.nodes[i]));
  // Consecutive edges are implicit in the step list. Include any deviations and all conditional exits.
  function routes(flow:Flow) {
    const table=new Map<string,string[]>();
    for (const edge of flow.edges) {
      const key=edge.source+" · "+when[edge.when];
      table.set(key,[...table.get(key)??[],edge.dest]);
    }
    for (const edge of withNodes(flow,flow.nodes).edges.filter(e=>e.when==="next")){
      const key=edge.source+" · "+when.next;
      const destinations=table.get(key);
      if(destinations?.length===1 && destinations[0]===edge.dest)table.delete(key);
      else if(!destinations)table.set(key,[t("缺少连线","Missing link")]);
    }
    return table;
  }
  const left=routes(a),right=routes(b);
  for(const key of new Set([...left.keys(),...right.keys()]))
    compare(key,left.get(key)?.sort().join(", ")??"",right.get(key)?.sort().join(", ")??"");
  return rows;
}
