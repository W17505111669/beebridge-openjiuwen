import {useLayoutEffect,useRef,useState} from "react";
import {AlertTriangle,ArrowRight,CheckCircle2,Pause,Square,Trash2,Undo2,X} from "lucide-react";
import type {Lang} from "../types";
import {api} from "../lib/api";
import {canReview,demoSession,sequence,type Demo,type DemoAction,type DemoMode,type DemoOp,type DemoView} from "../lib/demonstration";
import {translate,type Flow,type PlanCatalog} from "../lib/planSteps";
import {WorkspaceDialog} from "./WorkspaceDialog";
import "./demonstration.css";

type Props={
  lang:Lang; catalog:PlanCatalog; close:()=>void; canReplace:()=>boolean; accept:(flow:Flow)=>void;
};
type ObservationProps={
  lang:Lang; demo:Demo; busy:boolean; error?:DemoView["error"]; close:()=>void;
  command:(op:DemoOp,index?:number)=>void; draft:(reviewed:boolean,declared:boolean)=>void;
};

export function DemonstrationReview({lang,catalog,close,canReplace,accept}:Props) {
  const t=translate(lang);
  const title=t("录制发运示范","Record a shipment demo");
  const [available,setAvailable]=useState<boolean>();
  const [mode,setMode]=useState<DemoMode>("step");
  const [consent,setConsent]=useState(false);
  const [{demo,busy,error},setView]=useState<DemoView>({busy:false});
  const session=useRef<ReturnType<typeof demoSession>|null>(null);
  function exit() {
    session.current?.dispose();
    close();
  }
  useLayoutEffect(()=>{
    const owner=demoSession(setView);
    session.current=owner;
    api.demoInfo().then(info=>{
      if (owner===session.current) setAvailable(info.available===true && !!info.target);
    }).catch(()=>{if (owner===session.current) setAvailable(false)});
    const timer=window.setInterval(owner.refresh,1000);
    window.addEventListener("pagehide",exit);
    return ()=>{
      window.clearInterval(timer);
      window.removeEventListener("pagehide",exit);
      session.current=null;
      owner.dispose();
    };
  },[]);
  const disabled=!available || !!error || busy;
  return <WorkspaceDialog title={title} onClose={exit}>
    <div className="pl-review dm-panel" data-testid="demo-dialog">
      {demo ? <Observation {...{lang,demo,busy,error}} close={exit}
        command={(op,index)=>session.current?.command(demo,op,index)}
        draft={(reviewed,declared)=>{
          if (canReplace()) void session.current?.draft(demo,reviewed,declared,catalog,accept);
        }}/> : <>
        <header className="pl-line">
          <h2>{title}</h2>
          <button className="pl-push" data-testid="demo-close" aria-label={t("关闭","Close")} onClick={exit}><X/></button>
        </header>
        <div className="pl-stack">
          <div className="pl-warning dm-warning"><AlertTriangle/>
            <strong>{t("手工输入会直接改变测试窗口。只用模拟资料，请勿保存发运单。",
              "Manual input changes the test window. Use synthetic data only. Do not save the shipment.")}</strong>
          </div>
          <div>
            <p>{t("仅限通过下列脚本启动的全新受限 FormLab Pro 发运单和所属承运登记子窗。",
              "Use only a fresh, restricted FormLab Pro shipment and its carrier dialog launched with this script.")}</p>
            <code>BeeBridge-Dev/tests/manual/Start-D15-Practice.cmd</code>
            <strong>{t("只在 TEACH 示范，REPLAY 留空供后续演练。","Demonstrate in TEACH only. Leave REPLAY blank for testing.")}</strong>
          </div>
          <p>{t("不输入真实资料、密码或验证码，不做登录、审批或付款。只保留字段引用和动作，不录屏、不监听全局按键、不读剪贴板。临时记录仅在本机会话中保留。",
            "Keep real data, passwords and codes out. No sign-ins, approvals or payments. Only field references and actions are kept locally during this session. No screen capture, global keystrokes or clipboard access.")}</p>
          <label>{t("示范方式","Recording mode")}
            <select data-testid="demo-mode" value={mode} disabled={disabled}
              onChange={e=>{setMode(e.target.value as DemoMode);setConsent(false)}}>
              <option value="step">{t("逐步示范","Step by step")}</option>
              <option value="continuous">{t("连续录制","Continuous recording")}</option>
            </select>
            <span>{mode==="step"?t("逐项声明动作，切到练习窗口演示一项，再回到这里核对。",
              "Declare one action, demonstrate it in the practice window, then return here to confirm."):
              t("按顺序逐项操作，等每项显示后再继续。切走会暂停，须手动继续。",
                "Follow the sequence and wait for each step to appear. Switching away pauses capture until you resume.")}</span>
          </label>
          <p>{t("全程限 5 分钟。关闭或连续 30 秒未连接将丢弃记录，已输入的内容不会撤回。",
            "The session lasts up to 5 minutes. Closing or losing connection for 30 seconds discards the recording. Your manual changes remain.")}</p>
          {error==="expired"?<div role="alert" className="pl-error">{t("录制会话已失效。请关闭并在全新练习窗口重新示范。",
            "Session expired. Close and repeat in a fresh practice window.")}</div>:
            error ? <div role="alert" className="pl-error">{t("无法开始录制。请关闭并检查练习窗口是否全新、可用且没有其他录制。",
            "Recording unavailable. Close and check for a fresh, available practice window with no active session.")}</div> :
            !available && <div role="status" className="pl-error">{available===false?
              t("未检测到受限练习环境。请用上述脚本打开配套控制台。","Practice unavailable. Open the matching console with the script above."):
              t("正在检查练习环境…","Checking practice access…")}</div>}
          <label className="pl-ack">
            <input type="checkbox" data-testid="demo-consent" disabled={disabled} checked={consent}
              onChange={e=>setConsent(e.target.checked)}/>
            {t("我已核对练习环境，同意仅录制本次模拟操作的结构。","I checked the practice environment and consent to recording the structure of this demo.")}
          </label>
        </div>
        <footer className="pl-line">
          <button className="pl-push of-primary" data-testid="demo-start" disabled={disabled||!consent}
            onClick={()=>{if (!disabled && consent) void session.current?.start(mode)}}>
            {busy?t("准备中…","Preparing…"):t("开始示范","Start demo")}
          </button>
        </footer>
      </>}
    </div>
  </WorkspaceDialog>;
}

