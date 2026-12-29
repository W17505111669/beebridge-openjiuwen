import {useEffect,useRef,useState} from "react";
import {Download,FileSearch,Pause,Play,RefreshCw,SearchCheck,ShieldCheck} from "lucide-react";
import type {Lang} from "../types";
import {translate,type PlanCatalog,type Version} from "../lib/planSteps";
import {api,ApiError} from "../lib/api";
import {planError} from "../lib/planError";
import {canTransfer,keys,mayAct,options,readTransferInput,type TransferPreview,type TransferBatch,type TransferRow,
  type TransferCommand,type TransferInput,type TransferSummary} from "../lib/transfer";
import "./transfer.css";

type Props={lang:Lang; id:string; version:Version; catalog:PlanCatalog; lock:(busy:boolean)=>void};

function TransferInputs({lang,version,catalog,disabled}:Props & {disabled:boolean}) {
  const t=translate(lang);
  const [source,setSource]=useState("manual");
  const [submit,setSubmit]=useState(false);
  const [all,setAll]=useState(false);
  const fields=catalog.fields.shipping;
  const labels=version.flow.input_mapping;
  return <fieldset className="pl-inputs" disabled={disabled}>
    <label>{t("来源","Source")}
      <select name="source" data-testid="transfer-source" value={source} onChange={e=>{setSource(e.target.value);setAll(false)}}>
        <option value="manual">{t("手工填写","Manual entry")}</option>
        <option value="excel">{t("Excel 工作簿","Excel workbook")}</option>
        <option value="desktop">{t("桌面出库窗口 A","Desktop dispatch A")}</option>
        <option value="web">{t("本机网页 A","Local web page A")}</option>
      </select>
    </label>
    <label>{t("用途","Mode")}
      <select name="mode" data-testid="transfer-mode" value={submit?"submit":"fill"} onChange={e=>setSubmit(e.target.value==="submit")}>
        <option value="fill">{t("仅填一单 · 交给人工","Fill only · hand off one row")}</option>
        <option value="submit">{t("填写并提交 · 独立核验","Fill, submit and verify")}</option>
      </select>
    </label>
    <small className="pl-wide">{submit
      ?t("按原行逐单保存到 B，再查台账核实。每批最多 1,000 行。","Save each shipment in B and check the ledger. Up to 1,000 rows per batch.")
      :t("填入 B 的主窗和子窗，带回五项后停下，不保存。","Fill both windows in B, return all five fields to the main window and stop before saving.")}</small>
    {source==="manual"?fields.map(f=>{
      const label=t(f.label,f.en), name=labels[f.key];
      const choices=f.key==="city"||f.key==="carrier"?options[f.key]:null;
      return <label key={f.key}><span>{name===label?label:name+" → "+label}</span>
        {choices?<select data-testid={"transfer-"+f.key} name={f.key} required defaultValue="">
          <option value="">{t("请选择","Select")}</option>
          {choices.map(value=><option key={value} value={value}>{value}</option>)}
        </select>:<input data-testid={"transfer-"+f.key} type="text" required name={f.key}
          maxLength={f.key==="shipment_no"?48:256}
          placeholder={f.key==="shipment_no"?"DO-26019":f.key==="tracking_no"?"0000428901":""}/>}
      </label>;
    }):source==="excel"?<>
      <label>{t("Excel 工作簿","Excel workbook")}<input data-testid="transfer-file" type="file" name="file" accept=".xlsx" required/></label>
      <label>{t("工作表","Worksheet")}<input data-testid="transfer-worksheet" name="worksheet" required maxLength={31} defaultValue="发运"/></label>
      <label className="pl-ack"><input data-testid="transfer-hidden" type="checkbox" name="include_hidden"/>{t("纳入隐藏行","Include hidden rows")}</label>
      <div className="pl-wide">
        <strong>{t("首行列标题","First-row headers")}</strong> · {fields.map(f=>labels[f.key]).join(" / ")}
        <p>{t("请将五列都设为文本并保留前导零。拒绝公式和数字型单号。","Use text cells in all five columns and keep leading zeros. Formulas and numeric IDs are rejected.")}</p>
      </div>
    </>:<label className="pl-ack pl-wide"><input type="checkbox" data-testid="transfer-all" name="all_rows"
      checked={all} onChange={e=>setAll(e.target.checked)}/>
      {t("读取全部 10 行（默认只读当前记录）","Read all 10 rows (current record only by default)")}</label>}
    <div className="pl-wide pl-line">
      {all&&!submit?<span className="pl-error">{t("仅填限一行。请缩小范围或更改用途。","Fill only accepts one row. Change the scope or mode.")}</span>:
        <span>{source==="manual"?t("单号请用大写字母或数字开头，可含连字符、下划线。","Use uppercase letters and digits in shipment IDs. Hyphens and underscores may follow."):
          t("只读来源。结果另存副本。","Read-only source. Results export separately.")}</span>}
      <button type="submit" className="pl-btn pl-push" data-testid="transfer-preview" disabled={all&&!submit}><FileSearch/>
        {t("只读预览","Read-only preview")}</button>
    </div>
  </fieldset>;
}

