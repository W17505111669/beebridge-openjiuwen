import {useEffect, useRef, useState, type FormEvent} from "react";
import {ArrowRight,BookOpenCheck,FileSearch,FileSpreadsheet,Monitor,Settings,ShieldCheck} from "lucide-react";
import type {Lang,OrderBatch} from "../types";
import {api,ApiError} from "../lib/api";
import {canConfirm,planText,published,type Flow,type PlanCatalog,type PlanPreview,type PlanRecord,type Version} from "../lib/planSteps";
import {planError} from "../lib/planError";
import {OrderRows} from "./OrderRows";
import {TransferPane} from "./TransferPane";
import {buildReportFromResult} from "./WorkspaceView";
import {ExecutionReportModal,getStatusMeta,type ExecutionReportData} from "./ExecutionReportModal";

type Props={
  lang:Lang; catalog:PlanCatalog; records:PlanRecord[]; dev:boolean; selected:string;
  settings:()=>void; edit:()=>void; select:(id:string)=>void; lock:(value:boolean)=>void;
  batch:(id:string,received?:OrderBatch)=>void; approvals:()=>void; refresh:()=>void;
};
export function PlanLibrary(props:Props) {
  const {lang,records,dev,selected,select,catalog}=props;
  const {t,template}=planText(lang);
  const [busy,setBusy]=useState(false);
  const items=records.flatMap(r=>{const version=published(r);return version?[{id:r.id,version}]:[]});
  const current=items.find(i=>i.id===selected)??items[0];
  if(!current)return <div className="pl-empty">
    <BookOpenCheck/>
    <h2>{t("还没有已发布流程","No published workflows yet")}</h2>
    <p>{dev?t("选择模板，绑定本机目标，检查并发布草稿后即可在这里预览。","Choose a template, bind a local target, then check and publish a draft to preview it here."):
      t("请联系实施人员发布流程。需要编排时，可在设置中开启开发者视图。","Ask the workflow owner to publish a template. To edit workflows, enable Developer view in Settings.")}</p>
    <button className="pl-btn" onClick={dev?props.edit:props.settings}><Settings/>
      {dev?t("流程编辑","Open editor"):t("开发者与诊断","Developer & diagnostics")}</button>
  </div>;
  const {flow}=current.version;
  const Panel=flow.template==="shipping" && flow.target==="dispatch-lab" ? TransferPane : PlanForm;
  return <div className="pl-library">
    <aside>
      <h3>{t("已发布流程","Published workflows")} · {items.length}</h3>
      {items.map(({id,version})=>{
        const Icon=version.flow.template==="orders"?FileSpreadsheet:Monitor;
        return <button key={id} aria-pressed={current.id===id} disabled={busy} onClick={()=>select(id)}>
          <Icon/><span><b>{version.flow.name}</b><small>{template[version.flow.template]} · v{version.revision}</small>
            <small>{catalog.targets.find(a=>a.id===version.flow.target)?.label??version.flow.target}</small></span>
        </button>;
      })}
    </aside>
    <Panel key={current.id+"-"+current.version.revision} {...props} {...current}
      lock={b=>{setBusy(b);props.lock(b)}}/>
  </div>;
}

// A desktop readback or save message is not independent evidence of a posting.
// Preserve the raw report for the other (legacy) workspace entry points.
export function planReport(raw:Record<string,unknown>,flow:Flow,appName:string):ExecutionReportData {
  const record=buildReportFromResult(raw,{
    app_type:"desktop",profile_id:typeof raw.profile_id==="string"?raw.profile_id:flow.target,
    app_name:appName,goal:flow.name
  });
  if (record.status==="COMPLETED" && record.evidence_level!=="LEDGER") {
    record.status="UNVERIFIED";
    record.business_state="UNVERIFIED";
    record.save_verified=false;
  }
  if (record.status==="UNVERIFIED") {
    record.save_verified=false;
    record.workflow_steps=record.workflow_steps?.map(s=>s.status==="COMPLETED"?
      {...s,status:"UNVERIFIED",save_verified:false}:s);
  }
  return record;
}

