import {after,test} from "node:test";
import assert from "node:assert/strict";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {createServer} from "vite";
import {fileURLToPath} from "node:url";
import {withNodes} from "../src/lib/planSteps.ts";

const server=await createServer({root:fileURLToPath(new URL("../",import.meta.url)),configFile:false,
  server:{middlewareMode:true,hmr:false,watch:null},optimizeDeps:{noDiscovery:true}});
after(()=>server.close());
test("workflow lessons point to the shipped order, recording and transfer exercises",async()=>{
  const {guideLessons}=await import("../src/flash/tutorial-lessons.js");
  for(const lang of ["zh","en"]) {
    const lessons=guideLessons(lang);
    for (const [id,n] of [["flows",14],["record",15],["transfer",16]]) {
      const page=lessons.find(x=>x.id===id);
      assert.ok(JSON.stringify(page).includes("Start-D"+n+"-Practice.cmd"),id);
    }
  }
});
async function html(name,props) {
  const m=await server.ssrLoadModule("/src/components/"+name+".tsx");
  return renderToStaticMarkup(createElement(m[name],{lang:"zh",...props}));
}
const nodes=["LOOKUP","GATE","SAVE","VERIFY","OUTPUT"].map(op=>({
  id:op.toLowerCase(),op,action:op==="SAVE"?"order_save":"",window:"current",page:"",on_failure:"stop",timeout_s:0
}));
const flow=withNodes({name:"Released plan",template:"orders",input_mapping:{customer_id:"客户编码"},target:"qa-orders",max_rows:100},nodes);
const version={revision:1,flow,plan_version:"plan",published:true};
const draft={revision:2,flow:{...flow,name:"Internal draft"},published:false};
const record={id:"one",head:2,published:1,versions:[version,draft]};
const catalog={templates:[flow],actions:[{id:"order_save",goal:"创建订单",fields:{customer_id:"客户编码"}}],
  fields:{orders:[{key:"customer_id",label:"客户编码",en:"Customer ID"}],payment:[]},
  targets:[{id:"qa-orders",label:"Demo",templates:["orders"]}]};

test("business mode shows only released definitions and requires a preview first",async()=>{
  for(const lang of ["zh","en"]){
    const page=await html("PlanLibrary",{records:[record],catalog,lang});
    assert.match(page,/Released plan/);
    assert.doesNotMatch(page,/Internal draft|plan-save|plan-publish|plan-run|plan-confirm/);
    assert.match(page,/name="file"/);
    assert.match(page,/plan-preview/);
    assert.match(page,lang==="zh"?/只读预览/:/Read-only preview/);
  }
});

test("empty business view points to existing developer preferences without revealing drafts",async()=>{
  const page=await html("PlanLibrary",{records:[{...record,published:0}],catalog,dev:false});
  assert.match(page,/开发者与诊断/);
  assert.doesNotMatch(page,/Released plan|Internal draft|plan-run/);
});

test("the isolated workflow pilot uses the dedicated development launcher",async()=>{
  const page=await html("PlanEditor",{catalog:{...catalog,targets:[]},records:[]});
  assert.match(page,/tests\/manual\/Start-D14-Practice\.cmd/);
  assert.doesNotMatch(page,/Start-Orders/);
});
const labels={shipment_no:"发运单号",recipient:"收货人",city:"收货地",carrier:"承运商",tracking_no:"运单号"};
const shipping={...flow,template:"shipping",name:"Shipping plan",target:"dispatch-lab",max_rows:1,input_mapping:labels};
const shippingCatalog={...catalog,templates:[shipping],fields:{shipping:Object.entries(labels).map(([key,label])=>({key,label,en:key}))},
  targets:[{id:"dispatch-lab",label:"发运工作台 B · 隔离练习",templates:["shipping"]}]};
const shipment={shipment_no:"DO-26019",recipient:"星洲实验室",city:"苏州",carrier:"东海物流",tracking_no:"0000428901"};
const uniform=value=>Object.fromEntries(Object.keys(shipment).map(k=>[k,value]));
const transferRow={line:4,status:"READY",values:shipment,fields:uniform("NOT_STARTED"),ticket:"",audit_sha256:"",reason:"",actions:[]};
const snapshot={id:"one",revision:1,plan_version:"plan",source:"excel",mode:"submit",source_revision:"source-version",account:"发运",
  window_title:"发运工作台 B · 隔离练习",reason:"",rows:[transferRow]};