type HistoryProps={id:string;lang:Lang;items:TransferSummary[];busy:boolean;open:(item:TransferSummary)=>void;reload:()=>void};
export function TransferHistory({lang,id,items,busy,open,reload}:HistoryProps) {
  const {t,source,mode,state}=words(lang);
  return <section className="tx-history pl-divider">
    <div className="pl-line">
      <h3>{t("此流程的最近批次","Recent batches for this workflow")}</h3>
      <button className="pl-link pl-push" disabled={busy} onClick={reload}><RefreshCw/>{t("刷新列表","Refresh list")}</button>
    </div>
    <div>{items.filter(item=>item.id===id).map(item=>
      <button key={item.batch_id} data-testid={"transfer-open-"+item.batch_id} disabled={busy} onClick={()=>open(item)}>
        <span><b>{source[item.source]} · {mode[item.mode]}</b> · {item.count} {t("行",item.count===1?"row":"rows")} · v{item.revision}
          <small>{item.batch_id}</small></span>
        <strong>{state[item.state]}</strong>
      </button>)}</div>
  </section>;
}

type Operation="preview"|"start"|"open"|TransferCommand|"export";
export function TransferPane(props:Props) {
  const {id,lang,catalog,version:{flow,revision},lock}=props;
  const {t,reason}=words(lang);
  const target=catalog.targets.find(a=>a.id===flow.target && a.templates.includes("shipping"));
  const form=useRef<HTMLFormElement>(null);
  const detail=useRef<HTMLElement>(null);
  const active=useRef(false);
  const pending=useRef(false);
  const [review,setReview]=useState<{preview:TransferPreview;input:TransferInput}>();
  const [confirmed,confirm]=useState(false);
  const [batch,setBatch]=useState<TransferBatch>();
  const [recent,setRecent]=useState<TransferSummary[]>([]);
  const [revisionList,reload]=useState(0);
  const [historyError,setHistoryError]=useState(false);
  const [loading,setLoading]=useState<Operation>();
  const [error,setError]=useState<unknown>();
  const [uncertain,setUncertain]=useState(false);
  const [stale,setStale]=useState(false);
  const [pausing,setPausing]=useState(false);
  const busy=!!loading;
  const allow=!!target && !!review && canTransfer(props,review.preview,review.input,review.input);
  useEffect(()=>{active.current=true;return ()=>{active.current=false}},[]);
  useEffect(()=>{
    let live=true;
    api.transfers().then(items=>{
      if(live){setRecent(items);setHistoryError(false)}
    }).catch(()=>{if(live)setHistoryError(true)});
    return ()=>{live=false};
  },[id,revisionList,batch?.batch_id,batch?.state]);
  useEffect(()=>{
    if(batch?.state!=="RUNNING" || busy || stale)return;
    let live=true;
    const timer=setTimeout(async()=>{
      try {
        const next=await api.transferBatch(batch.batch_id,batch);
        if(live&&!pending.current)setBatch(next);
      } catch(e) {if(live&&!pending.current){setStale(true);setError(e)}}
    },1000);
    return ()=>{live=false;clearTimeout(timer)};
  },[batch,busy,stale]);
  useEffect(()=>{
    if(review||batch||error)detail.current?.focus();
  },[review,batch?.batch_id,error]);

  function clearPreview() {
    setReview(undefined);confirm(false);setError(undefined);
  }
  async function perform(op:Operation,task:()=>Promise<void>) {
    if(pending.current)return;
    pending.current=true;setLoading(op);lock(true);setError(undefined);
    try {await task()}
    catch(e) {
      if(!active.current)return;
      setError(e);
      if(op==="start") {
        setUncertain(!(e instanceof ApiError && e.status===409));
        reload(n=>n+1);
      }
      if(batch && op!=="export")setStale(true);
    } finally {
      pending.current=false;
      if(active.current){setLoading(undefined);lock(false)}
    }
  }
  function inspect() {
    if(!target||batch||uncertain||!form.current)return;
    void perform("preview",async()=>{
      clearPreview();
      const input=readTransferInput(new FormData(form.current!));
      const preview=await api.previewTransfer(id,revision,input);
      if(active.current)setReview({preview,input});
    });
  }
  function run() {
    if(!allow||!review||!confirmed||batch||uncertain||!form.current)return;
    let matches=false;
    try {matches=canTransfer(props,review.preview,review.input,readTransferInput(new FormData(form.current)))}
    catch { /* Empty or replaced fields invalidate the preview. */ }
    clearPreview();
    if(!matches){
      setError(new ApiError(409,"输入已变化，请重新预览。","STALE_PREVIEW","Inputs changed. Preview again."));
      return;
    }
    void perform("start",async()=>{
      const result=await api.runTransfer(review.preview);
      if(active.current)setBatch(result);
    });
  }
  function open(item:TransferSummary|TransferBatch) {
    void perform("open",async()=>{
      clearPreview();
      const result=await api.transferBatch(item.batch_id,"rows" in item?item:undefined);
      if(result.id!==id || result.revision!==item.revision || result.mode!==item.mode || result.source!==item.source ||
        ("count" in item && item.count!==result.rows.length))throw new Error("Batch mismatch");
      if(active.current){
        setBatch(result);setStale(false);setPausing(false);
      }
    });
  }
  function act(op:TransferCommand|"export") {
    if(!batch||stale||!mayAct(batch,op))return;
    void perform(op,async()=>{
      if(op==="export"){
        const file=await api.transferFile(batch);
        if(!active.current)return;
        const link=document.createElement("a");
        link.href=URL.createObjectURL(file);
        link.download="Shipments-"+batch.batch_id+".xlsx";
        link.click();
        setTimeout(()=>URL.revokeObjectURL(link.href),10000);
      } else {
        const result=await api.transferAction(batch,op);
        if(active.current){setPausing(op==="pause");setBatch(result)}
      }
    });
  }
  const message=error instanceof ApiError && error.errorCode && reason(error.errorCode)!==error.errorCode ?
    reason(error.errorCode):planError(error,lang);
  return <article className="pl-document tx-pane">
    <div className="pl-line"><h2>{flow.name}</h2><span className="pl-version">v{batch?.revision??revision}</span></div>
    <p>{t("跨软件填报","Shipment transfer")} · {target?.label} · {flow.target}</p>
    {!target && <div className="pl-warning">{t("隔离目标不可用。请在应用根目录运行 tests/manual/Start-D16-Practice.cmd。",
      "Practice target unavailable. Run tests/manual/Start-D16-Practice.cmd in the application root.")}</div>}
    {!batch&&target&&<form ref={form} autoComplete="off" onSubmit={e=>{e.preventDefault();inspect()}} onChange={clearPreview}>
      <TransferInputs {...props} disabled={busy||uncertain}/>
    </form>}
    <section className="pl-preview pl-stack" ref={detail} tabIndex={-1}>
      {busy && <small role="status">{loading==="preview"?t("只读检查中…","Checking read-only…"):t("正在等待服务返回…","Waiting for the service…")}</small>}
      {!!error && <div className="pl-warning" role="alert">{message}</div>}
      {uncertain&&<div className="pl-warning" role="alert">{t("批次登记结果未知。请刷新最近批次，按原单号只读核对，勿重投。",
        "Registration unconfirmed. Refresh recent batches and check the original shipment read-only. Do not resubmit.")}</div>}
      {review && <TransferReview lang={lang} mapping={flow.input_mapping} preview={review.preview} allow={allow} busy={busy}
        confirmed={confirmed} confirm={confirm} run={run}/>}
      {batch && <>
        {stale&&<div className="pl-warning" role="alert">{t("状态可能已过期。请刷新原批次，勿重投。","Status may be stale. Refresh the original batch. Do not resubmit.")}</div>}
        <TransferResults key={batch.batch_id} lang={lang} mapping={flow.input_mapping} batch={batch}
          stale={stale} act={act} busy={busy} pausing={pausing}/>
        <div className="pl-line">
          <button data-testid="transfer-refresh" className="pl-btn" disabled={busy} onClick={()=>open(batch)}><RefreshCw/>{t("刷新批次","Refresh batch")}</button>
          <button data-testid="transfer-new" className="pl-link" disabled={busy} onClick={()=>{
            setBatch(undefined);clearPreview();setStale(false);setPausing(false);
          }}>{t("返回填报表单","Back to form")}</button>
        </div>
      </>}
      {historyError&&<div role="alert" className="pl-warning">{t("最近批次不可用，请刷新列表后核对原单。","Recent batches unavailable. Refresh the list to check original records.")}</div>}
      <TransferHistory {...{lang,id,open,busy}} items={recent} reload={()=>reload(n=>n+1)}/>
    </section>
  </article>;
}