function demoText(lang:Lang) {
  const t=translate(lang);
  const actions:Record<DemoAction,string>={
    shipment_no:t("发运单号","Shipment number"), recipient:t("收货人","Recipient"), city:t("收货地","Destination"),
    ship_open:t("登记承运商","Register carrier"),carrier:t("承运商","Carrier"),tracking_no:t("运单号","Tracking number"),
    ship_apply:t("应用承运商","Apply carrier")
  };
  const states:Record<Demo["state"],string>={
    ready:t("等待声明","Ready"), armed:t("等待练习窗口","Waiting for practice window"),
    recording:t("录制中","Recording"),confirm:t("等待核对","Confirm change"),paused:t("已暂停","Paused"),
    review:t("回看示范","Review recording"),blocked:t("录制中断","Recording blocked")
  };
  const reasons:Record<Demo["reason"],string>={
    "":"",focus:t("练习窗口已离开前台。","The practice window lost focus."),
    paused:t("已手动暂停。","Paused manually."),timeout:t("已超时，临时记录已清除。","Timed out. Temporary steps were cleared."),
    gap:t("步骤缺失或顺序有误。","Missing step or unexpected order."),target:t("无法确认原练习窗口。","Could not verify the original window."),
    unsafe:t("发现未授权的控件或操作。","Unexpected control or action."),incomplete:t("提前结束，步骤不完整。","Recording ended before all steps were captured.")
  };
  return {t,actions,states,reasons};
}

