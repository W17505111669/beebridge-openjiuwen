import React, {useEffect, useMemo, useRef, useState} from "react";
import {api} from "../lib/api";
import {once} from "../lib/catalog";
import {canApprovePilot, type PilotPreview, type PilotReport, type PilotTarget, type PilotValues} from "../lib/businessPilot";
import type {Lang} from "../types";

type Props={lang:Lang;target:PilotTarget};
const translate=(lang:Lang)=>(zh:string,en:string)=>lang==="zh"?zh:en;

export function BusinessPilot({lang}:{lang:Lang}) {
  const t=translate(lang);
  const load=useMemo(()=>once(()=>api.businessPilot()),[]);
  const [target,setTarget]=useState<PilotTarget|null>();
  useEffect(()=>{
    let active=true;
    void load().then(v=>{if(active)setTarget(v)},()=>{if(active)setTarget(null)});
    return ()=>{active=false};
  },[load]);
  return <div className="of-sub of-paper">
    <div className="of-row justify-between">
      <h1>{t("业务软件兼容性验收","Business app compatibility")}</h1>
      <a className="of-link text-blue-700" href="#office-main">{t("返回控制台","Back to console")}</a>
    </div>
    {target ? <PilotForm lang={lang} target={target}/> :
      <p role="status">{target===null ?
        t("此服务未开通验收工作台或暂时无法连接。","The pilot is not enabled or the service is unavailable.") :
        t("正在读取测试目标…","Loading the test target…")}</p>}
  </div>;
}

type Stage={kind:"edit"|"checking"|"failed"} |
  {kind:"review"|"saving";preview:PilotPreview} |
  {kind:"result";preview:PilotPreview;report:PilotReport|null};

export function PilotForm({lang,target}:Props) {
  const t=translate(lang);
  const [values,setValues]=useState<PilotValues>(()=>Object.fromEntries(target.fields.map(f=>[f.key,f.value])));
  const [stage,setStage]=useState<Stage>({kind:"edit"});
  const [confirmed,setConfirmed]=useState(false);
  const inFlight=useRef(false);
  const busy=stage.kind==="checking" || stage.kind==="saving";

  function reset() {
    setStage({kind:"edit"});
    setConfirmed(false);
  }
  async function check() {
    if (inFlight.current) return;
    inFlight.current=true;
    setConfirmed(false);
    setStage({kind:"checking"});
    try {
      const preview=await api.previewPilot(target,values);
      setStage({kind:"review",preview});
    } catch {
      setStage({kind:"failed"});
    } finally { inFlight.current=false; }
  }
  async function submit() {
    if (inFlight.current || stage.kind!=="review" || !confirmed || window.location.hash!=="#business-pilot")return;
    const {preview}=stage;
    inFlight.current=true;
    setConfirmed(false);
    setStage({kind:"saving",preview});
    try {
      const report=await api.executePilot(target,preview,values,confirmed);
      setStage({kind:"result",preview,report});
    } catch {
      setStage({kind:"result",preview,report:null});
    } finally { inFlight.current=false; }
  }

  return <>
    <div className="of-meta"><strong>{target.title}</strong>{target.version}</div>
    <p className="of-note">{t("仅限隔离环境中的合成样本。预览只查重，确认后会在目标软件中保存一次。结果不明时请人工核账，勿重发。",
      "Use synthetic data in the isolated app. Preview checks for duplicates. Confirmation saves once. If the outcome is unclear, reconcile manually and do not resubmit.")}</p>
    <div className="grid grid-cols-1 gap-x-8 gap-y-6 lg:grid-cols-2">
      <section>
        <h2>{t("测试记录","Test record")}</h2>
        {target.fields.map(f=><label className="block mt-3" key={f.key}>
          {t(f.label,f.en)}
          <input className="block mt-1 w-full rounded border border-slate-300 px-3 py-2 disabled:bg-slate-50"
            data-testid={"pilot-input-"+f.key} autoComplete="off" value={values[f.key]} disabled={busy}
            onChange={e=>{reset();setValues({...values,[f.key]:e.target.value})}}/>
        </label>)}
        <div className="of-actions">
          {stage.kind==="result" ?
            <button type="button" className="rounded" data-testid="pilot-recheck" onClick={check}>
              {t("用相同数据重新查重","Check the same record again")}</button> :
            <button type="button" className="of-primary rounded disabled:opacity-50" data-testid="pilot-preview"
              disabled={busy || stage.kind==="review"} onClick={check}>{t("预览并查重","Preview and check")}</button>}
          {"preview" in stage && <button type="button" className="rounded disabled:opacity-50" data-testid="pilot-reset"
            disabled={busy} onClick={reset}>{t("清除预览","Clear preview")}</button>}
        </div>
      </section>
      <section aria-live="polite">
        {stage.kind==="edit" && <p className="text-slate-600">{t("预览后，请核对编号、字段和已有记录数。","Preview to check the reference, fields and existing count.")}</p>}
        {stage.kind==="checking" && <p>{t("正在检查已有记录…","Checking existing records…")}</p>}
        {stage.kind==="failed" && <p className="of-note">{t("未能读取预览，已禁止提交。","Preview failed. Submission is disabled.")}</p>}
        {stage.kind==="review" && <PilotDecision {...{lang,target,values,confirmed,setConfirmed,submit}} preview={stage.preview}/>}
        {stage.kind==="saving" && <p>{t("正在保存并独立核验，请勿重发。","Saving and verifying independently. Do not resubmit.")}</p>}
        {stage.kind==="result" && <PilotResult lang={lang} target={target} preview={stage.preview} report={stage.report}/>}
      </section>
    </div>
  </>;
}