function words(lang:Lang) {
  const t=translate(lang);
  const source={manual:t("手工填写","Manual entry"),desktop:t("桌面出库窗口 A","Desktop dispatch A"),
    web:t("本机网页 A","Local web page A"),excel:"Excel"};
  const mode={fill:t("仅填 · 人工接手","Fill only · manual handoff"),submit:t("填写并提交","Fill and submit")};
  const state={RUNNING:t("正在执行","Running"),PAUSED:t("已暂停","Paused"),FROZEN:t("已冻结","Frozen"),
    HANDOFF:t("等待人工接手","Awaiting handoff"),FINISHED:t("队列已结束","Queue ended")};
  const status={READY:t("待处理","Queued"),EXISTING:t("已有记录","Existing"),REUSED:t("同单复用","Repeated row"),
    CONFLICT:t("同号冲突","Conflict"),BLOCKED:t("已拦截","Blocked"),EXCLUDED:t("隐藏行已排除","Hidden · excluded"),
    RUNNING:state.RUNNING,HANDOFF:t("仅填 · 待人工核实","Filled · unverified"),VERIFIED:t("已独立核验","Verified independently"),
    UNVERIFIED:t("提交待核实","Submission unverified"),INPUT_UNVERIFIED:t("输入待核实","Input unverified"),
    REVIEW_REQUIRED:t("需人工复核","Review required")};
  const reason:Record<string,string>={
    SOURCE_CHANGED:t("来源已变化或失联","Source changed or disconnected"),
    TARGET_CHANGED:t("目标窗口或当前记录已变化","Target window or record changed"),
    PLAN_CHANGED:t("流程版本已变化","Workflow changed"),POLICY:t("审批或许可要求未满足","Approval or permit required"),
    PENDING:t("目标有未决任务或草稿，请先核对原记录。","Check pending work or drafts in the target first."),
    CONFLICT:t("同一发运单号对应不同内容","Different values for the same shipment number"),
    DUPLICATE:t("重复单据，不新增","Duplicate · no new entry"),PARTIAL:t("部分输入","Partial input"),
    UNCERTAIN:t("结果待核实","Outcome unverified"),UNAVAILABLE:t("无法核实练习环境","Practice environment unavailable"),
    MANUAL:t("人工处理","Handled manually"),HIDDEN:t("隐藏行","Hidden row"),
  };
  const observation:Record<string,string>={
    ATTEMPTED:t("已尝试","Attempted"),MATCH:t("读回一致","Matched"),DIFFERENT:t("读回不同","Different"),
    UNKNOWN:t("变化未知","Unknown"),NOT_STARTED:t("未触及","Not started")
  };
  const fields={shipment_no:t("发运单号","Shipment number"),recipient:t("收货人","Recipient"),city:t("收货地","Destination"),
    carrier:t("承运商","Carrier"),tracking_no:t("运单号","Tracking number")};
  return {t,source,mode,state,status,observation,fields,reason:(code:string)=>Object.hasOwn(reason,code)?reason[code]:code};
}

