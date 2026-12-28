import React,{useEffect,useId,useRef,useState} from "react";
import {ScanEye} from "lucide-react";
import {api,ApiError} from "../lib/api";
import {diagnosticText} from "../lib/desktopDiagnostic";
import {candidateIndex,model,provider,sessionDuration,type Capability,type VisionPreview,type MatchReason,type Report,type Usage,type VisionTarget} from "../lib/windowsVision";
import type {BindingControl} from "../lib/binding";
import type {Control} from "../lib/noCode";
import type {Lang} from "../types";
import {translate} from "./NoCodeParts";
import "./windowsVision.css";

type Teaching={controls:Control[];disabled:string[];choose:(index:number)=>void};
type Props={lang:Lang;target:VisionTarget;teaching?:Teaching;mapping?:BindingControl[]};
type Session=ReturnType<typeof api.windowsVision.connect>;
type Phase=
  | {step:"start"|"probe"|"preview"|"analyze"}
  | {step:"verified";usage:Usage}
  | {step:"approval";frame:VisionPreview}
  | {step:"done";report:Report & Usage;frame:VisionPreview}
  | {step:"stopped";reason:string};

export function CandidateList({lang,report,teaching,mapping,image}:Omit<Props,"target"> & {report:Report;image?:string}) {
  const t=translate(lang);
  const {coverage}=report;
  const [highlight,setHighlight]=useState(-1);
  const marker=useRef<HTMLSpanElement>(null);
  const [x,y,w,h]=report.fields[highlight]?.box ?? [];
  useEffect(()=>{
    if (highlight>=0) marker.current?.scrollIntoView({block:"nearest",inline:"nearest"});
  },[highlight]);
  const roles={
    input:t("文本","Text"),choice:t("选项","List"),date:t("日期","Date"),check:t("勾选框","Checkbox"),
    message:t("消息","Message"),navigate:t("导航","Navigation"),save:t("保存","Save"),table:t("表格","Table"),unknown:t("未知","Unknown"),
  };
  const states={bound:t("已匹配","Matched"),visual:t("仅图像可见","Image only"),
    review:t("待核对","Review"),blocked:t("已阻止","Blocked")};
  const reasons:Record<MatchReason,string>={
    native_match:t("与本机控件唯一匹配","Unique match to a local control"),
    message:t("消息区域，不能填写","Message area cannot accept input"),
    restricted:t("敏感或受限区域","Sensitive or restricted area"),
    read_only:t("控件只读或已禁用","Read-only or disabled control"),
    wrong_kind:t("控件类型不一致","Control types differ"),
    ambiguous:t("无法唯一确定对应控件","No unique control match"),
    label_conflict:t("标签不一致，请核对原窗口","Labels differ. Check the original window"),
    occupied:t("控件已有内容，不能覆盖","Control contains data. Do not overwrite"),
    visual_only:t("图像中可见，未找到本机控件","Visible in the image only. No local control found"),
    manual_action:t("操作用途需人工确认","Confirm the purpose of this action manually"),
  };
  return <div>
    <h3>{t("候选输入项","Input candidates")} {report.inputs} · {t("待核对","Unresolved")} {report.unresolved}</h3>
    {coverage && <p data-testid="wv-coverage">
      {t("未匹配的本机输入项","Unmatched local inputs")} {coverage.missing}
      {" · "}{t("疑似必填待核对","Possibly required, unresolved")} {coverage.required_unresolved}
      {" · "}{t("保存按钮匹配","Save matches")} {coverage.save_matches} ({t("禁用","disabled")} {coverage.save_disabled})
      {" · "}{t("查阅按钮匹配","Lookup matches")} {coverage.lookup_matches} ({t("禁用","disabled")} {coverage.lookup_disabled})
      <br/>{t("仅供核对，不授权点击或保存。","For review only. These matches never authorize clicks or saves.")}
    </p>}
    {report.overflow && <p className="wv-alert">{t("超过 10 项。请核对完整表单，勿截取前 10 项继续。",
      "Over 10 inputs. Review the entire form before proceeding. Do not use just the first 10.")}</p>}
    <p>{teaching ? t("选中仅定位到下方可用控件。逐项确认用途，不能确定时请停止示范。",
      "Select to locate an available control below. Verify its purpose before teaching. Stop if unsure.") :
      t("请在下方手动核对并标定。对照结果不会更改映射、填写或提交单据。",
        "Review and map controls manually below. These results cannot change mappings, fill or submit a form.")}</p>
    {image && <figure>
      <div className="wv-image"><div className="wv-canvas">
        <img alt={t("本次已发送的预览图","Preview image sent for this review")} src={"data:image/png;base64,"+image}/>
        {highlight>=0 && <span ref={marker} aria-hidden="true" style={{
          left:x*100+"%",top:y*100+"%",width:w*100+"%",height:h*100+"%"}}/>}
      </div></div>
      <figcaption aria-live="polite">{highlight<0 ? t("可在图上高亮任一候选项，包括未匹配项。","Highlight any candidate on the image, including unmatched items.") :
        <>{t("高亮候选项","Highlighted candidate")} #{highlight+1} · <bdi>{report.fields[highlight].label}</bdi></>}</figcaption>
    </figure>}
    {!report.fields.length && <p>{t("未识别到候选项。请人工核对窗口。","No candidates found. Check the window manually.")}</p>}
    <ol className="wv-fields">{report.fields.map((row,i)=>{
      const index=teaching ? candidateIndex(row,teaching.controls,teaching.disabled) : -1;
      const mapped=mapping?.findIndex(c=>row.state==="bound" && c.key===row.control_id && c.role==="input") ?? -1;
      return <li key={i} data-state={row.state}>
        <div><bdi>{row.label}</bdi>
          <small>{roles[row.role]}{row.required && t(" · 可能必填"," · Possibly required")}
            {row.matches!==undefined && t(" · 重叠控件 "," · Overlapping controls ")+row.matches}
          </small>
          {row.reason && <small>{reasons[row.reason]}</small>}
        </div>
        <strong>{states[row.state]}</strong>
        {image && <button type="button" aria-pressed={highlight===i} onClick={()=>setHighlight(highlight===i ? -1 : i)}>
          {t("图上高亮","Highlight")} #{i+1}
        </button>}
        {mapped>=0 && <span>{t("控件 #","Control #")}{mapped+1}</span>}
        {teaching && index>=0 && <button type="button" onClick={()=>teaching.choose(index)}>
          {t("选中","Select")} #{index+1}
        </button>}
      </li>;
    })}</ol>
  </div>;
}

export function UsageSummary({lang,usage}:{lang:Lang;usage:Usage}) {
  const t=translate(lang);
  const last=usage.last_usage;
  return <>
    <small>{t("累计调用","Calls")} {usage.calls}/8 · {usage.tokens ?? "—"} tokens · {usage.elapsed_ms} ms</small>
    {last && <small>{t("上次调用（tokens）","Last call (tokens)")} · {t("输入","Input")} {last.input_tokens ?? "—"}
      {" · "}{t("输出","Output")} {last.output_tokens ?? "—"} · {t("输出上限","Output cap")} {last.limit}
    </small>}
  </>;
}

export function PreviewApproval({lang,frame,loaded,onLoad,onError,confirm}:{
  lang:Lang;frame:VisionPreview;loaded:boolean;onLoad:()=>void;onError:()=>void;
  confirm:(text:string,action:string,available:boolean)=>React.ReactNode;
}) {
  const t=translate(lang);
  const layout=frame.frame_kind==="layout";
  return <>
    <p className="wv-alert">{layout ?
      t("本机重绘的布局图显示空白控件轮廓、已核实的邻近标签和控件类型。图中也可能显示允许识别的保存和查阅按钮的标签、位置及禁用外观。没有窗口原始像素或字段值。若标签含敏感信息请关闭。",
        "This locally redrawn layout shows blank control outlines, verified nearby captions and control types. Allowlisted save and lookup buttons may also show their labels, positions and disabled appearance. It contains no raw window pixels or field values. Close if any caption is sensitive.") :
      t("遮罩图仍可能包含敏感内容。请检查整张图，发现敏感内容请立即关闭。",
        "A masked image may still show sensitive content. Inspect the complete image and close if any remains.")}
      {" "}{t("预览有效期 90 秒。","Preview valid for 90 seconds.")}</p>
    <div className="wv-image"><img alt={layout?t("待确认的布局图","Layout awaiting approval"):t("待确认的遮罩图","Masked image awaiting approval")}
      src={"data:image/png;base64,"+frame.image} onLoad={onLoad} onError={onError}/></div>
    {confirm(t("我已检查"+(layout?"布局图":"遮罩图")+"，允许向上述外部服务发送这 1 张图及 "+frame.anchors+" 条位置提示，用于识别字段。提示仅含数字框选范围、行列号和控件类型标记，不含字段值。",
      "I checked the "+(layout?"layout":"masked image")+". Send this image and "+frame.anchors+" location hints to the external service above for field detection. Hints contain only numeric boxes, row and column numbers and control type indicators, never field values."),
      t("发送 1 张图并识别","Send 1 image and analyze"),loaded)}
  </>;
}

function failure(e:unknown,lang:Lang) {
  const t=translate(lang);
  if (e instanceof ApiError ? e.errorCode==="TRUNCATED" : e instanceof Error && e.message==="TRUNCATED")
    return t("模型回复达到输出上限，已停止。不会自动重试。","The model reached its output cap. Review stopped without retrying.")+" · TRUNCATED";
  const messages:Record<string,string>={
    AUTH:t("请核对临时密钥或已保存的视觉模型凭据。","Check the temporary key or saved vision credential."),
    DESTINATION:t("视觉模型或服务地址不匹配。","The model or service address does not match."),
    VISION_MISMATCH:t("未通过两张合成图的读图验证。","The model failed the two-image check."),
    WRONG_MODEL:t("返回的模型不匹配。","Unexpected model in response."),
    BAD_RESPONSE:t("模型回复格式无效，已停止识别。请人工核对窗口。","Invalid model response. Analysis stopped. Check the window manually."),
    PROVIDER:t("模型服务未能处理请求。请核对服务状态及图像支持情况。","The provider could not process the request. Check service status and image support."),
    FRAME_REFUSED:t("无法确认空白窗口和遮罩范围。请检查窗口、弹窗和敏感内容。","Blank form or masking could not be verified. Check dialogs and sensitive content."),
    STALE:t("窗口已变化或预览已过期。请重新核对目标。","The window changed or the preview expired. Check the target again."),
    BUSY:t("其他对照会话仍在运行。请先关闭原会话。","Another session is active. Close it first."),
    NOT_VERIFIED:t("会话已失效。请重新验证。","Session expired. Verify again."),
    BUDGET:t("已到调用或耗时上限。请核对用量。","Call or time limit reached. Check usage."),
    RATE_LIMIT:t("服务已限流。请核对配额。","Rate limit reached. Check your quota."),
    LOCAL_ONLY:t("当前仅允许本机操作。","Only local operations are allowed."),
    TIMEOUT:t("服务响应超时。","The service timed out."),
    NETWORK:t("连接中断。","Connection interrupted."),
  };
  if (e instanceof ApiError) {
    const detail=diagnosticText(e.diagnostic,lang);
    if (detail) return detail;
    if (typeof e.errorCode==="string" && Object.hasOwn(messages,e.errorCode)) return messages[e.errorCode]+" · "+e.errorCode;
  }
  return t("无法核实结果。请在本机检查服务和目标窗口。","Result unavailable. Check the local service and target window.");
}

function ReviewSession({lang,target,teaching,mapping,cap,close,onCloseError}:Props & {cap:Capability;close:()=>void;onCloseError:()=>void}) {
  const t=translate(lang);
  const [phase,setPhase]=useState<Phase>({step:"start"});
  const [saved,setSaved]=useState(false);
  const [approved,setApproved]=useState(false);
  const [loaded,setLoaded]=useState(false);
  const [validKey,setValidKey]=useState(false);
  const keyInput=useRef<HTMLInputElement>(null);
  const active=useRef<Session|undefined>(undefined);
  const expires=useRef<ReturnType<typeof setTimeout>|undefined>(undefined);
  const lock=useRef(false);
  const step=phase.step;
  const busy=step==="probe" || step==="preview" || step==="analyze";
  const url=saved ? cap.base_url : provider;

  useEffect(()=>{
    const cancel=()=>{
      clearTimeout(expires.current);
      const old=active.current;
      active.current=undefined;
      if (old) void old.close().catch(onCloseError);
    };
    const hide=()=>{cancel();close();};
    window.addEventListener("pagehide",hide);
    return ()=>{window.removeEventListener("pagehide",hide);cancel();};
  },[]);
  useEffect(()=>{
    if (step==="stopped") {
      clearTimeout(expires.current);
      void active.current?.close().catch(onCloseError);
    }
  },[step]);
  const deadline=phase.step==="approval" ? phase.frame.expiresAt : undefined;
  useEffect(()=>{
    if (!deadline) return;
    const timer=setTimeout(()=>{
      setPhase(current=>current.step==="approval" ? {step:"stopped",reason:t("预览已过期，未发送预览图。","Preview expired. No preview image sent.")} : current);
      setApproved(false);
    },Math.max(0,deadline-Date.now()));
    return ()=>clearTimeout(timer);
  },[deadline,lang]);

  async function advance() {
    if (!approved || lock.current || busy) return;
    lock.current=true;
    setApproved(false);
    let session=active.current;
    try {
      if (step==="start") {
        const input=keyInput.current;
        const key=input?.value ?? "";
        if (input) input.value="";
        setValidKey(false);
        if (saved ? !cap.saved : !/^[!-~]{12,240}$/.test(key)) return;
        session=api.windowsVision.connect(target);
        active.current=session;
        expires.current=setTimeout(()=>{
          if (active.current===session) {
            active.current=undefined;
            void session?.close().catch(onCloseError);
            close();
          }
        },sessionDuration);
        setPhase({step:"probe"});
        const usage=await session.probe(saved ? {savedUrl:url} : {key},true);
        if (active.current===session) setPhase({step:"verified",usage});
      } else if (session && (step==="verified" || step==="done")) {
        setLoaded(false);
        setPhase({step:"preview"});
        const frame=await session.preview(true);
        if (active.current===session) setPhase({step:"approval",frame});
      } else if (session && step==="approval" && loaded) {
        setPhase({step:"analyze"});
        const report=await session.analyze(true);
        if (active.current===session) setPhase({step:"done",report,frame:phase.frame});
      }
    } catch(e) {
      if (active.current!==session) return;
      const sent=step==="approval" ? t("预览图可能已发出，请勿重发。","The preview may have been sent. Do not resend.") :
        step==="start" ? t("合成图可能已发出，未发送窗口图像。","Test images may have been sent. No window image sent.") :
        t("本次预览未发送窗口图像。","No window image sent for this preview.");
      setPhase({step:"stopped",reason:failure(e,lang)+" "+sent});
    } finally { lock.current=false; }
  }
  const usage=phase.step==="verified" ? phase.usage : phase.step==="done" ? phase.report :
    phase.step==="approval" ? phase.frame : undefined;
  const confirm=(text:string,action:string,available=true)=><>
    <label className="wv-check"><input type="checkbox" checked={approved} disabled={!available}
      onChange={e=>setApproved(e.target.checked)}/><span>{text}</span></label>
    <button type="button" className="of-primary cb-primary" disabled={!available || !approved} onClick={advance}>{action}</button>
  </>;
  return <div className="wv-body">
    <div className="wv-row">
      <strong>{target.mode} · {url} · {model}</strong>
      <button type="button" onClick={close}>{busy ? t("取消并关闭","Cancel and close") : t("关闭并清除","Close and clear")}</button>
    </div>
    <p>{t("仅识别字段。模型无权操作、填写或保存。关闭会话无法撤回已发图像，请在服务商处撤销临时密钥。",
      "Field detection only. The model cannot act, fill or save. Closing cannot recall sent images. Revoke temporary keys with the provider.")}</p>
    <div role="status" aria-live="polite">
      {step==="probe" && t("正在验证两张合成图…","Checking two generated images…")}
      {step==="verified" && t("读图验证通过。尚未发送窗口图像。","Image check passed. No window image sent.")}
      {step==="preview" && t("正在本机生成预览…","Preparing a local preview…")}
      {step==="analyze" && t("正在核对窗口并请求识别。图像可能已发出。","Checking the window and requesting analysis. The image may have been sent.")}
      {step==="done" && (phase.frame.frame_kind==="layout" ?
        t("已发送一张布局图并收到识别结果。","One layout sent. Results received.") :
        t("已发送一张遮罩图并收到识别结果。","One masked image sent. Results received."))}
      {usage && <UsageSummary lang={lang} usage={usage}/>}
    </div>
    {phase.step==="stopped" && <div className="wv-alert" role="alert">{phase.reason}</div>}
    {step==="start" && <>
      {cap.saved && <label className="wv-check"><input type="checkbox" checked={saved} onChange={e=>{
        setSaved(e.target.checked);setApproved(false);setValidKey(false);
      }}/>{t("本次使用已保存的视觉模型密钥","Use the saved vision credential for this session")}</label>}
      {!saved && <label>{t("临时 API 密钥（仅本次会话）","Temporary API key for this session")}
        <input type="password" ref={keyInput} autoComplete="off" spellCheck={false} maxLength={240}
          onInput={e=>{setValidKey(/^[!-~]{12,240}$/.test(e.currentTarget.value));setApproved(false);}}/>
      </label>}
      {confirm(t("允许向上述服务发送两张生成的测试图，可能产生费用。此步骤不采集窗口。",
        "Send two generated test images to the service above. Charges may apply. This step does not capture a window."),
        t("验证读图能力","Verify image support"),saved || validKey)}
    </>}
    {phase.step==="done" && <CandidateList lang={lang} report={phase.report} image={phase.frame.image} mapping={mapping} teaching={target.mode==="A" ? teaching : undefined}/>}
    {(step==="verified" || step==="done") && confirm(t("我确认目标是空白测试表单，只使用合成数据，允许在本机截取此窗口并预览。",
      "This is a blank test form with synthetic data only. Capture this window for local preview."),
      t("生成本机预览","Preview locally"))}
    {phase.step==="approval" && <PreviewApproval lang={lang} frame={phase.frame} loaded={loaded} confirm={confirm}
      onLoad={()=>setLoaded(true)}
      onError={()=>setPhase({step:"stopped",reason:t("无法显示预览，未发送。","Preview unavailable. Image not sent.")})}/>}
  </div>;
}

export function canRetryCapability(error:unknown,online:boolean) {
  if (!online) return false;
  if (error instanceof ApiError && error.errorCode==="TRUNCATED")return false;
  if (error instanceof ApiError) return error.status===408 || error.status===429 || error.status>=500;
  return error instanceof TypeError || (error instanceof Error && error.name==="TimeoutError");
}

export function WindowsVisionReview(props:Props) {
  const {lang,target}=props;
  const t=translate(lang);
  const id=useId();
  const [cap,setCap]=useState<Capability>();
  const [open,setOpen]=useState(false);
  const [closeError,setCloseError]=useState(false);
  const [mode,setMode]=useState<"B1"|"B2">("B2");
  const [attempt,setAttempt]=useState(0);
  const [retry,setRetry]=useState(false);
  useEffect(()=>{
    if (window.location.protocol!=="http:" || window.location.hostname!=="127.0.0.1") return;
    const controller=new AbortController();
    void api.windowsVision.capability(controller.signal).then(value=>{
      if (!controller.signal.aborted) setCap(value);
    }).catch(error=>{
      if (!controller.signal.aborted) setRetry(canRetryCapability(error,navigator.onLine));
    });
    return ()=>controller.abort();
  },[attempt]);
  if (!cap && retry) return <div className="wv-review">
    <p role="status">{t("暂时无法检查本机字段对照服务。","Could not check the local field review service.")}</p>
    <button type="button" onClick={()=>{setRetry(false);setAttempt(value=>value+1);}}>
      {t("重新检查本机服务","Retry local check")}
    </button>
  </div>;
  if (!cap) return null;
  const current=target.mode==="A" ? target : {...target,mode};
  return <div className="wv-review">
    <button type="button" aria-expanded={open} aria-controls={id} onClick={()=>setOpen(!open)}>
      <ScanEye size={17} aria-hidden="true"/>{t("Windows 字段对照 · 外部视觉模型","Windows field review · External vision model")}
    </button>
    {open && <div id={id}>
      {target.mode!=="A" && <label>{t("已登记窗口来源（不会启动程序）","Registered window source (no app launch)")}
        <select value={mode} onChange={e=>setMode(e.target.value==="B1" ? "B1" : "B2")}>
          <option value="B1">{t("B1 · 我刚手动启动","B1 · I just launched it manually")}</option>
          <option value="B2">{t("B2 · 已在运行","B2 · Already running")}</option>
        </select>
      </label>}
      <ReviewSession key={JSON.stringify(current)} {...props} target={current} cap={cap} close={()=>setOpen(false)}
        onCloseError={()=>setCloseError(true)}/>
    </div>}
    {closeError && <p className="wv-alert" role="alert">{t("未确认主机会话已关闭。请停止联调并在服务商处撤销临时密钥。",
      "Host closure was not confirmed. Stop testing and revoke the temporary key with the provider.")}</p>}
  </div>;
}