export function Observation({lang,demo,busy,error,close,command,draft}:ObservationProps) {
  const {t,actions,states,reasons}=demoText(lang);
  const {state,mode,expected,steps,reason}=demo;
  const review=canReview(demo);
  const blocked=state==="blocked" || state==="review" && !review;
  const locked=busy || !!error;
  const action=expected && actions[expected];
  const at=expected?sequence.indexOf(expected)+1:0;
  const current=state==="confirm" || state==="recording" && steps.at(-1)?.confirmed===false;
  const dismiss=t("关闭并丢弃录制","Close and discard recording");
  return <>
    <header className="pl-line dm-bar">
      <h2 data-testid="demo-state" role="status" data-state={error?"unknown":state} data-expected={expected}>
        {error?t("状态待核实","Status unknown"):blocked?states.blocked:states[state]}
      </h2>
      <small>TEACH · {mode==="step"?t("逐步","Step by step"):t("连续","Continuous")}</small>
      <div className="pl-line pl-push">
        <button data-testid="demo-pause" disabled={locked || !["armed","recording"].includes(state)}
          onClick={()=>command("pause")}><Pause/>{t("暂停","Pause")}</button>
        <button data-testid="demo-finish" disabled={locked || review || blocked}
          onClick={()=>command("finish")}><Square/>{t("结束","Finish")}</button>
        <button data-testid="demo-discard" className="pl-error" onClick={close}><Trash2/>{t("丢弃","Discard")}</button>
        <button data-testid="demo-close" onClick={close} aria-label={dismiss} title={dismiss}><X/></button>
      </div>
    </header>
    <div className="pl-stack" key={state}>
      {error ? <div className="pl-warning" role="alert">{t("状态已变化或连接中断。请停止输入，等待重新核对。若无法恢复，请丢弃并在全新练习窗口重新示范。",
        "Status changed or connection lost. Stop typing while we check. If unavailable, discard and start again with a fresh practice window.")}</div> :
        blocked ? <div className="pl-warning" role="alert">{reasons[reason]}{t("证据不足，无法生成草稿。请丢弃后在全新练习窗口重新示范。",
          "Evidence incomplete. No draft is available. Discard and repeat in a fresh practice window.")}</div> :
        review ? <p>{t("请核对每步的窗口、来源和完成条件。拆分或合并仅调整回看分组，草稿仍按登记、应用、保存三步编排。",
          "Review each target, source and success condition. Splitting and merging group the review only. The draft uses register, apply and save.")}</p> :
        <div className="dm-next">
          <div className="pl-line">
            <h3>{at}/7 · {at<5?t("发运单","Shipment"):t("承运登记","Carrier dialog")} · {action}</h3>
            {state==="ready" && <button className="of-primary pl-push" data-testid="demo-arm" disabled={locked || !expected}
              onClick={()=>command("arm")}>{t("声明这一步","Declare step")}</button>}
            {state==="confirm" && <button className="of-primary pl-push" data-testid="demo-confirm" disabled={locked}
              onClick={()=>command("confirm")}>{t("确认这一步","Confirm step")}</button>}
            {state==="paused" && <button className="of-primary pl-push" data-testid="demo-resume" disabled={locked || !demo.can_resume}
              onClick={()=>command("resume")}>{t("继续录制","Resume")}</button>}
          </div>
          <p>{current?t("已观察到变化。请回到控制台，核对下方待确认项后再确认。",
            "Change observed. Return to the console and check the pending step below before confirming."):
            state==="paused"?reasons[reason]+t("暂停期间不补录。点击继续后再切回同一练习窗口。",
              " Changes while paused are skipped. Resume here before returning to the same practice window."):
            state==="ready"?t("声明后切到指定的 FormLab Pro 窗口，看到“录制中”再操作。","Declare the step and switch to FormLab Pro. Wait for Recording before acting."):
            state==="armed"?t("请切到指定的 FormLab Pro 窗口，看到“录制中”再操作。","Switch to the designated FormLab Pro window. Wait for Recording before acting."):
            mode==="step"?t("只演示当前一项，等下方出现记录再切回控制台。","Perform only this action. Wait for it to appear below, then return to the console."):
              t("每次操作一项，看到下一项提示再继续。切走会暂停。","Perform one action at a time. Wait for the next prompt. Switching away pauses capture.")}</p>
          <small>{sequence.map(k=>actions[k]).join(" → ")}</small>
        </div>}
      {!review && <div className="pl-warning">{t("仅用模拟资料，请勿保存或输入密码。提前结束会留下断点，丢弃不会撤回手工输入。",
        "Synthetic data only. Do not save or enter passwords. Finishing early blocks the draft. Discarding leaves manual input in place.")}</div>}
      <div>
        <div className="pl-line">
          <h3>{t("已观察的步骤","Observed steps")} · {steps.length}</h3>
          {review && <button className="pl-push pl-btn" data-testid="demo-undo" disabled={locked || !demo.can_undo}
            onClick={()=>command("undo")}><Undo2/>{t("撤销分组","Undo grouping")}</button>}
        </div>
        <ol data-testid="demo-steps" className="dm-steps">{steps.map((step,i)=>{
          const fill=step.action==="fill";
          const next=steps[i+1];
          const merge=fill && next?.action==="fill" && step.window===next.window;
          return <li key={i}>
            <span className="pl-number">{i+1}</span>
            <div>
              <b>{step.action==="fill"?t("填写","Fill")+" · "+step.fields.map(k=>actions[k]).join(t("、",", ")):actions[step.action]}</b>
              <small>{step.window==="current"?t("发运单主窗","Shipment window"):t("所属承运登记子窗","Linked carrier dialog")} · {
                fill?t("运行时表单 → 同名字段读回一致","Runtime form → matching field readback"):
                step.action==="ship_open"?t("主窗单头 → 所属子窗就绪","Shipment header → linked dialog ready"):
                  t("子窗承运信息 → 原窗带回两项","Carrier details → both fields returned to the original window")}</small>
            </div>
            {!step.confirmed?<strong className="pl-error">{t("待确认","Pending")}</strong>:
              review && fill && (merge || step.fields.length>1)?<div className="pl-line">
                {step.fields.length>1 && <button className="pl-link" data-testid={"demo-split-"+i} disabled={locked}
                  onClick={()=>command("split",i)}>{t("拆分","Split")}</button>}
                {merge && <button className="pl-link" data-testid={"demo-merge-"+i} disabled={locked}
                  onClick={()=>command("merge",i)}>{t("合并下一项","Merge next")}</button>}
              </div>:<CheckCircle2 className="pl-good" aria-label={t("已记录","Recorded")}/>}
          </li>;
        })}</ol>
      </div>
      {review && !error && <Acknowledgements key={demo.revision} lang={lang} busy={busy} draft={draft}/>}
    </div>
  </>;
}