type ReportProps={lang:Lang;mapping:Record<string,string>;busy?:boolean};
type Snapshot=TransferBatch|TransferPreview;
const liveLabels={shipment_no:"出库关联号",recipient:"收件单位",city:"目的地",carrier:"物流公司",tracking_no:"面单号"};
const needsReview=(row:TransferRow)=>["CONFLICT","BLOCKED","UNVERIFIED","INPUT_UNVERIFIED","REVIEW_REQUIRED","HANDOFF"].includes(row.status);

function TransferDetails({lang,mapping,data}:{data:Snapshot}&ReportProps) {
  const {t,source,mode,status,reason,observation,fields}=words(lang);
  const {rows}=data;
  const [selected,select]=useState<number>();
  const preview="current" in data;
  const labels=data.source==="web"||data.source==="desktop"?liveLabels:mapping;
  const current=rows.find(r=>r.status==="RUNNING")??rows.find(needsReview)??rows.find(r=>r.status==="READY")??rows[0];
  const active=rows.find(r=>r.line===selected)??current;
  const list=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const pane=list.current;
    const item=pane?.querySelector<HTMLElement>('[aria-pressed="true"]');
    if(pane && item) {
      const top=item.offsetTop-pane.scrollTop;
      if(top<0 || top+item.offsetHeight>pane.clientHeight)pane.scrollTop=item.offsetTop;
    }
  },[active.line]);
  const number=t("原行","Row");
  const blank=t("空","Empty");
  return <>
    <div className="tx-scope">
      <div><small>{t("来源","Source")} · {data.source==="excel"?t("工作表","Worksheet"):t("账套","Account")}</small>
        <p>{source[data.source]} · {data.account}</p>
        <small>{t("来源修订","Source revision")} · {data.source_revision}</small></div>
      <div><small>{t("目标窗口","Target window")} · dispatch-lab</small>
        <p>{data.window_title}</p>
        <small>{t("用途","Mode")} · {mode[data.mode]} · {t("映射","Mapping")} v{data.revision}</small></div>
    </div>
    <div className={"tx-detail"+(rows.length===1?" tx-single":"")}>
      <div ref={list} className="tx-list" aria-label={t("按原行查看","Inspect source rows")}>
        {rows.map(r=><button type="button" key={r.line} data-testid={"transfer-row-"+r.line}
          data-status={r.status} aria-pressed={r.line===active.line} onClick={()=>select(r.line)}>
          <span>{number} {r.line} · <b>{r.values.shipment_no||"—"}</b></span>
          <span className={needsReview(r)?"pl-error":r.status==="VERIFIED"?"pl-good":""}>{status[r.status]}</span>
        </button>)}
      </div>
      <div>
        <div className="pl-line tx-caption">
          <strong>{number} {active.line} · {status[active.status]}</strong>
          {active.reason&&<span>{reason(active.reason)}</span>}
          {!preview && selected!=null && data.state==="RUNNING" &&
            <button type="button" className="pl-link pl-push" onClick={()=>select(undefined)}>{t("跟随当前行","Follow active row")}</button>}
        </div>
        {active.status!=="EXCLUDED" && <table>
          <thead><tr><th>{preview?t("来源 → B","Source → B"):t("目标字段","Target field")}</th>
            <th>{preview?t("B 当前值","Current in B"):t("来源值","Source value")}</th>
            <th>{preview?t("拟填值","Proposed"):t("窗口读回","Readback")}</th></tr></thead>
          <tbody>{keys.map((k,i)=><tr key={k}>
            <th scope="row">
              {preview && <small>{labels[k]} → </small>}{fields[k]}
              <small>{i<3?t("主窗","Main"):t("子窗","Dialog")}</small>
            </th>
            <td>{preview?data.current[k]||<small>{blank}</small>:active.values[k]}</td>
            {preview?<td><b>{active.values[k]}</b></td>:<td data-observation={active.fields[k]}>{observation[active.fields[k]]}</td>}
          </tr>)}</tbody>
        </table>}
        {active.ticket&&<p className="tx-meta">{t("目标记录号","Target ticket")} · {active.ticket}</p>}
        {!preview && <div className="tx-meta">
          <p>{t("动作编号","Action IDs")} · {active.actions.join(" · ")||"—"}</p>
          <p>{t("审计摘要","Audit SHA-256")} · {active.audit_sha256||"—"}</p>
        </div>}
      </div>
    </div>
  </>;
}

