import {test,after} from "node:test";
import assert from "node:assert/strict";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {createServer} from "vite";
import {fileURLToPath} from "node:url";
const server=await createServer({root:fileURLToPath(new URL("../",import.meta.url)),configFile:false,server:{middlewareMode:true,hmr:false,watch:null},optimizeDeps:{noDiscovery:true}});
after(()=>server.close());
async function html(name,props){
 const m=await server.ssrLoadModule("/src/components/"+name+".tsx");
 return renderToStaticMarkup(createElement(m[name],{lang:"zh",...props}));
}
test("an unavailable queue does not assert that no approvals exist",async()=>{
 const s=await html("ApprovalsView",{read:"failed",pending:[]});
 assert.doesNotMatch(s,/当前没有待确认/);assert.match(s,/读取失败/);
});
test("stale snapshot stays readable but non-actionable",async()=>{
 const s=await html("ApprovalsView",{read:"failed",pending:[{payload:{business_id:"2409",app_type:"desktop"},interrupt_id:"i"}]});
 assert.match(s,/2409/);assert.ok((s.match(/ disabled=""/g)||[]).length>=2);
});
test("audit distinguishes missing from empty and never defaults to verified",async()=>{
 const s=await html("InsightsView",{auditTotal:0,bundles:[],auditValid:true});
 assert.doesNotMatch(s,/哈希链验真完整/);
 const failed=await html("InsightsView",{read:"failed",auditTotal:0,bundles:[],auditValid:true});
 assert.doesNotMatch(failed,/尚无审计存证记录/);assert.match(failed,/读取失败/);
});
test("preferences include language, density and separate diagnostics",async()=>{
 const s=await html("SettingsView",{settingsPayload:null});
 for (const label of ["显示语言","表格行高","开发者与诊断"])assert.ok(s.includes(label),label);
});
test("targeted approvals never fall through to a different order",async()=>{
 const pending=["a","b"].map((id,i)=>({interrupt_id:id,tool_name:"erp.create_order",payload:{batch_id:"batch",source_row:i+2,profile_id:"qa-orders",business_id:id}}));
 const focused=await html("ApprovalsView",{pending,focusId:"b"});
 assert.ok(focused.includes('data-order-id="b"'));
 assert.ok(!focused.includes('data-order-id="a"'));
 const gone=await html("ApprovalsView",{pending,focusId:"gone"});
 assert.match(gone,/未找到对应审批/);assert.doesNotMatch(gone,/data-order-id=/);
});
test("a batch/list disagreement has a visible warning, no empty success or active decisions",async()=>{
 const empty=await html("ApprovalsView",{read:"mismatch",pending:[]});
 assert.match(empty,/批次与审批列表尚未同步/);assert.doesNotMatch(empty,/当前没有待确认/);
 const pending=[{interrupt_id:"1",payload:{business_id:"00001"},tool_name:"erp.create_order"}];
 const stale=await html("ApprovalsView",{read:"mismatch",pending});
 assert.ok((stale.match(/ disabled=""/g)||[]).length>=2);
});
test("a batch mismatch alone does not disable an independently read desktop item",async()=>{
 const pending=[{interrupt_id:"desk1",payload:{app_type:"desktop",business_id:"00001"},tool_name:"desktop.auto_run"}];
 const own=await html("ApprovalsView",{read:"mismatch",pending});
 assert.doesNotMatch(own,/ disabled=""/);
});
