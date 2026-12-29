import React,{useEffect,useMemo,useRef,useState} from "react";
import {ArrowLeft,RefreshCw} from "lucide-react";
import {api,ApiError} from "../lib/api";
import {diagnosticText} from "../lib/desktopDiagnostic";
import {once} from "../lib/catalog";
import {executionComplete,lastCuaTrace,reconcile,unresolved,type AppFile,type Assist,type Catalog,type Result} from "../lib/noCode";
import type {Lang} from "../types";
import {Confirm,Evidence,Ledger,translate,type Dispatch,type Op,type Props} from "./NoCodeParts";
import {Mapping,Teaching} from "./NoCodeTeach";
import {TeachingEvidence} from "./NoCodeChecks";
import {BatchInput,Receipts,ReviewBatch,statusText,type Review} from "./NoCodeBatch";
import "./noCode.css";

export {Mapping,Teaching,RecordStep} from "./NoCodeTeach";
export {BatchInput,ReviewBatch} from "./NoCodeBatch";

type StartProps={lang:Lang;enabled:boolean;apps:AppFile[];send:Dispatch};
export function NoCodeStart({lang,enabled,apps,send}:StartProps) {
  const t=translate(lang);
  const [id,setId]=useState("");
  const [trusted,setTrusted]=useState(false);
  const app=apps.find(a=>a.id===id);
  return <section>
    <h2>{enabled?t("选择本机软件","Choose a local app"):t("启动独立测试环境","Start an isolated session")}</h2>
    {(!enabled || !apps.length) && <>
      {enabled && <p role="status">{t("暂未找到可用的本机副本。","No local copies found.")}</p>}
      <ol className="nc-list">
        <li>{t("在专用测试电脑中，将可信的单文件网页 .html、离线网页包 .zip 或便携程序 .exe 放入启动器旁的 NoCode-Inbox 文件夹。",
          "On a dedicated test machine, place a trusted .html file, offline web .zip or portable .exe in NoCode-Inbox beside the launcher.")}</li>
        <li>{t("运行 Start-NoCode.bat，在打开的控制台进入“应用目录 → 免代码接入”。只用能丢弃的副本和模拟数据。",
          "Run Start-NoCode.bat. In the console open Applications → No-code setup. Use disposable copies and sample data only.")}</li>
      </ol>
    </>}
    <p>{t("启动时会锁定 NoCode-Inbox 清单。新增或替换文件后，请重启独立测试环境。",
      "NoCode-Inbox is fixed at startup. Restart the isolated session after adding or replacing files.")}</p>
    {enabled && !!apps.length && <>
      <p>{t("适用于只需一次手动保存的离线填单软件。完整台账需在启动页可见，或在隔离桌面通过一次经确认的只读操作打开。请勿接入真实业务、账户或支付系统。",
        "Use an offline app with one manual save. The full list must be visible at startup or accessible on the isolated desktop through one approved read-only action. Do not connect live systems, accounts or payments.")}</p>
      <label>{t("软件与版本","App and version")}
        <select data-testid="nc-app" value={id} onChange={e=>{setTrusted(false);setId(e.target.value)}}>
          <option value="">{t("请选择","Choose")}</option>
          {apps.map(a=><option value={a.id} key={a.id}>
            {a.name} · {a.version} · {a.kind==="web"?t("离线网页","Offline web"):t("桌面","Desktop")}
            {a.published?" · "+t("已发布","Published"):""}
          </option>)}
        </select>
      </label>
      <Confirm id="trust" checked={trusted} onChange={setTrusted}>
        {t("我信任所选文件，确认只在专用环境中运行可丢弃的测试副本，没有真实数据。启动程序会执行其中的代码。",
          "I trust this file. This dedicated environment contains disposable copies and no real data. Launching the app runs its code.")}
      </Confirm>
      <button data-testid="nc-open" className="of-primary" disabled={!app||!trusted}
        onClick={()=>trusted && app && send({action:"open",app:id,confirmed:true})}>
        {app?.published?t("打开已发布流程","Open published workflow"):t("启动并示范","Launch and teach")}</button>
    </>}
  </section>;
}

