import {useState} from "react";
import {ArrowRight, X} from "lucide-react";
import {WorkspaceDialog} from "./WorkspaceDialog";
import type {Lang} from "../types";
import {api} from "../lib/api";
import {planChanges, planText, type PlanCatalog, type Flow, type Issue, type PlanRecord, type Validation} from "../lib/planSteps";
import {planError} from "../lib/planError";

type Props = {
  lang:Lang; flow:Flow; record?:PlanRecord; validation?:Validation; catalog:PlanCatalog;
  review:"generate"|"history"|"validate"|{flow:Flow; issues:Issue[]};
  error:string; busy:boolean; close:()=>void; accept:(flow:Flow)=>void; restore:(flow:Flow)=>void;
};

export function PlanReview({lang,flow,record,review,validation,catalog,close,restore,accept,busy,error}:Props) {
  const {t,op,template}=planText(lang);
  const [revision,setRevision]=useState(record?.versions.at(-2)?.revision??record?.head);
  const version=record?.versions.find(v=>v.revision===revision);
  const [proposed,setProposed]=useState(typeof review==="object"?review:undefined);
  const [text,setText]=useState("");
  const [loading,setLoading]=useState(false);
  const [problem,setProblem]=useState<unknown>();
  const candidate=review==="history"?version?.flow:proposed?.flow;
  const heading=review==="history"?t("版本对比","Compare versions"):
    review==="validate"?t("可达路径","Reachable paths"):
    review==="generate"?t("用一句话描述流程","Describe your workflow"):t("核对导入内容","Review import");
  const changes=candidate?planChanges(flow,candidate,lang):[];
  const invalid=proposed?.issues.some(i=>i.code!=="target_required");
  const example=t("把订单表录入华东测试账套，回填 ERP 单号","Import orders");
  async function generate() {
    setLoading(true);setProblem(undefined);setProposed(undefined);
    try {
      const result=await api.draftPlan(text.trim());
      if(result.flow.target!=="")throw new Error();
      setProposed(result);
    } catch(e){setProblem(e)}
    finally {setLoading(false)}
  }
  return <WorkspaceDialog title={heading} onClose={()=>{if(!busy)close()}}>
    <div className="pl-review">
      <header className="pl-line"><h2>{heading}</h2><button className="pl-push" disabled={busy} onClick={close}
        aria-label={t("关闭","Close")}><X/></button></header>
      <div className="pl-stack">
        {review==="generate" && <>
          <p>{t("用本机模板匹配订单、发运、合同、盘点或人工付款。只写任务，不填单据值或凭据。","Match local templates for orders, shipping, contracts, inventory or manual payment. Leave out data and credentials.")}</p>
          <textarea rows={2} maxLength={160} placeholder={example} aria-label={heading} disabled={loading}
            value={text} onChange={e=>{setText(e.target.value);setProposed(undefined);setProblem(undefined)}}/>
          <div className="pl-line">
            <button disabled={loading} onClick={()=>{setText(example);setProposed(undefined)}}>{t("填入示例","Use example")}</button>
            <button className="pl-btn pl-push" data-testid="plan-generate" disabled={!text.trim()||loading}
              onClick={generate}>{loading?t("匹配中…","Matching…"):t("生成草稿","Generate draft")}</button>
          </div>
          {problem ? <p role="alert" className="pl-error">{planError(problem,lang)} {t("也可以关闭此窗手动选择模板。","You can also close this dialog and pick a template.")}</p>:null}
        </>}
        {review==="validate" && <>
          <p>{t("静态检查只检查规则和绑定。只读预览仅检查首窗或工作簿，实际转场须在隔离副本确认运行后才能验证。","Static checks cover rules and bindings. Read-only preview checks the first window or workbook. Transitions require a confirmed run on an isolated copy.")}</p>
          {validation?.paths.map((path,i)=><div className="pl-path" key={i}>{path.map((code,j)=>
            <span key={j}>{j>0&&<ArrowRight/>}{op[code]}</span>)}</div>)}
          <p>{t("查重已存在或冲突、审批驳回或待定时只输出事实。冲突和待定保持冻结。","Existing, conflicting, denied and pending cases only report facts. Conflicting and pending records stay on hold.")}</p>
        </>}
        {review==="history" && version && record && <>
          <label>{t("选择历史版本","Choose a revision")}
            <select disabled={busy} value={revision} data-testid="plan-revision" onChange={e=>setRevision(Number(e.target.value))}>
              {record.versions.slice().reverse().map(v=><option key={v.revision} value={v.revision}>
                v{v.revision} · {v.flow.name} · {v.revision===record.published?t("当前发布版","Live"):v.published?t("曾发布","Published previously"):t("草稿","Draft")}
              </option>)}
            </select>
          </label>
          <small>{version.created_at} · {t("计划","Plan")} {version.plan_version} · {t("技能","Skill")} {version.skill_version}</small>
          <p>{t("恢复将另存为新草稿。已有发布版和运行中的批次保持不变。","Restoring saves a new draft. Published workflows and running batches remain unchanged.")}</p>
        </>}
        {candidate && <>
          <h3>{candidate.name} · {template[candidate.template]}</h3>
          <div className="pl-path">{candidate.nodes.map((n,i)=><span key={n.id}>{i>0&&<ArrowRight/>}{op[n.op]}</span>)}</div>
          <p>{t("目标","Target")} · {candidate.target||t("未绑定","Unbound")}　{t("行数上限","Row limit")} · {candidate.max_rows}</p>
          <details><summary>{t("字段映射","Field mapping")}</summary>
            {catalog.fields[candidate.template].map(f=><p key={f.key}>{candidate.input_mapping[f.key]} → {t(f.label,f.en)}</p>)}
          </details>
          {changes.length ? <table><thead><tr><th>{t("差异","Change")}</th><th>{t("当前编辑","Current edits")}</th>
            <th>{review==="history"?"v"+revision:t("新草稿","Proposed draft")}</th></tr></thead>
            <tbody>{changes.map(r=><tr key={r.field}><td>{r.field}</td><td>{r.before||"—"}</td><td>{r.after||"—"}</td></tr>)}</tbody>
          </table> : <p>{t("与编辑区内容相同。","Identical to the editor.")}</p>}
          {proposed?.issues.map((i,j)=><p className="pl-error" key={j}>{t(i.message,i.en)}</p>)}
          {proposed && <p>{t("采纳后会替换编辑区的未保存内容。新草稿需要自行选择本机目标。","Adopting replaces unsaved edits. Select a local target for the new draft.")}</p>}
          {error && <p role="alert" className="pl-error">{error}</p>}
        </>}
      </div>
      <footer className="pl-line">
        <button className="pl-push pl-btn" disabled={busy} onClick={close}>{t("关闭","Close")}</button>
        {candidate && (review==="history" ?
          <button className="of-primary" disabled={busy} data-testid="plan-restore" onClick={()=>restore(candidate)}>{t("恢复为新草稿","Restore as new draft")}</button> :
          <button className="of-primary" disabled={loading||invalid} data-testid="plan-adopt" onClick={()=>accept(candidate)}>
            {t("确认采纳草稿","Adopt draft")}</button>)}
      </footer>
    </div>
  </WorkspaceDialog>;
}