type ReviewProps=ReportProps & {preview:TransferPreview;allow:boolean;confirmed:boolean;confirm:(value:boolean)=>void;run:()=>void};
export function TransferReview({lang,preview:p,allow,confirmed,confirm,busy,run,mapping}:ReviewProps) {
  const {t,reason}=words(lang);
  const pending=p.rows.filter(r=>r.status==="READY").length;
  return <div className="pl-stack" data-testid="transfer-review">
    <h3>{t("核对五项填报内容","Review the five fields")} · {p.rows.length} {t("行",p.rows.length===1?"row":"rows")}</h3>
    {!allow && <div className="pl-warning" role="alert">{reason(p.reason)||t("预览与输入或目标不一致，已阻止执行。","Preview, input or target mismatch. Execution blocked.")}
      {" "}{t("请核对来源和原批次，勿重投。","Check the source and original batch. Do not resubmit.")}</div>}
    {!!p.hidden.length&&<p className="pl-warning">{t("隐藏行","Hidden rows")} · {p.hidden.join(", ")}
      {" · "}{t("已排除","Excluded")} {p.rows.filter(r=>r.status==="EXCLUDED").length}</p>}
    <TransferDetails data={p} lang={lang} mapping={mapping}/>
    {allow&&<>
      <label className="pl-ack">
        <input type="checkbox" data-testid="transfer-confirm" disabled={busy} checked={confirmed} onChange={e=>confirm(e.target.checked)}/>
        <span>{t("我已核对来源、目标和各行内容。","I checked the source, target and rows. ")}
          {p.mode==="fill"?t("确认仅填一单，不保存。","Fill one shipment without saving."):
            t("确认向 B 提交 "+pending+" 单。","Submit "+pending+(pending===1?" shipment":" shipments")+" to B.")}
          {t("仍须通过审批和许可检查。"," Approval and permit checks still apply.")}</span>
      </label>
      <div className="pl-line">
        <button className="of-primary" data-testid="transfer-run" disabled={!confirmed||busy} onClick={run}><ShieldCheck/>
          {p.mode==="fill"?t("确认仅填","Confirm fill only"):t("确认填写并提交","Confirm and submit")}</button>
      </div>
    </>}
  </div>;
}