type Work={sheet?:string[][];review?:Review;results?:Result[];assist?:Assist};
type SessionProps=Props & Work & {app?:AppFile;paused?:boolean;clear:()=>void;change:()=>void};
export function NoCodeSession(props:SessionProps) {
  const {lang,send,app,clear,change,review,sheet}=props;
  const {state,results}=reconcile(props.state,props.results);
  const t=translate(lang);
  const {stage}=state;
  const trace=lastCuaTrace(state);
  const practice=stage==="teach" || stage==="map";
  const blocked=unresolved(state,results);
  const diagnostic=diagnosticText(state.diagnostic,lang);
  const {adapter}=state;
  const verified=stage==="ready" && !!state.version && !blocked && state.history.length>0;
  const keyColumn=state.fields.find(f=>f.reference)?.column;
  const canMap=stage==="map" && state.note!=="UNVERIFIED" && state.steps.at(-1)?.role==="save";
  return <div data-testid="nc-session" data-stage={stage}>
    <div className="nc-row nc-target">
      <div data-testid="nc-target">
        <strong>{app?.name||state.title}</strong> {app?.version}
        <p>{t("窗口","Window")} · {state.title||"—"}</p>
        {state.version && <Evidence label={t("流程版本","Workflow version")} value={state.version}/>}
        {stage!=="teach" && state.steps.map((step,i)=>step.cua===true &&
          <div key={i} data-testid="nc-cua-step">{t("CUA 输入步骤","CUA input step")} #{i+1} · {step.name}</div>)}
        {!practice && (!!state.version || !!adapter) &&
          <div data-testid="nc-adapter" data-state={blocked?"blocked":verified?"verified":"published"}
            data-mode={adapter?.mode} data-lines={adapter?.lines} data-checks={adapter?.checks}>
          {adapter && <>
            <strong>{adapter.mode==="rows"?t("按单号核对多行明细","Verify detail rows by reference"):
              t("逐单核账","Verify one record per row")}</strong>
            {" · "}{adapter.lines} {t("行 / 单","rows per record")} · {t("独立核账","Independent checks")} {adapter.checks}
            <Evidence label={t("适配器凭据摘要","Adapter proof")} value={adapter.proof}/>
          </>}
          <p>{blocked?t("核验未通过，暂停使用此版本。","Verification unresolved. This version is paused."):
            verified?t("此版本已通过单据核验，可复用本应用的专属适配配置。",
            "A record was verified with this version. The app-specific configuration is ready to reuse."):
            t("已发布。用本版本在独立业务副本中保存一张模拟单据，核账通过后，应用专属适配配置才算已核验、可复用。",
              "Published. Save a sample record in the separate working copy. Once verified, this version becomes a reusable configuration for this app.")}</p>
        </div>}
      </div>
      <div className="nc-actions">
        {!review && <button data-testid="nc-scan" onClick={()=>send({action:"scan"})}>
          {t("重新读取界面","Read screen")}</button>}
        {practice && <button data-testid="nc-reset" onClick={()=>{
          if (window.confirm(t("放弃所有示范步骤，开启新的教学副本？","Discard the teaching steps and start a new teaching copy?")))
            send({action:"reset",confirmed:true});
        }}>{t("重新示范","Start over")}</button>}
        {!practice && !review && <button data-testid="nc-recheck" onClick={()=>send({action:"recheck"})}>
          {t("重开并只读核账","Reopen and verify read-only")}</button>}
        {!blocked && !review && <button data-testid="nc-switch" onClick={()=>{
          if (window.confirm(t("切换软件将放弃当前未发布的示范及尚未提交的输入。确认没有正在执行或待查的单据？",
            "Switching discards unpublished steps and unsent input. Confirm there is no running or unresolved record.")))change();
        }}>{t("切换软件","Switch app")}</button>}
      </div>
    </div>
    {trace && <p data-testid="nc-cua-trace" data-state={trace.verified?"verified":"stopped"}
      role="status" className={trace.verified?undefined:"nc-warning"}>
      {t("最近一次 CUA 输入","Last CUA input")} · <strong>{trace.verified?t("回读已核实","Readback verified"):t("已停止","Stopped")}</strong>
      {" · click "}{trace.click}{" · type_text "}{trace.type_text}
    </p>}
    <TeachingEvidence state={state} lang={lang}/>
    {(diagnostic || state.note) && <p className="nc-warning">{diagnostic || statusText(lang,state.note)}</p>}
    {stage==="teach" && <Teaching key={state.rev} {...props} desktop={!props.paused && app?.kind==="desktop" && app.id===state.app}/>}
    {canMap && <Mapping key={state.rev} {...props}/>}
    {stage==="map" && !canMap && <p className="nc-warning" role="alert">
      {t("示范未通过核验，不能发布。请检查当前界面，确认问题后再用新的教学副本。",
        "The teaching run could not be verified. Publishing is disabled. Inspect the screen before starting a new teaching copy.")}</p>}
    {blocked && <p className="nc-warning" role="alert">
      {diagnostic ? t("已暂停自动处理。请保留原单并只读核账，切勿重发。",
        "Processing paused. Keep the original record and verify read-only. Do not resubmit.") :
      t("保存结果或台账仍待核实，已停止处理。请保留证据，只读核账，切勿重发。",
        "The save or list is unresolved. Processing stopped. Keep the evidence and verify read-only. Do not resubmit.")}</p>}
    {!!results && <Receipts lang={lang} state={state} source="results" items={results}/>}
    {stage==="ready" && !blocked && (results ? <section>
      <p>{t("请先导出本批结果。开始新单后，仍可在核账历史中查看已核实的记录。",
        "Export this batch before moving on. Verified records remain available in history.")}</p>
      <button data-testid="nc-next" onClick={clear}>{t("填写新单","Start a new record")}</button>
    </section> : <>
      {review && <ReviewBatch {...props} {...review} back={clear}/>}
      <div hidden={!!review}>
        <BatchInput key={sheet?"file":"manual"} {...props} clearSheet={clear}/>
      </div>
    </>)}
    {!practice && <Receipts lang={lang} state={state} source="history" items={state.history}/>}
    {!canMap && <section data-testid="nc-tables">
      <h2>{practice?t("教学副本的可见台账","Visible teaching lists"):t("当前台账画面","Current list view")}</h2>
      {!state.tables.length && <p>{t("本页未识别到台账。核账需要在重开后读取完整台账。",
        "No list detected on this screen. Verification requires a complete list after reopening.")}</p>}
      {state.tables.map((table,i)=><Ledger key={i} table={table} lang={lang}
        group={adapter?.mode==="rows" && table.id===state.table && keyColumn!==undefined ?
          {column:keyColumn,lines:adapter.lines}:undefined}/>)}
    </section>}
  </div>;
}

type StopStatus="requesting"|"requested"|"unconfirmed";

export function ExecutionStop({lang,running,uncertain,status,stop}:{lang:Lang;running:boolean;uncertain?:boolean;status?:StopStatus;stop:()=>void}) {
  const t=translate(lang);
  return <div className="nc-actions">
    {running && <button type="button" data-testid="nc-stop" onClick={stop} disabled={status==="requesting" || status==="requested"}>
      {status==="unconfirmed" ? t("重试停止","Retry stop") : t("停止后续操作","Stop future operations")}
    </button>}
    <div role="status">
      {uncertain && <p>{t("后台可能仍在执行。请读取状态以确认是否结束，切勿重复提交。",
        "The batch may still be running. Read status to confirm it has finished. Do not resubmit.")}</p>}
      {status==="requesting" ? t("正在请求停止后续操作…","Requesting a stop…") :
        status==="requested" ? t("已请求停止后续操作。请核对逐单结果，系统不会自动继续。",
          "Stop requested for future operations. Check each result. Processing will not resume automatically.") :
        status==="unconfirmed" ? t("停止请求未获确认。请核对结果，切勿重新提交单据。",
          "Stop unconfirmed. Check results and do not resubmit records.") : null}
      {running && <small>{t(" 仅阻止后续操作，已发出的操作仍需等待结果。"," Only future operations can be stopped. Wait for results of actions already sent.")}</small>}
    </div>
  </div>;
}

export function NoCode({lang,close}:{lang:Lang;close?:()=>void}) {
  const t=translate(lang);
  const [catalog,setCatalog]=useState<Catalog>();
  const [work,setWork]=useState<Work>({});
  const [switching,setSwitching]=useState(false);
  const [busy,setBusy]=useState("load");
  const [error,setError]=useState<Error>();
  const [read,setRead]=useState("");
  const locked=useRef(true);
  const stopAttempt=useRef<symbol|undefined>(undefined);
  const [executingRev,setExecutingRev]=useState<string>();
  const uncertain=!!executingRev && busy!=="execute";
  const [stopStatus,setStopStatus]=useState<StopStatus>();
  const load=useMemo(()=>once(()=>api.noCode()),[]);
  useEffect(()=>{
    let mounted=true;
    void load().then(data=>{if(mounted)setCatalog(data)},e=>{if(mounted)setError(e)})
      .finally(()=>{if(mounted){setBusy("");locked.current=false}});
    return ()=>{mounted=false};
  },[load]);
  const state=catalog?.state;
  const active=state && !switching && catalog.enabled;
  const stage=active?state.stage:"start";
  const step=stage==="start"?0:stage==="teach"?1:stage==="map"?2:3;

  // A stop is independent of the execute promise. Leave that promise and its
  // reconciliation intact even if the stop response is delayed or lost.
  async function stop() {
    if (!executingRev || stopAttempt.current) return;
    const attempt=Symbol();
    stopAttempt.current=attempt;
    setStopStatus("requesting");
    try {
      await api.noCodeStop(executingRev);
      if (stopAttempt.current===attempt) setStopStatus("requested");
    } catch {
      if (stopAttempt.current===attempt) {
        stopAttempt.current=undefined;
        setStopStatus("unconfirmed");
      }
    }
  }

  async function dispatch(op:Op|{action:"load"}) {
    if (locked.current || window.location.hash!=="#nocode" || ((error || executingRev) && op.action!=="load"))return;
    locked.current=true;
    if (!executingRev) {
      if (op.action==="execute") setExecutingRev(state?.rev);
      stopAttempt.current=undefined;
      setStopStatus(undefined);
    }
    if(work.assist)setWork({});
    setBusy(op.action);
    setRead("");
    setError(undefined);
    try {
      if(op.action==="load") {
        const next=await load();
        if (executingRev && !executionComplete(executingRev,{catalog:next})) return;
        const refreshed=state && state.app===next.state?.app && state.version===next.state.version ?
          {results:reconcile(next.state,work.results).results}:{};
        setCatalog(next);
        setSwitching(false);
        setWork(refreshed);
        setExecutingRev(undefined);
        stopAttempt.current=undefined;
        setStopStatus(undefined);
      } else {
        if(!catalog?.enabled)return;
        const reply=op.action==="execute" ? await api.noCodeExecute(state!,op.preview,op.confirmed) :
          await api.noCodeCommand(state??null,op);
        if (!reply.state?.rev || (op.action==="preview" && !reply.preview) ||
           (op.action==="sheet" && !reply.sheet?.[0]?.length))throw Error("Incomplete response");
        setCatalog({...catalog,state:reply.state,apps:catalog.apps.map(a=>
          a.id===reply.state.app && reply.state.version?{...a,published:true}:a)});
        setSwitching(false);
        if (op.action==="preview") {
          setWork({sheet:work.sheet,review:{preview:reply.preview!,rows:op.rows,expiresAt:reply.expiresAt!}});
        } else if(op.action==="assist")setWork({assist:reply.assist});
        else if(op.action==="sheet")setWork({sheet:reply.sheet});
        else if(op.action==="execute") {
          setWork({results:reply.results});
          if (executionComplete(state!.rev,{reply})) setExecutingRev(undefined);
        }
        else if(op.action==="scan" || op.action==="recheck")setWork({results:reconcile(reply.state,work.results).results});
        else setWork({});
      }
      setRead(op.action);
    } catch(e) {
      setError(e instanceof Error?e:Error());
      setWork({results:work.results});
    } finally {
      setBusy("");
      locked.current=false;
    }
  }

  return <div className="of-sub nc-page" data-testid="nc-page" aria-busy={!!busy && !executingRev}>
    <div className="nc-row">
      <h1>{t("免代码接入","No-code setup")}</h1>
      <div className="nc-actions">
        <button data-testid="nc-refresh" disabled={!!busy} onClick={()=>dispatch({action:"load"})}>
          <RefreshCw size={15}/>{t("读取状态","Read status")}</button>
        {close && <button data-testid="nc-close" disabled={!!busy || uncertain} onClick={close}>
          <ArrowLeft size={15}/>{t("应用目录","Applications")}</button>}
      </div>
    </div>
    <ol className="nc-progress">
      {[t("选择软件","Choose app"),t("示范填单","Teach steps"),t("匹配台账","Match list"),t("填单与核账","Run and verify")].map((s,i)=>
        <li key={i} aria-current={step===i?"step":undefined}>{i+1}. {s}</li>)}
    </ol>
    <details className="nc-help"><summary data-testid="nc-help">{t("如何接入和安全试用？","How do I set up a safe trial?")}</summary>
      <ol className="nc-list">
        <li>{t("仅用专用环境和可信的离线副本。重开时需能读取未筛选的完整台账。若需跨页查阅，请在隔离桌面示范前先验证只读查阅按钮。不能自动保存、发送或支付。",
          "Use trusted offline copies on a dedicated machine. The full, unfiltered list must be readable after reopening. For a separate list page, check the read-only lookup on the isolated desktop before teaching. Avoid apps with auto-save, sending or payments.")}</li>
        <li>{t("只在此页面操作。示范一张模拟单据，用不同样例值标出各项。若控件无法区分、弹窗挡住操作或没有完整台账，请停止。",
          "Work only through this page. Teach one sample record using distinct values. Stop if controls are ambiguous, a dialog blocks the app or the list is incomplete.")}</li>
        <li>{t("编号框、OCR 和本机模型只在本机定位。外部视觉模型需单独验证，每张图都要另行授权。仍需重开软件，逐项核对完整台账。",
          "Control numbers, OCR and local suggestions stay on this machine. External vision requires separate verification and approval for each image. Reopen the app and verify every field in the complete list.")}</li>
        <li>{t("核对重开后的记录，为各项选择台账列。发布会锁定映射。独立副本保留软件自带的初始数据，教学单不会带入。",
          "Check the reopened sample and match each field. Publishing locks this mapping. The separate copy retains the app’s initial data and excludes the teaching entry.")}</li>
        <li>{t("模型草稿需逐项确认。发布后，用该版本实际保存一张模拟单据，重开核对全部字段并取得审计凭据后，才能复用已核验的应用专属适配配置。",
          "Confirm each draft step yourself. After publishing, save a sample record with this version. Reuse the app-specific configuration once all fields are verified after reopening and the audit receipt is available.")}</li>
        <li>{t("填一单或导入本地 Excel。先查重再批准，只新增获准单据。网络中断请读取状态、只读核账并导出结果，不要重新发送。",
          "Enter one record or import Excel. Review duplicates before approving new records. If disconnected, read status, verify read-only and export results. Do not resubmit.")}</li>
      </ol>
    </details>
    {busy && <p className="nc-busy" role="status">{busy==="execute"?
      t("正在逐单保存并独立核账。请保持页面打开，切勿重发。","Saving and verifying each record. Keep this page open. Do not resubmit."):
      t("正在处理，请稍候…","Working…")}</p>}
    {error && <div role="alert" className="nc-warning">
      {error instanceof ApiError ? (diagnosticText(error.diagnostic,lang) || lang==="en"&&error.en || error.message) :
        t("未收到完整响应，当前画面可能已过期。","The response was incomplete. This view may be out of date.")}
      {" "}{uncertain ? t("已锁定新的业务操作，不会自动重试。","New business actions are locked. There are no automatic retries.") :
        t("已暂停操作，不会自动重试。请先读取状态，若涉及保存请只读核账，切勿重发。",
        "Actions paused. There are no automatic retries. Read status first. After any save, verify read-only and do not resubmit.")}
    </div>}
    {!busy && !error && ["scan","load","recheck"].includes(read) && <p role="status">
      {read==="recheck"?t("已重开。请查看核账历史及台账。","Reopened. Check history and the current list."):
        t("状态已更新。","Status updated.")}</p>}
    {(executingRev || stopStatus) && <ExecutionStop lang={lang} running={!!executingRev} uncertain={uncertain} status={stopStatus} stop={stop}/>}
    <fieldset disabled={!!busy || !!error || uncertain} aria-busy={!!busy}>
      {catalog && (active ?
        <NoCodeSession key={state.app+(error?"-paused":"")} lang={lang} state={state} paused={!!busy || !!error || uncertain} app={catalog.apps.find(a=>a.id===state.app)}
          send={dispatch} {...work} change={()=>{setWork({});setSwitching(true)}}
          clear={()=>setWork(work.review?{sheet:work.sheet}:{})}/> :
        <NoCodeStart lang={lang} enabled={catalog.enabled} apps={catalog.apps} send={dispatch}/>)}
    </fieldset>
  </div>;
}