function Acknowledgements({lang,busy,draft}:Pick<ObservationProps,"lang"|"busy"|"draft">) {
  const t=translate(lang);
  const [reviewed,setReviewed]=useState(false);
  const [declared,setDeclared]=useState(false);
  return <>
    <div className="pl-warning">{t("两次转场各等 5 秒。核对不符或超时即停止，转人工处理，勿重试。请在空白的 REPLAY 窗口用另一张模拟单验证。",
      "Allow 5 seconds for each transition. Stop for manual review on timeout or mismatch. Do not retry. Test a different shipment in the blank REPLAY window.")}</div>
    <label className="pl-ack">
      <input type="checkbox" data-testid="demo-reviewed" disabled={busy} checked={reviewed} onChange={e=>setReviewed(e.target.checked)}/>
      {t("我已核对所有步骤。运行时使用新表单，不带入示范值。","I reviewed all steps. The workflow will use new form data and omit demo values.")}
    </label>
    <label className="pl-ack">
      <input type="checkbox" data-testid="demo-declare" disabled={busy} checked={declared} onChange={e=>setDeclared(e.target.checked)}/>
      {t("另加保存步骤。运行时重新查重并审批，获许可后在原窗保存一次。按单号独立核账，回执不代表入账。",
        "Add a save step. Check duplicates and approvals again at runtime. Save once in the original window only with a permit. Verify independently by shipment number. A receipt alone is insufficient.")}
    </label>
    <div className="pl-line">
      <small>{t("只生成未绑定草稿，不会保存或发布。","Creates an unbound draft only. No save or publish.")}</small>
      <button className="of-primary pl-push" data-testid="demo-draft" disabled={busy || !reviewed || !declared}
        onClick={()=>draft(reviewed,declared)}>{t("送入流程编辑器","Send to editor")}<ArrowRight/></button>
    </div>
  </>;
}