function Item({label,value}:{label:string;value:string|number}) {
  return <div className="of-kv"><dt>{label}</dt><dd className="whitespace-pre-wrap">{value===""?"—":value}</dd></div>;
}

type DecisionProps=Props & {
  preview:PilotPreview; values:PilotValues; confirmed:boolean;
  setConfirmed:(value:boolean)=>void; submit:()=>void;
};
export function PilotDecision({lang,target,preview:p,values,confirmed,setConfirmed,submit}:DecisionProps) {
  const t=translate(lang);
  const attempted=api.pilotAttempted(target,p);
  const allowed=canApprovePilot(target,p,values) && !attempted;
  const reasons:Record<string,string>={
    DUPLICATE:t("该记录已存在，已阻止重复保存。","Record already exists. Duplicate save blocked."),
    CONFLICT:t("已有记录与本次提交无法对应，请人工核账。","Existing records do not match this submission. Reconcile manually."),
    PENDING:t("上次操作尚未核实，禁止重发。","Prior outcome unresolved. Do not resubmit."),
    POLICY:t("当前记录不符合审批条件。","This record does not meet the approval policy."),
    UNAVAILABLE:t("无法核实目标软件状态，请人工检查。","Target state unavailable. Check the app manually."),
  };
  return <div data-testid="pilot-decision" data-reason={p.reason} data-allowed={allowed}>
    <h2>{t("保存预览","Save preview")}</h2>
    <dl>
      <Item label={t("目标软件","Target app")} value={p.target+" · "+p.version}/>
      <Item label={t("已有记录数","Existing records")} value={p.existing<0?"—":p.existing}/>
      <Item label={t("金额（最小单位）","Amount (minor units)")} value={p.amount_minor}/>
      {target.fields.map(f=><Item key={f.key} label={t(f.label,f.en)} value={p.values[f.key]??"—"}/>)}
    </dl>
    {allowed ? <>
      <label className="of-row mt-3">
        <input type="checkbox" data-testid="pilot-confirm" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>
        {t("已核对预览，批准保存此记录一次。","I reviewed the preview and approve one save.")}
      </label>
      <div className="of-actions">
        <button className="of-primary rounded disabled:opacity-50" type="button" data-testid="pilot-submit"
          disabled={!confirmed} onClick={submit}>{t("提交并核验","Submit and verify")}</button>
      </div>
    </> : <p className="of-note" role="alert">
      {Object.hasOwn(reasons,p.reason)?reasons[p.reason]:attempted?
        t("此编号已提交过，禁止重发。","Already submitted. Do not resubmit."):
        t("预览与输入或审批条件不符，已禁止提交。","Preview or approval conditions do not match. Submission blocked.")}
      {p.reason && <code>{p.reason}</code>}
    </p>}
  </div>;
}

export function PilotResult({lang,target,preview,report:r}:Props & {preview:PilotPreview;report:PilotReport|null}) {
  const t=translate(lang);
  const status=r?.status??"UNVERIFIED";
  const titles={
    VERIFIED:t("已核验","Verified"), REJECTED:t("已拒绝","Rejected"),
    UNVERIFIED:t("未核验","Unverified"), REVIEW_REQUIRED:t("需要复核","Review required"),
  };
  return <div data-testid="pilot-result" data-status={status}>
    <h2 className={r?.verified?"text-emerald-800":"text-amber-800"}>{titles[status]}</h2>
    {!r?.verified && <p className="of-note" role="alert">
      {t("请按编号人工核对目标记录，禁止重发。","Check the reference in the target app manually. Do not resubmit.")}
      {r?.reason && <code>{r.reason}</code>}
    </p>}
    <dl>
      <Item label={t("预览编号","Reference")} value={preview.reference}/>
      {r && <>
        <Item label={t("保存前 → 后","Before → after")} value={`${r.before<0?"—":r.before} → ${r.after<0?"—":r.after}`}/>
        <Item label={t("保存尝试次数","Save attempts")} value={r.save_attempts}/>
        <Item label={t("回执","Receipt")} value={r.ticket}/>
      </>}
    </dl>
    {r && <>
      <h2 className="mt-4">{t("独立核账","Independent check")}</h2>
      <table className="mt-2 w-full table-fixed text-left text-sm">
        <thead className="bg-slate-50"><tr>
          <th className="p-2">{t("字段","Field")}</th>
          <th>{t("预览","Preview")}</th>
          <th>{t("回读","Readback")}</th>
        </tr></thead>
        <tbody>{target.fields.map(({key,label,en})=><tr className="border-b border-slate-200" key={key}>
          <th className="p-2 font-normal">{t(label,en)}</th>
          <td className="whitespace-pre-wrap">{preview.values[key]}</td>
          <td className="whitespace-pre-wrap">{target.tag==="pos" && key==="reference" ?
            t("仅用于 BeeBridge 关联，收银机以小票号为准","BeeBridge link only. See the POS receipt number.") :
            (r.readback[key]??t("缺失","Missing"))}</td>
        </tr>)}</tbody>
      </table>
      <dl>
        {Object.entries(r.readback).filter(([k])=>!Object.hasOwn(preview.values,k)).map(([k,v])=>
          <Item key={k} label={k} value={v}/>)}
        <Item label={t("运行编号","Run ID")} value={r.run_id}/>
        <Item label={t("动作编号","Action ID")} value={r.action_id}/>
        <Item label={t("审计摘要","Audit digest")} value={r.audit_sha256}/>
      </dl>
      <details className="mt-3"><summary className="cursor-pointer">{t("执行步骤","Execution steps")} ({r.steps.length})</summary>
        <ol>{r.steps.map((s,i)=><li key={i} className="py-1">{s.name} · {s.status} · {s.action_id}</li>)}</ol>
      </details>
    </>}
  </div>;
}
