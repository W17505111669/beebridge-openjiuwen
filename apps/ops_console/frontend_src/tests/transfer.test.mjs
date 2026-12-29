import {test} from "node:test";
import assert from "node:assert/strict";
import {api} from "../src/lib/api.ts";
import * as transfer from "../src/lib/transfer.ts";

const id="a".repeat(32), batch_id="b".repeat(32), token="e".repeat(64), revision=2;
const values={shipment_no:"DO-26019",recipient:"星洲实验室",city:"苏州",carrier:"东海物流",tracking_no:"0000428901"};
const uniform=value=>Object.fromEntries(Object.keys(values).map(key=>[key,value]));
const row={line:1,values,status:"READY",reason:"",ticket:"",actions:[],fields:uniform("NOT_STARTED"),audit_sha256:""};
const scope={id,revision,plan_version:"f".repeat(64),source:"manual",mode:"fill",account:"BeeBridge",source_revision:"1",
  window_title:"发运工作台 B · 隔离练习",rows:[row],reason:""};
const preview={...scope,allowed:true,token,current:uniform(""),hidden:[]};
const batch={...scope,batch_id,state:"RUNNING",allowed_actions:["pause","reconcile","export"]};
const manual={source:"manual",mode:"fill",values};
const mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
const version={revision,plan_version:scope.plan_version,published:true,flow:{template:"shipping",target:"dispatch-lab"}};
const context={id,version};

test("a preview authorizes only the same published shipment, visible window, mode and five text fields",()=>{
  const data=new FormData();
  for(const [k,v] of Object.entries({source:"manual",mode:"fill",...values}))data.set(k,v);
  const captured=transfer.readTransferInput(data);
  assert.deepEqual(captured,manual);
  const may=(changes,input=captured,ctx=context)=>transfer.canTransfer(ctx,{...preview,...changes},captured,input);
  assert.equal(may({}),true);
  for(const changed of [{id:"x"},{plan_version:"x"},{revision:3},{mode:"submit"},{source:"web"},
    {current:{...preview.current,recipient:"other"}},{token:""},{allowed:false},{reason:"POLICY"},
    {window_title:"other"},{rows:[]},{rows:[row,{...row,line:2}]},{rows:[{...row,status:"CONFLICT"}]},
    {rows:[{...row,reason:"FUTURE_BLOCK"}]},{rows:[{...row,values:{...values,tracking_no:"428901"}}]}]) {
    assert.equal(may(changed),false);
  }
  for(const changed of [{published:false},{flow:{template:"shipping",target:"old"}}]) {
    assert.equal(may({},manual,{id,version:{...version,...changed}}),false);
  }
  for(const k of Object.keys(values)) {
    data.set(k,"other");
    assert.equal(may({},transfer.readTransferInput(data)),false);
    data.set(k,values[k]);
  }
  assert.equal(may({},{...manual,mode:"submit"}),false);
});
test("live all-rows scope requires a full ten-row snapshot and cannot silently change to a single record",()=>{
  const selected={mode:"submit",source:"web",all_rows:true};
  const rows=Array.from({length:10},(_,i)=>({...row,line:i+1,values:{...values,shipment_no:"S-"+i}}));
  const p={...preview,mode:"submit",source:"web",rows};
  assert.equal(transfer.canTransfer(context,p,selected,selected),true);
  assert.equal(transfer.canTransfer(context,p,selected,{...selected,all_rows:false}),false);
  assert.equal(transfer.canTransfer(context,{...p,rows:rows.slice(1)},selected,selected),false);
  assert.equal(transfer.canTransfer(context,{...p,rows:[...rows.slice(1),{...row,values:rows[2].values}]},selected,selected),false);
});
test("Excel confirmation binds the exact file and hidden-row choice, including masked exclusions",()=>{
  const data=new FormData();
  for(const [k,v] of Object.entries({mode:"submit",source:"excel",worksheet:"发运",file:new File(["demo"],"ship.xlsx")}))data.set(k,v);
  const input=transfer.readTransferInput(data);
  const excluded={...row,line:3,status:"EXCLUDED",reason:"HIDDEN",values:uniform("")};
  const p={...preview,source:"excel",mode:"submit",account:"发运",rows:[{...row,line:2},excluded],hidden:[3]};
  assert.equal(transfer.canTransfer(context,p,input,transfer.readTransferInput(data)),true);
  assert.equal(transfer.canTransfer(context,{...p,hidden:[]},input,input),false);
  assert.equal(transfer.canTransfer(context,{...p,rows:[{...row,line:3}]},input,input),false);
  for(const changed of [{file:new File(["demo"],"ship.xlsx")},{worksheet:"其他"},{include_hidden:true}]) {
    assert.equal(transfer.canTransfer(context,p,input,{...input,...changed}),false);
  }
});

