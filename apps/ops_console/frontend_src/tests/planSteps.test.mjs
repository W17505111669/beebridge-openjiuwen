import {test} from "node:test";
import assert from "node:assert/strict";
import {withNodes, moveNode, addNode, exportFlow, importFlow, published, canConfirm, planChanges} from "../src/lib/planSteps.ts";

const nodes = ["LOOKUP","GATE","SAVE","VERIFY","OUTPUT"].map((op,i)=>({
  op, id: "n"+i, action: op === "SAVE" ? "order_save" : "",
  window: "current", page:"", on_failure:"stop", timeout_s:0
}));
const flow = withNodes({template:"orders", name:"Orders", target:"qa-orders",
  input_mapping:{customer_id:"客户编码"}, max_rows:100},nodes);
const version = {revision:1, plan_version:"frozen", published:true, flow};

test("edits never mutate an immutable version and regenerate the exact bounded branches",()=>{
  assert.deepEqual(flow.edges.map(e=>e.when),["next","next","next","next","exists","conflict","denied","pending"]);
  assert.ok(flow.edges.slice(4).every(e=>e.dest==="n4"));
  const moved=moveNode(flow,1,2);
  assert.equal(moved.nodes[2].op,"GATE");
  assert.equal(moved.edges[0].dest,"n2");
  assert.equal(flow.nodes[1].op,"GATE");
  assert.equal(moveNode(flow,0,-1),flow);
  const copy=addNode(flow,3,nodes[2]);
  assert.equal(copy.nodes[3].action,"order_save");
  assert.equal(new Set(copy.nodes.map(n=>n.id)).size,6);
  assert.equal(withNodes(flow,nodes.slice(0,-1)).edges.length,3);
});
test("only structural definitions can cross the file boundary, never local bindings or runtime fields",()=>{
  const saved=exportFlow({...flow,token:"secret",values:{},nodes:nodes.map(n=>({...n,params:{}}))});
  assert.doesNotMatch(saved,/secret|token|params|qa-orders|values/);
  const catalog={templates:[flow],fields:{orders:[{key:"customer_id"}]}};
  const imported=importFlow(saved,catalog);
  assert.deepEqual(imported,{...flow,target:""});
  for(const bad of [{...imported,target:"other"},{...imported,values:{}},{...imported,nodes:[{...nodes[0],params:{}}]},
    {...imported,input_mapping:{customer_id:"Customer",credential:"untrusted"}},
    {...imported,input_mapping:{customer_id:{values:[]}}},
    {...imported,edges:[...flow.edges,{source:"n4",dest:"n0",when:"next"}]}]){
    assert.throws(()=>importFlow(JSON.stringify(bad),catalog));
  }
});
test("imports reject repeated names at every depth, including Unicode escapes",()=>{
  const catalog={templates:[flow],fields:{orders:[{key:"customer_id"}]}};
  const clean=exportFlow(flow);
  for (const [needle,extra] of [['"target":','"target":"other",'],['"customer_id":','"customer_id":"bad",'],
      ['"customer_id":','"customer_\\u0069d":"bad",'],['"id":','"\\u0069d":"ambiguous",'],
      ['"dest":','"dest":"another",']]) {
    assert.throws(()=>importFlow(clean.replace(needle,extra+needle),catalog));
  }
  const named={...flow,target:"",name:'"id": } "id": {'};
  assert.deepEqual(importFlow(JSON.stringify(named),catalog),named);
});
test("version comparisons include changed, missing and additional conditional exits",()=>{
  const copy=structuredClone(flow);
  copy.edges.find(e=>e.when==="pending").dest="n2";
  const diff=planChanges(flow,copy,"en");
  assert.equal(diff.length,1);
  assert.match(diff[0].field,/Pending/);
  assert.match(diff[0].before,/n4/);
  assert.match(diff[0].after,/n2/);
  const missing={...flow,edges:flow.edges.slice(0,-1)};
  assert.equal(planChanges(flow,missing,"zh").length,1);
  assert.equal(planChanges(missing,flow,"zh").length,1);
  assert.deepEqual(planChanges(flow,{...flow,edges:flow.edges.slice().reverse()},"en"),[]);
});
test("compare reports changed mappings, limits, scope, failure rules and ordering",()=>{
  const diff=planChanges(flow,{...moveNode(flow,1,2),target:"",max_rows:25,input_mapping:{customer_id:"Client"}},"en");
  assert.equal(diff.length,5);
  const copy=structuredClone(flow);
  assert.deepEqual(planChanges(flow,copy,"zh"),[]);
  copy.nodes[0].on_failure="manual";
  assert.equal(planChanges(flow,copy,"en").length,1);
});
test("a saved draft does not replace the published revision",()=>{
  const rec={id:"p",head:2,published:1,versions:[version,{...version,revision:2,published:false}]};
  assert.equal(published(rec),version);
  assert.equal(published({...rec,published:2}),undefined);
  assert.equal(published({...rec,published:0}),undefined);
});
test("confirmation fails closed on stale, incomplete or mismatching previews and manual templates",()=>{
  const mapping={stock_no:"盘点单号",warehouse:"仓库"};
  const v={...version,flow:{...flow,template:"inventory",target:"stock",input_mapping:mapping,
    nodes:nodes.map(n=>n.action?{...n,action:"stock_save"}:n)}};
  const catalog={targets:[{id:"stock",templates:["inventory"]}],actions:[{id:"stock_save",goal:"保存盘点",
    template:"inventory",op:"SAVE",window:"current",page:"",fields:mapping}]};
  const values={stock_no:"00047",warehouse:"A"};
  const step={node:"n2",target:"current",page:"",on_failure:"stop",wait_s:0,goal:"保存盘点",params:{"盘点单号":"00047","仓库":"A"}};
  const p={plan_version:"frozen",token:"b".repeat(64),steps:[step],
    report:{status:"DRY_RUN",profile_id:"stock",window_title:"Stock",business_id:"00047"},allowed:true};
  assert.equal(canConfirm(v,p,catalog,values),true);
  const first={status:"DRY_RUN",plan_node:"n2",business_id:"00047",window_title:"Stock",goal:"保存盘点"};
  const firstCheck=record=>canConfirm(v,{...p,report:{...p.report,workflow_steps:[record]}},catalog,values);
  assert.equal(firstCheck(first),true);
  for(const key of Object.keys(first))assert.equal(firstCheck({...first,[key]:"different"}),false,key);
  assert.equal(canConfirm(v,p,catalog),false);
  assert.equal(canConfirm(v,p,catalog,{...values,warehouse:"B"}),false);
  for(const change of [{profile_id:"other"},{business_id:"47"},{window_title:""},{suggestions:["review"]}]){
    assert.equal(canConfirm(v,{...p,report:{...p.report,...change}},catalog,values),false);
  }
  for(const change of [{goal:"另存"},{params:{...step.params,"仓库":"B"}},{params:{...step.params,extra:"secret"}}]){
    assert.equal(canConfirm(v,{...p,steps:[{...step,...change}]},catalog,values),false);
  }
  for(const change of [{allowed:"true"},{token:""},{plan_version:"other"},{steps:[]},{report:{status:"WINDOW_AMBIGUOUS"}},
    {steps:[{...p.steps[0],target:"child"}]}]){
    assert.equal(canConfirm(v,{...p,...change},catalog,values),false);
  }
  assert.equal(canConfirm({...v,flow:{...flow,template:"payment"}},p),false);
  assert.equal(canConfirm(version,p),false);
  const order={target:"qa-orders",rows:[{}],counts:{},complete:true};
  assert.equal(canConfirm(version,{...p,order,steps:[]}),true);
  assert.equal(canConfirm(version,{...p,order:{...order,counts:{HOLD:1}},steps:[]}),false);
});
test("contract pickup omits addresses and maps repeated page controls to their own contacts",()=>{
  const actions=[
    {id:"contract_base",op:"NEXT",page:"基本信息",goal:"下一页",fields:{contract_no:"合同编号",sales_contact:"联系人",delivery_mode:"交付方式"}},
    {id:"contract_delivery",op:"NEXT",page:"交付",goal:"下一页",fields:{delivery_contact:"联系人",address:"交付地址"}},
    {id:"contract_save",op:"SAVE",page:"结算",goal:"保存",fields:{billing_contact:"联系人",amount:"合同金额"}},
  ].map(a=>({...a,template:"contract",window:"current"}));
  const catalog={targets:[{id:"contract",templates:["contract"]}],actions};
  const sequence=actions.map(({id,page,op})=>({...nodes[2],id,page,op,action:id}));
  const v={...version,flow:withNodes({...flow,target:"contract",template:"contract"},[...nodes.slice(0,2),...sequence,...nodes.slice(3)])};
  const values={contract_no:"002",sales_contact:"甲",delivery_contact:"乙",billing_contact:"丙",delivery_mode:"客户自提",amount:"12800.50"};
  const steps=actions.map(({id:node,page,goal,fields})=>({node,page,goal,target:"current",wait_s:0,on_failure:"stop",
    params:Object.fromEntries(Object.entries(fields).filter(([key])=>key in values).map(([key,label])=>[label,values[key]]))}));
  const p={plan_version:"frozen",token:"b".repeat(64),steps,
    report:{status:"DRY_RUN",profile_id:"contract",window_title:"Contract",business_id:"002"},allowed:true};
  assert.equal(canConfirm(v,p,catalog,values),true);
  assert.equal(canConfirm(v,p,catalog,{...values,address:"stale"}),false);
  assert.equal(canConfirm(v,p,catalog,{...values,billing_contact:"甲"}),false);
  assert.equal(canConfirm(v,p,catalog,{...values,amount:"12800.5"}),false);
  steps[1].params["交付地址"]="stale";
  assert.equal(canConfirm(v,p,catalog,values),false);
});
