import {useRef,useState} from "react";
import {Plug} from "lucide-react";
import {api,ApiError} from "../lib/api";
import {tr} from "../lib/i18n";
import type {ApiCandidate} from "../lib/desktop";
import type {Lang} from "../types";

export function registration(binding:string, candidate:ApiCandidate, address:string, account:string) {
  const image=binding.split(".")[3];
  const url=new URL(address);
  const local=["127.0.0.1","[::1]"].includes(url.hostname);
  if (!/^[a-f0-9]{64}$/.test(image) || !account.trim() || !candidate.compatible || !candidate.read ||
      (url.protocol!=="https:" && !(local && url.protocol==="http:")) || url.username || url.password ||
      url.search || url.hash || !/^\/[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)*\/?$/.test(candidate.path) ||
      url.pathname===candidate.path) throw new Error("Invalid registration");
  return {protocol:"openapi",image_key:image,account:account.trim(),catalog:url.href,
    records:url.origin+candidate.path,fields:candidate.fields,allow_create:false,require_token:true};
}

export function DesktopApiSetup({profileId,binding,lang,busy}:{
  profileId:string;binding?:string;lang:Lang;busy:boolean;
}) {
  const t=(zh:string,en:string)=>tr(lang,zh,en);
  const [documentText,setDocumentText]=useState("");
  const [found,setFound]=useState<ApiCandidate[]>();
  const [message,setMessage]=useState("");
  const [loading,setLoading]=useState(false);
  const [address,setAddress]=useState("");
  const [account,setAccount]=useState("");
  const generation=useRef(0);
  async function inspect() {
    if (!binding || !documentText.trim() || busy || loading) return;
    setLoading(true);
    setMessage("");
    setFound(undefined);
    try {
      const result=await api.inspectDesktopApi(profileId,binding,documentText);
      setFound(result.candidates);
      setDocumentText("");
    } catch(err) {
      setMessage(err instanceof ApiError ? err.message : t("无法读取接口说明。","Could not read API document."));
    } finally {setLoading(false);}
  }
  function download(candidate:ApiCandidate) {
    try {
      const entry=registration(binding || "",candidate,address,account);
      if (!/^[A-Za-z0-9_-]{1,96}$/.test(profileId)) throw new Error();
      const file=profileId.toLowerCase()+".json";
      const link=document.createElement("a");
      const url=URL.createObjectURL(new Blob([JSON.stringify(entry,null,2)],{type:"application/json"}));
      link.href=url;
      link.download=file;
      link.click();
      setTimeout(()=>URL.revokeObjectURL(url),2000);
      setMessage(t("请核对地址、字段与账套，将只读文件放到本机 apps/ops_console/backend/.runtime/desktop_api/ 下，再重新读取选项。尚未授权写入。",
        "Check the address, fields and account. Place the read-only file under apps/ops_console/backend/.runtime/desktop_api/ and refresh choices. Writes remain off."));
    } catch {
      setMessage(t("请核对绑定、账套和 HTTPS 文档地址。地址不能含账号、密码或查询参数。",
        "Check the binding, account and HTTPS document URL. Omit credentials and query parameters."));
    }
  }
  const disabled=busy || loading || !binding;
  return <details className="rounded-lg border border-slate-200 bg-white p-3 text-xs">
    <summary className="cursor-pointer font-semibold text-blue-800">
      <Plug size={16} className="mr-1 inline"/>{t("识别业务 API","Discover business APIs")}</summary>
    <div className="mt-3 space-y-3">
      <p>{t("选择厂商的 OpenAPI 3 JSON 文件或粘贴内容。在本机核对查询、创建和字段映射。不会访问文件内的网址。请勿提供密钥。",
        "Choose or paste vendor OpenAPI 3 JSON. Compare operations and fields locally. No documented URL will be contacted. Omit secrets.")}</p>
      {!binding && <p>{t("先重新选窗并识别。","First choose and scan a window.")}</p>}
      <input aria-label={t("选择接口说明","Choose specification")} type="file" accept=".json,application/json" disabled={disabled}
        onChange={async e=>{
          const file=e.currentTarget.files?.[0];
          const seq=++generation.current;
          e.currentTarget.value="";
          setFound(undefined);setMessage("");setDocumentText("");
          if (!file) return;
          try {
            if (file.size>1000000) throw new Error();
            const text=await file.text();
            if (generation.current===seq) setDocumentText(text);
          } catch {if (generation.current===seq) setMessage(t("请选择 1 MB 以内的 JSON 文件。","Use JSON up to 1 MB."));}
        }}/>
      <textarea rows={3} maxLength={1000000} aria-label="OpenAPI JSON" value={documentText} disabled={disabled}
        className="block w-full rounded border border-slate-300 p-2 font-mono" spellCheck={false}
        onChange={e=>{generation.current++;setDocumentText(e.target.value);setFound(undefined);setMessage("");}}/>
      <button type="button" className="rounded bg-blue-700 px-3 py-2 text-white disabled:opacity-50"
        onClick={inspect} disabled={disabled || !documentText.trim()}>
        {loading?t("正在识别…","Inspecting…"):t("分析接口说明","Inspect specification")}</button>
      {found && <div className="space-y-2">
        <p>{t("共找到 "+found.length+" 个固定查询路径，以下仅为文档分析，尚未连接。",
          found.length+" fixed query paths found. Document analysis only, not connected.")}</p>
        {found.some(c=>c.compatible) && <div className="grid gap-2 sm:grid-cols-2">
          <label>{t("经授权的文档完整地址","Authorized specification URL")}
            <input type="text" autoComplete="off" value={address} onChange={e=>setAddress(e.target.value)}
              placeholder="https://service.example/openapi.json" className="block w-full rounded border p-2"/></label>
          <label>{t("目标账套标识","Account identifier")}
            <input type="text" autoComplete="off" maxLength={120} value={account} onChange={e=>setAccount(e.target.value)}
              className="block w-full rounded border p-2"/></label>
        </div>}
        <div className="max-h-64 space-y-2 overflow-auto">
          {found.map(c=><div key={c.path} className="rounded bg-slate-50 p-2">
            <strong className="break-all">GET {c.path}</strong>
            <p>{!c.read ? t("没有确认完整账套、行数据和末页凭据。","Complete account and row evidence unavailable.") :
              t("字段匹配 "+c.matched+"/"+c.total+"，含枚举 "+c.choices+" 项。",c.matched+"/"+c.total+" fields matched. "+c.choices+" enumerations.")}</p>
            {c.read && <p>{Object.entries(c.fields).map(([key,label])=>key+" → "+label).join(" · ")}</p>}
            {c.create && <p>{t("文档声明支持带幂等键创建，默认关闭写入。","Idempotent create declared. Writes default to off.")}</p>}
            {c.compatible && <button type="button" disabled={disabled} className="mt-1 rounded border border-blue-200 px-2 py-1 text-blue-700"
              onClick={()=>download(c)}>{t("下载只读登记草稿","Download read-only registration draft")}</button>}
          </div>)}
        </div>
      </div>}
      {message && <p role="status" className="break-words">{message}</p>}
    </div>
  </details>;
}
