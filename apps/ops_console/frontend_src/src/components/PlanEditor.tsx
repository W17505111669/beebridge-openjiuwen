import {useEffect,useRef,useState} from "react";
import {AlertCircle, CheckCircle2, CircleDot, Download, FilePlus2, History, MessageSquareText, Send, Undo2, Upload} from "lucide-react";
import {api} from "../lib/api";
import type {Lang} from "../types";
import {exportFlow, importFlow, latest, planText, type Flow, type Issue, type PlanCatalog,
  type PlanRecord, type Validation} from "../lib/planSteps";
import {planError} from "../lib/planError";
import {PlanCanvas} from "./PlanCanvas";
import {PlanReview} from "./PlanReview";
import {DemonstrationReview} from "./DemonstrationReview";

type Props = {
  scope?: import("../types").ConsoleScope;
  lang:Lang; records:PlanRecord[]; catalog:PlanCatalog; apps:()=>void;
  updated:(r:PlanRecord)=>void; lock:(b:boolean)=>void; markDirty:(b:boolean)=>void;
};
type Draft={flow:Flow; selected:string};
type Review="generate"|"history"|"validate"|{flow:Flow; issues:Issue[]};

export function PlanEditor({scope="main",lang,records,catalog,apps,updated,lock,markDirty}:Props) {
  const {t,op}=planText(lang);
  const [id,setId]=useState(records[0]?.id??"");
  const record=records.find(r=>r.id===id);
  const original=record ? latest(record).flow : catalog.templates[0];
  const [draft,setDraft]=useState<Draft>({flow:original,selected:original.nodes[0]?.id??""});
  const [history,setHistory]=useState<Draft[]>([]);
  const [review,setReview]=useState<Review>();
  const [demonstrating,setDemonstrating]=useState(false);
  const [busy,setBusy]=useState(false);
  const [failure,setFailure]=useState<unknown>();
  const [notice,setNotice]=useState("");
  const [check,setCheck]=useState<{flow:Flow; result?:Validation; error?:unknown}>();
  const [jump,setJump]=useState<Issue>();
  const file=useRef<HTMLInputElement>(null);
  const {flow,selected}=draft;
  const dirty=record ? flow!==original : !catalog.templates.includes(flow);
  const validation=check?.flow===flow?check.result:undefined;
  const checked=!!validation && (validation.ok || validation.issues.length===1 && validation.issues[0].code==="target_required");
  const canPublish=record && record.published!==record.head && !dirty && validation?.ok===true;
  useEffect(()=>{markDirty(dirty)},[dirty,markDirty]);
  useEffect(()=>{
    let active=true;
    const timer=setTimeout(()=>api.validatePlan(flow).then(result=>{
      if(active)setCheck({flow,result});
    }).catch(error=>{if(active)setCheck({flow,error})}),200);
    return ()=>{active=false;clearTimeout(timer)};
  },[flow]);
  function edit(next:Flow, focus=selected) {
    if (busy || flow===next) return;
    setHistory(old=>[...old.slice(-49),draft]);setDraft({flow:next,selected:focus});
    setFailure(undefined);setNotice("");
  }
  function undo() {
    const last=history.at(-1);
    if (!last || busy) return;
    setHistory(history.slice(0,-1));setDraft(last);setFailure(undefined);setNotice("");
  }
  function load(r:PlanRecord|undefined,next=r?latest(r).flow:catalog.templates[0]) {
    setId(r?.id??"");setHistory([]);setDraft({flow:next,selected:next.nodes[0]?.id??""});
    setFailure(undefined);setNotice("");setReview(undefined);
  }
  const discard=()=>!dirty || window.confirm(t("放弃未保存的修改？","Discard unsaved edits?"));
  async function perform(action:()=>Promise<void>) {
    if(busy)return;
    setBusy(true);lock(true);setFailure(undefined);setNotice("");
    try {await action()}
    catch(e) {setFailure(e)}
    finally {setBusy(false);lock(false)}
  }
  function save(next:Flow) {
    void perform(async()=>{
      const saved=await api.savePlan(id,record?.head??0,next);
      updated(saved);load(saved);
      setNotice(t("已保存草稿","Draft saved")+" v"+saved.head);
    });
  }
  function publish() {
    if(!canPublish)return;
    void perform(async()=>{
      const saved=await api.publishPlan(id,record.head);
      updated(saved);load(saved);
      setNotice(t("已发布","Published")+" v"+saved.published);
    });
  }
  function download() {
    if(!checked)return;
    const link=document.createElement("a");
    link.download="BeeBridge-"+flow.template+".json";
    link.href=URL.createObjectURL(new Blob([exportFlow(flow)],{type:"application/json"}));
    link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);
  }
  function readFile(input:File) {
    void perform(async()=>{
      let data:Flow;
      try {
        if (input.size>128*1024) throw new Error();
        data=importFlow(await input.text(),catalog);
      } catch {
        setNotice(t("导入失败。请选择不含本机目标、运行数据或自定义分支的流程文件。","Use a workflow file without local targets, runtime data or custom branches."));
        return;
      }
      const result=await api.validatePlan(data);
      setReview({flow:data,issues:result.issues});
    });
  }
  const accept=(next:Flow)=>{
    // Generated/imported workflows always start a new unbound draft.
    load(undefined,{...next,target:""});
    setNotice(t("已采纳。请绑定目标并保存草稿。","Draft adopted. Bind a target and save."));
  };
  const tools=[
    [t("撤销","Undo"),Undo2,undo,!history.length],
    [t("导入流程","Import workflow"),Upload,()=>file.current?.click(),false],
    [t("导出流程结构","Export structure"),Download,download,!checked],
  ] as const;
  return <>
    <fieldset disabled={busy} className="pl-tools">
      <select aria-label={t("打开流程","Open workflow")} data-testid="plan-record" value={id}
        onChange={e=>{if(discard())load(records.find(r=>r.id===e.target.value))}}>
        <option value="">{t("新流程","New workflow")}</option>
        {records.map(r=><option value={r.id} key={r.id}>{latest(r).flow.name || t("未命名","Untitled")} · v{r.head} {r.published===r.head?t("已发布","Published"):t("草稿","Draft")}</option>)}
      </select>
      <button onClick={()=>{if(discard())load(undefined)}} aria-label={t("新建流程","New workflow")} title={t("新建流程","New workflow")}><FilePlus2/></button>
      <button onClick={()=>setReview("generate")}><MessageSquareText/>{t("描述生成","From text")}</button>
      {["main","teaching"].includes(scope) && <button data-testid="plan-demo" onClick={()=>setDemonstrating(true)}><CircleDot/>{t("操作录制","Record")}</button>}
      <button disabled={!record} data-testid="plan-version" onClick={()=>setReview("history")}><History/>{t("版本对比","Versions")}</button>
      {tools.map(([label,Icon,click,disabled])=><button key={label} disabled={disabled} title={label} aria-label={label} onClick={click}><Icon/></button>)}
      <input type="file" hidden ref={file} accept=".json" data-testid="plan-import" onChange={e=>{
        const item=e.target.files?.[0]; e.target.value=""; if(item)readFile(item);
      }}/>
      <button className="pl-btn pl-push" data-testid="plan-save" onClick={()=>save(flow)}
        title={t("重新保存可更新本机绑定","Save again to refresh the local binding")}
        disabled={!validation}>{t("保存草稿","Save draft")}</button>
      <button className="of-primary" data-testid="plan-publish" disabled={!canPublish} onClick={publish}>
        <Send/>{t("发布","Publish")}</button>
    </fieldset>
    {(failure || notice) && <div className="pl-notice" role="status">{failure ? planError(failure,lang) : notice}</div>}
    <PlanCanvas lang={lang} flow={flow} catalog={catalog} apps={apps} busy={busy}
      selected={selected} select={selected=>setDraft({...draft,selected})} edit={edit}
      changeTemplate={next=>{if(discard())load(undefined,next)}} issues={validation?.issues??[]} jump={jump} undo={undo}/>
    <footer className="pl-check" data-testid="plan-issues">
      <div className="pl-line">
        <strong>{t("静态检查","Structure check")}</strong>
        {validation ? validation.ok ?
          <span className="pl-good"><CheckCircle2/>{t("通过","Passed")}</span> :
          <span className="pl-error"><AlertCircle/>{validation.issues.length} {t("项待处理","issues")}</span>
        : check?.flow===flow && check.error ? <span className="pl-error">{planError(check.error,lang)}</span> :
          <span>{t("检查中…","Checking…")}</span>}
        {!!validation?.paths.length && <button onClick={()=>setReview("validate")}>
          {t("查看路径","View paths")} ({validation.paths.length})</button>}
        <small className="pl-push">{dirty?t("有未保存的修改","Unsaved edits"):record?
          (record.published?t("当前发布版","Published")+" v"+record.published:t("尚未发布","Unpublished")):
          t("保存草稿后才可发布","Save a draft before publishing")}</small>
      </div>
      <div className="pl-issues" aria-live="polite">{validation?.issues.map((issue,i)=>{
        const node=flow.nodes.find(n=>n.id===issue.node);
        return <button key={i} onClick={()=>setJump({...issue})}>
          {node && <b>{op[node.op]} · </b>}{t(issue.message,issue.en)}</button>;
      })}</div>
    </footer>
    {demonstrating && <DemonstrationReview lang={lang} catalog={catalog} close={()=>setDemonstrating(false)}
      canReplace={discard} accept={next=>{
        setDemonstrating(false);
        accept(next);
        setNotice(t("已生成未绑定草稿。请绑定空白的 REPLAY 窗口，换一张模拟单验证。",
          "Unbound draft created. Bind the blank REPLAY window and test with a different shipment."));
      }}/>}
    {review && <PlanReview {...{review,flow,record,validation,lang,busy,catalog}}
      error={failure ? planError(failure,lang):""} close={()=>setReview(undefined)}
      accept={accept} restore={save}/>}
  </>;
}
