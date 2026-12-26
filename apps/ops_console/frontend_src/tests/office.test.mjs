import {test} from "node:test";
import assert from "node:assert/strict";
import {buildQueue, batchStats, latestOnly, readApprovals} from "../src/lib/inbox.ts";
const batch={batch_id:"a".repeat(32),revision:9,rows:[
  {source_row:3,business_state:"PENDING_APPROVAL",blocked:false,raw:{business_id:"00003"}},
  {source_row:2,business_state:"VERIFIED",disposition:"CREATED",raw:{business_id:"00002"}},
  {source_row:4,business_state:"VERIFIED",disposition:"EXISTING",raw:{business_id:"00004"}},
  {source_row:5,business_state:"VERIFIED",disposition:"REUSED",raw:{business_id:"00002"}},
  {source_row:6,business_state:"UNVERIFIED",release_reason:"keep unresolved",raw:{business_id:"00006"}},
  {source_row:7,business_state:"SENDING",raw:{business_id:"00007"}},
  {source_row:8,business_state:"READY",raw:{business_id:"00008"}},
  {source_row:9,business_state:"INVALID",raw:{business_id:"00009"}}
]};
const item={tool_name:"erp.create_order",interrupt_id:"int",payload:{batch_id:batch.batch_id,source_row:3,business_id:"00003"}};
test("coalesce only a matching batch approval and retain unresolved rows",()=>{
 const q=buildQueue(batch,[item,{...item,interrupt_id:"int2",payload:{...item.payload,batch_id:'other'}}]);
 assert.equal(q.length,5);
 assert.equal(q[0].row.business_state,"UNVERIFIED");
 assert.equal(q.filter(x=>x.row?.source_row===3).length,1);
 assert.equal(q.find(x=>x.row?.source_row===3).approval,item);
 assert.equal(buildQueue(batch,[]).find(x=>x.row?.source_row===3).approval,undefined);
 assert.equal(buildQueue(batch,[{...item,payload:{...item.payload,business_id:'0001'}}]).length,5);
});
test("verified is distinct from created and unresolved",()=>{
 assert.deepEqual(batchStats(batch),{verified:3,created:1,unresolved:2});
 assert.deepEqual(batchStats(null),null);
});
test("failed or malformed approval list must not be presented as all clear",()=>{
 assert.throws(()=>readApprovals({}));
 assert.throws(()=>readApprovals({items:[{}]}));
 assert.equal(readApprovals({items:[],checkpointer_available:false}).degraded,true);
 assert.equal(readApprovals({items:[],checkpointer_available:true,review_required:[{interrupt_id:"i",run_id:"r",reason_code:"STORE_UNAVAILABLE"}]}).reviews.length,1);
});
test("ignore a superseded read including a late failure",async()=>{
 const latest=latestOnly(), results=[];
 let reject;
 const first=latest(()=>new Promise((_,rej)=>{reject=rej}),v=>results.push(v),()=>results.push("failed"));
 await latest(async()=>"new",v=>results.push(v),()=>results.push("err"));
 reject(new Error("late"));await first;
 assert.deepEqual(results,["new"]);
});
test("normalized id, strict account and source row determine a unique approval",async()=>{
 const {findApproval}=await import("../src/lib/inbox.ts");
 const p={...item,payload:{...item.payload,profile_id:"qa-orders"}};
 const record={...batch,target:"qa-orders",rows:[{...batch.rows[0],raw:{business_id:" 00003 "},order:{business_id:"00003"}}]};
 assert.equal(buildQueue(record,[p]).length,1);
 const key={batchId:batch.batch_id,sourceRow:3,businessId:"00003",target:"qa-orders"};
 assert.equal(findApproval(key,[p]),p);
 assert.equal(findApproval(key,[p,p]),undefined);
 assert.equal(findApproval(key,[item]),undefined);
});
test("a changed browser choice never restores a previous policy",async()=>{
 const {editedSettings}=await import("../src/lib/inbox.ts");
 const initial={browser_mode:"resident",high_amount_threshold:50000,developer_mode:false};
 assert.deepEqual(editedSettings(initial,{...initial,browser_mode:"headless"}),{browser_mode:"headless"});
 assert.deepEqual(editedSettings(initial,{...initial,high_amount_threshold:1000}),{high_amount_threshold:1000});
});
test("cannot replace an explicit batch selection or accept a stale revision",async()=>{
 const {batchSelection,validateSnapshot}=await import("../src/lib/inbox.ts");
 assert.throws(()=>batchSelection([batch],"missing"));
 assert.equal(batchSelection([batch],"").batch_id,batch.batch_id);
 assert.throws(()=>validateSnapshot(batch,{...batch,revision:7}));
 assert.throws(()=>readApprovals({items:[],review_required:[null],checkpointer_available:true}));
 assert.throws(()=>readApprovals({items:[]}));
});
test("never display a stale zero or old count while batch approvals differ", async()=>{
 const {approvalBadgeCurrent}=await import("../src/lib/inbox.ts");
 const pending={...item,payload:{...item.payload,profile_id:"qa-orders"}};
 const record={...batch,target:"qa-orders"};
 assert.equal(approvalBadgeCurrent(record,[]),false);
 assert.equal(approvalBadgeCurrent(record,[pending]),true);
 assert.equal(approvalBadgeCurrent(record,[{...pending,payload:{...pending.payload,source_row:2}}]),false);
 assert.equal(approvalBadgeCurrent({...record,rows:[]},[pending]),false);
 assert.equal(approvalBadgeCurrent(null,[pending]),true);
});
test("approval reads cannot overrule missing, pending or stale batch details", async()=>{
 const {queueState}=await import("../src/lib/inbox.ts");
 for(const local of ["loading","failed","ready"]){
  for(const global of ["failed","degraded","loading"])assert.equal(queueState(global,local,false),global);
 }
 assert.equal(queueState("ready","loading",true),"mismatch");
 assert.equal(queueState("ready","failed",true),"mismatch");
 assert.equal(queueState("ready","ready",false),"mismatch");
 assert.equal(queueState("ready","ready",true),"ready");
});