test("receipt-only, inconsistent evidence and stale action lists never expose verified or resume",()=>{
  const done={...row,status:"VERIFIED",ticket:"a".repeat(32),actions:["one","two","three"],
    audit_sha256:"sha256:"+"f".repeat(64),fields:uniform("MATCH")};
  const result={...batch,source:"excel",mode:"submit",state:"PAUSED",account:"发运",rows:[done,{...row,line:2}],
    allowed_actions:["resume","export"]};
  assert.equal(transfer.parseTransferBatch(result).rows[0].status,"VERIFIED");
  assert.equal(transfer.mayAct(result,"resume"),true);
  for(const patch of [{status:"UNVERIFIED"},{ticket:""},{actions:["one"]},{fields:uniform("UNKNOWN")},{audit_sha256:""},
      {audit_sha256:"f".repeat(64)},{audit_sha256:"sha256:"+"G".repeat(64)},{audit_sha256:"sha256:"+"1".repeat(63)}]){
    const parsed=transfer.parseTransferBatch({...result,rows:[{...done,...patch},result.rows[1]]});
    assert.equal(parsed.rows[0].status,"UNVERIFIED");
    assert.equal(transfer.mayAct(parsed,"resume"),false);
  }
  assert.equal(transfer.mayAct({...result,state:"FROZEN"},"resume"),false);
  const manualRow={...done,actions:["one","two"],reason:"MANUAL"};
  assert.equal(transfer.parseTransferBatch({...batch,state:"FINISHED",rows:[manualRow]}).rows[0].status,"VERIFIED");
  assert.equal(transfer.parseTransferBatch({...batch,state:"FINISHED",rows:[{...manualRow,reason:""}]}).rows[0].status,"UNVERIFIED");
});

test("a verified label needs distinct actions, tickets and sealed evidence",()=>{
  const a={...row,status:"VERIFIED",ticket:"a".repeat(32),actions:["one","two","three"],
    audit_sha256:"sha256:"+"a".repeat(64),fields:uniform("MATCH")};
  const b={...a,line:2,values:{...values,shipment_no:"DO-26020"},ticket:"b".repeat(32),
    actions:["four","five","six"],audit_sha256:"sha256:"+"b".repeat(64)};
  const parse=rows=>transfer.parseTransferBatch({...batch,source:"excel",mode:"submit",state:"FINISHED",rows});
  assert.ok(parse([a,b]).rows.every(r=>r.status==="VERIFIED"));
  assert.equal(parse([{...a,actions:["one","one","three"]}]).rows[0].status,"UNVERIFIED");
  for(const conflict of [{ticket:a.ticket},{actions:["four","one","six"]},
                         {audit_sha256:a.audit_sha256},{values:a.values}]) {
    assert.ok(parse([a,{...b,...conflict}]).rows.every(r=>r.status==="UNVERIFIED"));
  }
});

test("preview sends only the selected source, retains text IDs and never sends the file as JSON",async t=>{
  const calls=[];
  t.mock.method(globalThis,"fetch",async (path,opts)=>{
    assert.equal(opts.method,"POST");
    assert.equal(opts.cache,"no-store");
    if (opts.body instanceof FormData) {
      assert.equal(opts.headers.has("Content-Type"),false);
      calls.push([path,Object.fromEntries(opts.body)]);
    } else calls.push([path,JSON.parse(opts.body)]);
    return Response.json(preview);
  });
  await api.previewTransfer(id,revision,{...manual,values:{...values,password:"ignored"},all_rows:true});
  await api.previewTransfer(id,revision,{...manual,source:"desktop",mode:"submit",all_rows:true});
  const file=new File(["test"],"Shipments.xlsx");
  await api.previewTransfer(id,revision,{...manual,source:"excel",file,worksheet:"发运",include_hidden:false});
  assert.deepEqual(calls,[
    ["/api/transfers/preview",{id,revision,mode:"fill",source:"manual",values}],
    ["/api/transfers/preview",{id,revision,mode:"submit",source:"desktop",all_rows:true}],
    ["/api/transfers/excel",{id,revision:"2",mode:"fill",file,worksheet:"发运",include_hidden:"false"}],
  ]);
});

test("one-use start, read-only reconciliation, and result copies go to the authorized batch only",async t=>{
  const calls=[];
  api.setApiKey("fixture-key");
  t.after(()=>api.setApiKey(""));
  t.mock.method(globalThis,"fetch",async (path,opts)=>{
    assert.equal(opts.headers.get("X-API-Key"),"fixture-key");
    assert.equal(opts.cache,"no-store");
    calls.push([path,opts.body?JSON.parse(opts.body):null]);
    return path.endsWith("/export")?new Response("test",{headers:{"Content-Type":mime}}):Response.json(batch);
  });
  assert.equal((await api.runTransfer(preview)).batch_id,batch_id);
  await api.transferAction(batch,"reconcile");
  await api.transferFile(batch);
  await api.transferFile(batch);
  await assert.rejects(async()=>api.transferAction(batch,"resume"));
  await assert.rejects(async()=>api.transferBatch("../run"));
  await assert.rejects(async()=>api.transferFile({...batch,allowed_actions:[]}));
  assert.deepEqual(calls,[
    ["/api/transfers/run",{id,revision,token,confirmed:true}],
    ["/api/transfers/"+batch_id+"/reconcile",{}],
    ["/api/transfers/"+batch_id+"/export",null],
    ["/api/transfers/"+batch_id+"/export",null],
  ]);
});

test("mismatched snapshots, wrong batches, duplicate lines and malformed field states are rejected",async t=>{
  let response=batch;
  t.mock.method(globalThis,"fetch",async()=>Response.json(response));
  for(const changed of [{batch_id:"a".repeat(32)},{rows:[row,row]},{rows:[{...row,fields:{city:"MATCH"}}]},
    {rows:[{...row,fields:uniform("SAVED")}]},{rows:[{...row,values:{...values,tracking_no:428901}}]},
    {mode:"delete"},{state:"OK"},{allowed_actions:["replay"]}]){
    response={...batch,...changed};
    await assert.rejects(api.transferBatch(batch_id));
  }
  for(const changed of [{id:"b".repeat(32)},{revision:1},{account:"different"},{source_revision:"2"},
    {plan_version:"other"},{mode:"submit"},{rows:[{...row,values:{...values,tracking_no:"428901"}}]}]) {
    response={...batch,...changed};
    await assert.rejects(api.runTransfer(preview));
  }
});