export function PlanForm({lang,version,id,catalog,dev,batch,lock,approvals,refresh}:Props & {id:string;version:Version}) {
  const {flow,revision}=version;
  const {t,windowName,template,op}=planText(lang);
  const orders=flow.template==="orders",manual=flow.template==="payment";
  const target=catalog.targets.find(a=>a.id===flow.target && a.templates.includes(flow.template));
  const fields=catalog.fields[flow.template];
  const [preview,setPreview]=useState<PlanPreview>();
  const source=useRef<HTMLFormElement>(null);
  const submitted=useRef<Record<string,string>>(undefined);
  const [confirmed,setConfirmed]=useState(false);
  const [busy,setBusy]=useState<"preview"|"run">();
  const [error,setError]=useState<unknown>();
  const [showReport,setShowReport]=useState<ExecutionReportData|null>(null);
  const [outcome,setOutcome]=useState<ExecutionReportData>();
  const [started,setStarted]=useState("");
  const [stopped,setStopped]=useState<{index:number;manual:boolean}>();
  const [uncertain,setUncertain]=useState(false);
  const [pickup,setPickup]=useState(false);
  const result=useRef<HTMLElement>(null);
  const active=useRef(false);
  useEffect(()=>{active.current=true;return ()=>{active.current=false}},[]);
  useEffect(()=>{if(preview||outcome||started||error)result.current?.focus()},[preview,outcome,started,error]);
  const allow=!!target && !!preview && canConfirm(version,preview,catalog,submitted.current);
  const report=(r:Record<string,unknown>)=>planReport(r,flow,target?.label??flow.target);
  function reset() {submitted.current=undefined;setPreview(undefined);setConfirmed(false);setError(undefined)}
  function readValues(data:FormData) {
    const values:Record<string,string>={};
    for(const f of fields)if(data.has(f.key))values[f.key]=String(data.get(f.key));
    return values;
  }
  async function inspect(e:FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if(busy||manual||!target||uncertain||outcome||started)return;
    const data=new FormData(e.currentTarget);
    reset();setBusy("preview");lock(true);
    try {
      let checked:PlanPreview;
      if(orders){
        data.set("include_hidden",String(data.has("include_hidden")));data.set("id",id);data.set("revision",String(revision));
        checked=await api.previewOrderPlan(data);
      } else {
        const values=readValues(data);
        checked=await api.previewPlan(id,revision,values);
        submitted.current=values;
      }
      if(checked.plan_version!==version.plan_version)throw new Error();
      if(active.current)setPreview(checked);
    } catch(e) {if(active.current)setError(e)}
    finally {if(active.current){setBusy(undefined);lock(false)}}
  }
  async function run() {
    if (!preview || !allow || !confirmed || busy || outcome || uncertain || started) return;
    if (!orders && (!source.current || !canConfirm(version,preview,catalog,readValues(new FormData(source.current))))) {
      reset();setError(new ApiError(409,"输入已变化，请重新预览。","STALE_PREVIEW","Inputs changed. Preview again."));
      return;
    }
    setBusy("run");lock(true);setConfirmed(false);
    try {
      const response=await api.runPlan(id,revision,preview.token);
      if(!active.current)return;
      if(response.plan_version!==version.plan_version)throw new Error();
      if(orders && response.kind==="orders" && response.batch.target===flow.target && response.batch.batch_id) {
        // The user may keep an unsaved draft by declining navigation. The batch
        // already exists on the server, irrespective of the navigation decision.
        setStarted(response.batch.batch_id);
        batch(response.batch.batch_id,response.batch);
      }
      else if(!orders && response.kind==="desktop" && response.report) {
        const record=report(response.report);
        const stop=response.report.plan_stop as {node?:string;on_failure?:string}|undefined;
        const index=flow.nodes.findIndex(n=>n.id===stop?.node);
        if(index!==-1)setStopped({index,manual:stop?.on_failure==="manual"});
        setOutcome(record);setShowReport(record);refresh();
      } else throw new Error();
    } catch(e) {
      if(active.current){
        const refused=e instanceof ApiError && e.status===409 && ["STALE_PLAN","STALE_PREVIEW"].includes(e.errorCode);
        setError(e);setUncertain(!refused);
      }
    } finally {
      if(active.current){setPreview(undefined);setBusy(undefined);lock(false)}
    }
  }
  const status=outcome && getStatusMeta(outcome,lang);
  return <article className="pl-document">
    <div className="pl-line"><h2>{flow.name}</h2><span className="pl-version">v{revision}</span></div>
    <p>{template[flow.template]} · {target?.label} {target?.label!==flow.target && flow.target}
      {orders && " · "+t("最多 ","Limit ")+flow.max_rows+t(" 行"," rows")}</p>
    <div className="pl-path">{flow.nodes.map((n,i)=><span key={n.id}>{i>0&&<ArrowRight/>}{op[n.op]}</span>)}</div>
    {manual ? <div className="pl-warning">{t("模拟付款只供人工核对。请在目标程序中独立核实收款方、金额和审批范围。此处不能付款或终审。","Review only. Verify recipient, amount and approval scope in the target application. Payment and final approval are unavailable here.")}</div>
    : !target ? <div className="pl-warning">{t("目标已不可用。请重新绑定并发布。","Target unavailable. Rebind and publish again.")}</div> :
    <>
      <form ref={source} onSubmit={inspect} onChange={reset} autoComplete="off">
        <fieldset className="pl-inputs" disabled={!!busy||!!outcome||!!started||uncertain}>
          {orders ? <>
            <label>{t("Excel 工作簿","Excel workbook")}<input type="file" name="file" accept=".xlsx" required/></label>
            <label>{t("工作表","Worksheet")}<input name="worksheet" required defaultValue="订单" maxLength={31}/></label>
            <label>{t("标题行","Header row")}<input type="number" name="header_row" min="1" max="1000" required defaultValue={1}/></label>
            <label className="pl-ack"><input name="include_hidden" type="checkbox"/>{t("纳入隐藏数据","Include hidden data")}</label>
            <div className="pl-wide"><strong>{t("原表列标题 → 订单字段","Workbook columns → order fields")}</strong>
              {fields.map(f=><p key={f.key}>{flow.input_mapping[f.key]} → {t(f.label,f.en)}</p>)}</div>
          </> : fields.map(f=>{
            const name=flow.input_mapping[f.key],label=t(f.label,f.en);
            if (pickup&&f.key==="address")return null;
            return <label key={f.key}><span>{name}{name!==label?" → "+label:""}</span>
              {f.kind==="choice"?<select name={f.key} required defaultValue="" onChange={e=>{
                if(f.key==="delivery_mode")setPickup(e.target.value==="客户自提");
              }}>
                <option value="">{t("请选择","Select")}</option>
                {f.options.map(o=><option value={o} key={o}>{o}</option>)}
              </select>:
              <input name={f.key} type={f.kind==="date"?"date":"text"} required maxLength={256}
                inputMode={f.kind==="integer"?"numeric":f.kind==="amount"?"decimal":"text"}/>}
            </label>;
          })}
          {pickup&&<small className="pl-wide">{t("客户自提不传送地址。","Pickup omits the delivery address.")}</small>}
          <div className="pl-wide pl-line">
            <p>{orders?t("只读检查原表和账套，不开始批次。","Check workbook and account without starting the batch."):
              t("只读检查首窗，不会打开子窗、翻页或保存。","Check the first window only. No child window, page change or save.")}</p>
            <button type="submit" className="pl-btn pl-push" data-testid="plan-preview"><FileSearch/>
              {busy==="preview"?t("检查中…","Checking…"):t("只读预览","Read-only preview")}</button>
          </div>
        </fieldset>
      </form>
      <section className="pl-preview pl-stack" ref={result} tabIndex={-1}>
        {started && <div className="pl-stage" role="status" data-testid="plan-started">
          <p>{t("已登记批次","Batch registered")} · <strong>{started}</strong></p>
          <p>{t("请打开原批次查看进度和核账结果，勿重复提交。","Open the original batch to check progress and reconciliation. Do not resubmit.")}</p>
          <button className="pl-btn" type="button" onClick={()=>batch(started)}>
            {t("打开原批次","Open original batch")}
          </button>
        </div>}
        {error ? <div className="pl-warning" role="alert">{planError(error,lang)} {uncertain&&
          t("未能确认执行结果。请按原单号核对记录，勿重复提交。","Result unconfirmed. Check the original record before taking any action. Do not resubmit.")}</div>:null}
        {outcome&&status&&<>
          <div className={status.tone==="success"?"pl-good":"pl-warning"} role="status">{status.label}{outcome.status!=="UNVERIFIED" && " · "+outcome.status}
            <p>{outcome.summary}</p>
            {stopped && <p>{t("停在第 ","Stopped at step ")}{stopped.index+1} · {op[flow.nodes[stopped.index].op]} · {stopped.manual?
              t("请转人工核对，勿重投。","Hand off for manual review. Do not resubmit."):
              t("后续步骤已停止，请保留现场核对。","Later steps stopped. Keep the window open for review.")}</p>}
          </div>
          <div className="pl-line">
            <button className="pl-btn" onClick={()=>setShowReport(outcome)}>{t("查看执行报告","Execution report")}</button>
            <button className="pl-link" onClick={approvals}>{t("审批中心","Approval center")}</button>
          </div>
        </>}
        {preview && <>
          <h3>{t("核对预览","Review preview")} · {flow.target} · v{revision}</h3>
          {!orders && preview.report && <div className="pl-stage" data-testid="plan-scope">
            <p>{t("业务单号","Business ID")} · <strong>{String(preview.report.business_id||"—")}</strong></p>
            <p>{t("目标窗口","Target window")} · <strong>{String(preview.report.window_title||"—")}</strong></p>
            <p>{t("应用档案","App profile")} · {String(preview.report.profile_id||"—")}</p>
          </div>}
          {preview.allowed===true && !allow && !orders && <p className="pl-warning" role="alert">
            {t("预览与应用、单号、步骤或输入不一致，已阻止执行。请重新核对。","Preview does not match the app, record, steps or inputs. Execution blocked. Check the details again.")}
          </p>}
          {(preview.reason || preview.en || !allow)&&<p className={allow?"":"pl-warning"} role="status">
            {t(preview.reason,preview.en)||t("预览不完整，无法执行。","Preview incomplete. Run blocked.")}</p>}
          {preview.order && <>
            {!!preview.order.counts.HOLD && <p role="alert" className="pl-warning">
              {t("目标查询不完整，批次尚未启动。请按原单号只读查账，核对后再预览。","Target lookup incomplete. The batch has not started. Check the original order records read-only before previewing again.")}
            </p>}
            <p>{preview.order.worksheet} · {preview.order.rows.length} {t("行","rows")} · {t("隐藏行","Hidden rows")} {preview.order.hidden.length} · {t("排除工作表","Excluded sheets")} {preview.order.excluded.join(", ")||"—"}</p>
            <div className="bb-orders"><OrderRows key={preview.order.preview_id} lang={lang} record={preview.order}
              ribbon={<strong>{t("逐行预检","Preview by row")}</strong>}/></div>
          </>}
          {preview.steps.map((s,i)=><div className="pl-stage" key={s.node}>
            <h3>{i+1} · {windowName[s.target]??s.target} · {s.page && s.page+" · "}{s.goal}</h3>
            <small>{i>0?t("后续转场尚未验证","Transition not checked"):t("计划动作","Planned action")}
              {s.wait_s>0 && " · "+t("等待上限 ","Wait limit ")+s.wait_s+" s"} · {s.on_failure==="manual"?t("失败转人工","Manual review on failure"):t("失败停止","Stop on failure")}</small>
            {Object.entries(s.params).map(([label,value])=><p key={label}>{label} → <b>{value}</b></p>)}
          </div>)}
          {preview.report && <button className="pl-btn" onClick={()=>setShowReport(report(preview.report!))}>{t("查看首窗报告","First-window report")}</button>}
          {allow && <>
            <label className="pl-ack">
              <input type="checkbox" data-testid="plan-confirm" checked={confirmed} disabled={!!busy} onChange={e=>setConfirmed(e.target.checked)}/>
              {t("我已核对目标和拟写入内容，确认在隔离副本执行。此操作仍须经过审批与许可检查。","I checked the target and values and confirm execution on the isolated copy. Approval and permit checks still apply.")}
            </label>
            <button className="of-primary" disabled={!confirmed||!!busy} onClick={run} data-testid="plan-run"><ShieldCheck/>
              {busy==="run"?t("等待执行结果…","Awaiting result…"):orders?t("确认开始批次","Confirm and start batch"):t("确认填写并提交","Confirm fill and submit")}</button>
          </>}
        </>}
      </section>
    </>}
    {showReport&&<ExecutionReportModal lang={lang} developerMode={dev} report={showReport} onClose={()=>setShowReport(null)}/>}
  </article>;
}