async function transferHtml(name,props) {
  const m=await server.ssrLoadModule("/src/components/TransferPane.tsx");
  return renderToStaticMarkup(createElement(m[name],{lang:"zh",mapping:labels,...props}));
}
test("English shipment totals distinguish one row from multiple rows",async()=>{
  for(const count of [1,2]){
    const rows=Array.from({length:count},(_,i)=>({...transferRow,line:i+1}));
    const review=await transferHtml("TransferReview",{lang:"en",allow:true,confirmed:false,
      preview:{...snapshot,rows,hidden:[],current:uniform("")}});
    const recent=await transferHtml("TransferHistory",{lang:"en",id:"one",
      items:[{...snapshot,count,batch_id:"recent",state:"FINISHED"}]});
    for(const page of [review,recent])assert.match(page,count===1?/1 row\b/:/2 rows\b/);
    assert.match(review,count===1?/Submit 1 shipment to B/:/Submit 2 shipments to B/);
  }
});
test("preview shows the source, target, current and proposed values, and explicit confirmation only when allowed",async()=>{
  const preview={...snapshot,current:{...uniform(""),tracking_no:"old-value"},hidden:[7],allowed:false,reason:"PENDING"};
  for(const lang of ["zh","en"]) {
    const blocked=await transferHtml("TransferReview",{lang,preview,allow:false});
    for(const v of ["source-version","发运工作台 B","old-value",...Object.values(shipment)])assert.ok(blocked.includes(v),v);
    assert.doesNotMatch(blocked,/transfer-confirm|transfer-run/);
    const page=await transferHtml("TransferReview",{lang,preview:{...preview,current:uniform(""),reason:"",allowed:true},
      allow:true,confirmed:false});
    assert.match(page,/transfer-confirm/);
    assert.match(page,/transfer-run" disabled/);
    assert.match(page,lang==="zh"?/隐藏行/:/Hidden rows/);
  }
});
test("a frozen partial row keeps all five readback states, checks and safe next steps in both languages",async()=>{
  const fields={shipment_no:"MATCH",recipient:"DIFFERENT",city:"UNKNOWN",carrier:"ATTEMPTED",tracking_no:"NOT_STARTED"};
  const batch={...snapshot,batch_id:"batch",state:"FROZEN",reason:"SOURCE_CHANGED",allowed_actions:["reconcile","export"],
    rows:[{...transferRow,status:"INPUT_UNVERIFIED",reason:"SOURCE_CHANGED",fields,ticket:"ticket-id",actions:["act-id"],audit_sha256:"evidence-id"}]};
  for(const lang of ["zh","en"]) {
    const page=await transferHtml("TransferResults",{batch,lang});
    for(const v of ["transfer-row-4","act-id","evidence-id","ticket-id","transfer-reconcile","transfer-export",
      ...Object.values(fields)])assert.ok(page.includes(v),v);
    assert.match(page,lang==="zh"?/待核实/:/unverified/i);
    assert.match(page,lang==="zh"?/勿重投/:/do not resubmit/i);
    assert.doesNotMatch(page,/transfer-run|transfer-resume|transfer-pause/);
    const stale=await transferHtml("TransferResults",{batch,lang,stale:true});
    assert.doesNotMatch(stale,/transfer-reconcile|transfer-resume|transfer-pause/);
  }
});
test("queue end is not a successful save, and running progress tracks the actual active row and attempts",async()=>{
  const batch={...snapshot,batch_id:"batch",state:"FINISHED",allowed_actions:["export"],
    rows:[{...transferRow,status:"UNVERIFIED"}]};
  const end=await transferHtml("TransferResults",{batch,lang:"en"});
  assert.match(end,/unverified/i);
  assert.doesNotMatch(end,/success|transfer-resume|transfer-pause/i);
  const progress={...batch,state:"RUNNING",allowed_actions:["pause"],rows:[
    {...transferRow,line:3,status:"EXISTING"},{...transferRow,status:"RUNNING",actions:["one","two"]}]};
  const running=await transferHtml("TransferResults",{batch:progress,lang:"en"});
  assert.match(running,/transfer-pause/);
  assert.match(running,/data-state="RUNNING"/);
  assert.match(running,/data-testid="transfer-row-4"[^>]*aria-pressed="true"/);
  assert.doesNotMatch(running,/transfer-export|transfer-resume/);
});
test("a workflow can reopen its earlier batches without exposing unrelated records or a write button",async()=>{
  const history={id:"one",revision:1,batch_id:"previous",source:"desktop",mode:"fill",state:"HANDOFF",count:1};
  const page=await transferHtml("TransferHistory",{id:"one",lang:"en",items:[history,{...history,id:"another",batch_id:"other"}]});
  assert.match(page,/transfer-open-previous/);
  assert.match(page,/Awaiting handoff/);
  assert.doesNotMatch(page,/transfer-open-other|transfer-run/);
});
test("only published dispatch-lab shipments use the dedicated workbench without developer mode",async()=>{
  for(const lang of ["zh","en"]) {
    const library=(target,targets)=>html("PlanLibrary",{lang,dev:false,catalog:{...shippingCatalog,targets},
      records:[{...record,versions:[{...version,flow:{...shipping,target}}]}]});
    const page=await library("dispatch-lab",shippingCatalog.targets);
    assert.match(page,/transfer-source/);
    assert.match(page,/transfer-mode/);
    assert.match(page,/transfer-preview/);
    assert.match(page,lang==="zh"?/仅填/:/Fill only/);
    assert.doesNotMatch(page,/plan-preview|transfer-run|transfer-confirm/);
    assert.match(page,/<select[^>]*transfer-city/);
    assert.match(page,/<select[^>]*transfer-carrier/);
    assert.match(page,/<input[^>]*transfer-tracking_no[^>]*type="text"/);
    const other=await library("legacy",[{id:"legacy",label:"Legacy",templates:["shipping"]}]);
    assert.match(other,/plan-preview/);
    assert.doesNotMatch(other,/transfer-preview/);
    const offline=await library("dispatch-lab",[]);
    assert.match(offline,/tests\/manual\/Start-D16-Practice\.cmd/);
    assert.doesNotMatch(offline,/transfer-preview|plan-preview/);
    const editor=await html("PlanEditor",{lang,catalog:{...shippingCatalog,targets:[]},records:[]});
    assert.match(editor,/tests\/manual\/Start-D16-Practice\.cmd/);
  }
});
test("receipt-only desktop plans never present a verified save or suggest retrying",async()=>{
  const {planReport}=await server.ssrLoadModule("/src/components/PlanLibrary.tsx");
  const {getStatusMeta}=await server.ssrLoadModule("/src/components/ExecutionReportModal.tsx");
  const raw={status:"COMPLETED",save_verified:true,business_state:"COMPLETED",evidence_level:"DESKTOP_READBACK",
    workflow_steps:[{status:"COMPLETED",save_verified:true}]};
  const result=planReport(raw,flow,"Target");
  assert.equal(result.status,"UNVERIFIED");
  assert.equal(result.save_verified,false);
  assert.equal(result.workflow_steps[0].status,"UNVERIFIED");
  assert.match(getStatusMeta(result,"zh").label,/独立核账.*勿/);
  assert.match(getStatusMeta(result,"en").label,/independently.*do not retry/i);
  assert.equal(planReport({status:"DRY_RUN"},flow,"Target").status,"DRY_RUN");
  assert.equal(raw.status,"COMPLETED");
});
test("manual payment has no form, run button or preview",async()=>{
  const payment={...flow,template:"payment",name:"Manual only",target:"review"};
  const page=await html("PlanLibrary",{records:[{...record,versions:[{...version,flow:payment}]}],catalog});
  assert.match(page,/不能付款或终审/);
  assert.doesNotMatch(page,/<form|plan-run|plan-preview/);
});

test("editor exposes fixed conditional exits, reversible controls, local bindings and disabled publish before validation",async()=>{
  const page=await html("PlanEditor",{catalog,records:[record]});
  for(const name of ["已存在","冲突","待定","驳回","上移","下移","复制步骤","删除步骤","撤销","plan-target","plan-map-customer_id","Internal draft"])
    assert.ok(page.includes(name),name);
  assert.match(page,/plan-publish" disabled/);
  assert.doesNotMatch(page,/plan-run|plan-preview/);
});

test("adopting a suggestion requires explicit review and cannot run or publish",async()=>{
  const page=await html("PlanReview",{review:{flow:{...flow,target:""},issues:[{
    code:"target_required",message:"未绑定",en:"Unbound"}]},catalog,flow,lang:"en"});
  assert.match(page,/Unbound/);
  assert.match(page,/plan-adopt/);
  assert.doesNotMatch(page,/plan-save|plan-publish|plan-run/);
});

test("run requests contain only the selected revision and a one-use confirmation",async t=>{
  const {api}=await server.ssrLoadModule("/src/lib/api.ts");
  const requests=[];
  t.mock.method(globalThis,"fetch",async (path,options)=>{
    requests.push([path,JSON.parse(options.body)]);
    return Response.json({kind:"desktop",report:{status:"DRY_RUN"}});
  });
  await api.previewPlan("id",1,{number:"001"});
  await api.runPlan("id",1,"only-once");
  assert.deepEqual(requests,[["/api/plans/preview",{id:"id",revision:1,values:{number:"001"}}],
    ["/api/plans/run",{id:"id",revision:1,token:"only-once",confirmed:true}]]);
});