type ResultsProps=ReportProps & {batch:TransferBatch;stale:boolean;pausing:boolean;act:(op:TransferCommand|"export")=>void};
export function TransferResults({batch:b,lang,mapping,busy,stale,pausing,act}:ResultsProps) {
  const {t,state,reason}=words(lang);
  const rows=b.rows;
  const verified=rows.filter(r=>r.status==="VERIFIED").length;
  const skipped=rows.filter(r=>["EXISTING","REUSED","EXCLUDED"].includes(r.status)).length;
  const pending=rows.filter(needsReview);
  const current=rows.find(r=>r.status==="RUNNING");
  const permitted=(op:TransferCommand|"export")=>!stale && mayAct(b,op);
  return <div className="pl-stack" data-testid="transfer-results">
    <div role="status" className="tx-progress">
      <div className="pl-line">
        <h3 data-testid="transfer-state" data-state={b.state}>{state[b.state]}</h3>
        <span>{t("独立核验","Verified")} {verified} / {rows.length} · {t("已有、复用或排除","Existing, repeated or excluded")} {skipped}</span>
      </div>
      {current && <p>{t("当前原行","Active row")} {current.line} · {current.values.shipment_no} · {t("登记动作","Registered actions")} {current.actions.length}
        {" · "}{t("读回一致","Fields matched")} {keys.filter(k=>current.fields[k]==="MATCH").length} / 5</p>}
      <small>{t("批次","Batch")} · {b.batch_id}</small>
    </div>
    {b.state==="HANDOFF"?<div className="pl-warning" role="status">
      {t("仅填已停止，未自动保存。请在 B 核对五项，由人工决定是否保存。之后只读核账，勿重投。",
        "Filling stopped before save. Review all five fields in B and decide whether to save manually. Then reconcile read-only. Do not resubmit.")}</div>:
      (b.state==="FROZEN"||pending.length>0||b.reason) && <div className="pl-warning" role="alert">
        {pending.length>0 && <b>{t("待核实","Unverified")} {pending.length} · {t("原行","Row")} {pending[0].line} · </b>}
        {reason(b.reason)} {t("请保留原窗口，核对已填内容和原单台账。勿重填、清空或保存，勿重投。",
          "Keep the original window open. Check the fields and original ledger. Do not refill, clear or save. Do not resubmit.")}</div>}
    {b.state==="RUNNING" && <small>{pausing?t("已请求暂停，等待当前行结束。","Pause requested. Waiting for the row to finish."):
      t("暂停只停止后续行，不撤回已发动作。","Pausing stops later rows. Sent actions remain in effect.")}</small>}
    {b.state==="PAUSED" && <small>{t("继续前将重验来源、目标和许可，只处理待办行。","Resume checks the source, target and permits before processing queued rows.")}</small>}
    <div className="pl-line">
      {permitted("pause")&&<button className="pl-btn" disabled={busy||pausing} data-testid="transfer-pause" onClick={()=>act("pause")}><Pause/>{t("暂停后续行","Pause after row")}</button>}
      {permitted("resume")&&<button className="pl-btn" disabled={busy} data-testid="transfer-resume" onClick={()=>act("resume")}><Play/>{t("继续待办行","Resume queued rows")}</button>}
      {permitted("reconcile")&&<button className="pl-btn" disabled={busy} data-testid="transfer-reconcile" onClick={()=>act("reconcile")}><SearchCheck/>{t("只读核账","Reconcile read-only")}</button>}
      {permitted("export")&&<button className="pl-btn pl-push" disabled={busy} data-testid="transfer-export" onClick={()=>act("export")}><Download/>{t("导出结果副本","Export a copy")}</button>}
    </div>
    <TransferDetails data={b} lang={lang} mapping={mapping}/>
  </div>;
}
