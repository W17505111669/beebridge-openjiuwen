import {useEffect, useRef, useState} from "react";
import {MessageCircleQuestion, Send} from "lucide-react";
import {api, ApiError} from "../lib/api";
import {tr} from "../lib/i18n";
import type {Lang} from "../types";

type Props = {
  lang:Lang; profileId:string; binding?:string; runId?:string; provided:string[]; busy:boolean;
};

export function DesktopHelp({lang,profileId,binding,runId,provided,busy}:Props) {
  const t=(zh:string,en:string)=>tr(lang,zh,en);
  const [question,setQuestion]=useState("");
  const [remote,setRemote]=useState(false);
  const [loading,setLoading]=useState(false);
  const [error,setError]=useState("");
  const [reply,setReply]=useState<Awaited<ReturnType<typeof api.askDesktop>>>();
  const generation=useRef(0);
  const disabled=!binding || loading || busy;
  const inputs=JSON.stringify(provided);
  const reasonMessages:Record<string,[string,string]>={
    NO_MODEL:["本次未调用模型。请检查配置和本轮远端授权。","No model was called. Check configuration and permission."],
    MODEL_TIMEOUT:["模型回复超时，已显示本机诊断。","The model timed out. Showing local checks."],
    MODEL_AUTH:["模型服务拒绝了凭据或访问权限，已显示本机诊断。","Model access was denied. Showing local checks."],
    MODEL_QUOTA:["模型额度不足或请求受限，已显示本机诊断。","The model is rate-limited or out of quota."],
    MODEL_UNAVAILABLE:["模型服务请求失败，已显示本机诊断。","The model request failed. Showing local checks."],
    MODEL_FORMAT:["无法解析模型返回的内容或工具请求，已显示本机诊断。","The model response or tool request could not be parsed."],
    UNVERIFIED_MODEL:["模型已回复，但内容未通过答复校验，已显示本机诊断。","The model replied, but the answer failed validation."],
  };
  const reasonMessage=reply && Object.hasOwn(reasonMessages,reply.reason) ? reasonMessages[reply.reason] : undefined;
  useEffect(()=>{
    generation.current++;
    setReply(undefined);
    setError("");
    setLoading(false);
    setRemote(false);
    return ()=>{generation.current++;};
  },[profileId,binding,runId,inputs]);

  async function ask(value:string) {
    if (disabled || !binding || !value.trim()) return;
    const version=++generation.current;
    setError("");
    setReply(undefined);
    setQuestion(value);
    setLoading(true);
    setRemote(false);
    try {
      const response=await api.askDesktop({profile_id:profileId,window_binding:binding,run_id:runId || "",
        question:value.trim(),provided,allow_remote:remote});
      if (generation.current===version) setReply(response);
    } catch (err) {
      if (generation.current===version) setError(err instanceof ApiError ? err.message :
        t("问答服务暂不可用。请保留原窗口，查看运行报告。","Assistant unavailable. Keep the window open and review the run."));
    } finally {
      if (generation.current===version) setLoading(false);
    }
  }

  return <details className="rounded-lg border border-slate-200 bg-white p-3 text-xs">
    <summary className="cursor-pointer font-semibold text-blue-800">
      <MessageCircleQuestion className="mr-1 inline" size={16}/>
      {t("询问当前状态 · 报错分析与辅助识别","Ask about this screen · Errors and field identification")}
    </summary>
    <div className="mt-3 space-y-2.5">
      <p>{binding ? t("只读分析。仅提供问题、控件结构和运行状态，不附截图或字段值。请勿在问题中输入敏感数据。",
        "Read only. Uses the question, control structure and status without screenshots or form values. Omit sensitive data.")
        : t("请先重新选窗并识别。","Choose and scan the window first.")}</p>
      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={disabled} className="rounded border border-blue-200 px-2 py-1 text-blue-700"
          onClick={()=>ask(t("为什么这次没有保存？请解释错误并说明下一步应核对什么。","Why was this entry not saved? What should I check?"))}>
          {t("为什么保存不了","Why didn't it save?")}</button>
        <button type="button" disabled={disabled} className="rounded border border-blue-200 px-2 py-1 text-blue-700"
          onClick={()=>ask(t("辅助识别当前的业务输入框、下拉框和保存控件，说明各自用途及哪些信息尚未核实。","Identify fields, choices and save controls. Explain what remains unknown."))}>
          {t("辅助识别","Identify controls")}</button>
      </div>
      <textarea aria-label={t("向助手提问","Ask the assistant")} className="block w-full rounded border border-slate-300 p-2"
        maxLength={600} rows={2} value={question} disabled={loading}
        onChange={e=>setQuestion(e.target.value)}
        placeholder={t("例如，判定是下拉框吗？为什么预检失败？","For example, why did preflight fail?")}/>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label className="flex items-center gap-1.5 text-slate-600">
          <input type="checkbox" checked={remote} disabled={disabled} onChange={e=>setRemote(e.target.checked)}/>
          {t("允许本次使用已配置的远端文本模型（仅本机模式仍禁用）","Allow the configured remote text model once, unless local-only mode is on")}
        </label>
        <button type="button" className="rounded bg-blue-700 px-3 py-2 text-white disabled:opacity-50"
          disabled={disabled || !question.trim()} onClick={()=>ask(question)}>
          <Send className="mr-1 inline" size={13}/>{loading?t("分析中…","Analyzing…"):t("提问","Ask")}</button>
      </div>
      {error && <p role="alert" className="text-amber-900">{error}</p>}
      {reply && <div className="rounded bg-slate-50 p-3 leading-relaxed" role="status">
        {reply.verified && <div className="mb-2 border-b border-slate-200 pb-2">
          <strong>{t("系统核对结果","Verified status")}</strong>
          <p className="mt-1">{reply.verified}</p>
        </div>}
        <strong>{reply.source==="LLM"?t("模型分析","Model analysis")+" · "+reply.model:t("本机规则诊断","Local diagnostic")}</strong>
        <p className="mt-1 whitespace-pre-wrap break-words">{reply.answer}</p>
        {reasonMessage && <p className="mt-1 text-slate-500">{t(...reasonMessage)}</p>}
      </div>}
    </div>
  </details>;
}
