import React, { useEffect, useRef, useState } from "react";
import { ArrowLeft, Download, FileSearch, FileSpreadsheet, FileText, Info, RefreshCw, ShieldCheck, Table2 } from "lucide-react";
import { ApiError, api } from "../lib/api";
import { tr } from "../lib/i18n";
import { canStart } from "../lib/orders";
import { orderText } from "../lib/orderText";
import { OrderRows, type DensityProps } from "./OrderRows";
import type { BatchId, Lang, OrderBatch, OrderCommand, OrderFileRef, OrderMapping, OrderPreview, OrderSummary } from "../types";
import "./orderSheet.css";

const recentKey = "beebridge_order_batch";
const defaults: OrderMapping = {business_id: "外部单号", customer_id: "客户编码", order_date: "订单日期", amount: "含税金额"};
const exportHelp = (lang: Lang) => tr(lang, "请检查磁盘空间、目录权限和文件占用，再导出新副本。不会再次录单。",
  "Check disk space, permissions and file locks, then export a new copy. No orders will be sent.");

function problem(err: unknown, lang: Lang, exporting = false) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  if (err instanceof ApiError) {
    if (err.status === 401 || err.status === 403) return t("请核对本次操作所需的令牌。", "Check the token for this action.");
    if (err.status === 409) {
      if (err.errorCode === "TARGET_FROZEN") return orderText(lang, err.errorCode);
      if (err.errorCode === "NEW_PREVIEW_REQUIRED") return t("账套或版本已变，请重新预检。", "Target or version changed. Preview again.");
      return t("批次已变化或暂不可操作。请核对最新状态，操作不会自动重试。", "Batch changed or busy. Review the latest status. No automatic retry.");
    }
    if (err.status === 413) return t("请检查 10 MiB、1,000 行、50 列限制。", "Check the limits of 10 MiB, 1,000 rows and 50 columns.");
    if (err.status === 422) return lang === "zh" ? err.message :
      "Check the .xlsx workbook, worksheet, header row, four unique column names and any hidden data.";
    if (err.status === 404) return t("找不到对应的批次、预检或文件，请刷新。", "Batch, preview or file unavailable. Refresh the view.");
  }
  return exporting ? exportHelp(lang) : t("无法确认最新状态，请先刷新核对。", "Could not confirm the latest status. Refresh to check.");
}

interface CommonProps extends DensityProps {
  openExcel?: import("../flash/desktop-excel").OpenExcel;
  lang: Lang;
  navigation?: React.ReactNode;
  filename?: string;
  stale?: boolean;
  busy?: boolean;
}

interface UploadProps extends CommonProps {
  targets: string[];
  preview: OrderPreview | null;
  onChange: () => void;
  onPreview: (form: FormData) => void;
  onStart: (preview: OrderPreview) => void;
  onResults?: () => void;
}

export function OrderUpload({lang, targets, preview, onChange, onPreview, onStart, onResults,
  navigation, filename, compact, onCompactChange, stale, busy, openExcel}: UploadProps) {
  const [editing, setEditing] = useState(false);
  const open = !preview || editing;
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const english: OrderMapping = {business_id: "Order ID", customer_id: "Customer ID", order_date: "Order date", amount: "Amount incl. tax"};
  function previewFile(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = new FormData(event.currentTarget);
    const mapping: Record<string, string> = {};
    for (const key of Object.keys(defaults)) {
      mapping[key] = String(form.get(key)).trim();
      form.delete(key);
    }
    form.set("mapping", JSON.stringify(mapping));
    setEditing(false);
    onPreview(form);
  }
  const ready = !!preview && !stale && canStart(preview, targets);
  return <>
    <div className="ord-head">
      <FileSpreadsheet/><h1>{filename || (openExcel && !targets.length ? t("标准订单预检","Order preflight") : t("批量订单", "Batch orders"))}</h1>
      {preview && <button className="ord-btn" type="button" aria-expanded={open}
        onClick={() => setEditing(!editing)}>{t("列映射", "Column mapping")}</button>}
      {navigation}
    </div>
    <form hidden={!open} className="ord-import" onSubmit={previewFile} onChange={onChange}>
      <h2>{t("选择表格与账套", "Workbook and account")}</h2>
      <div className="ord-fields">
        <label>{t("Excel 工作簿", "Excel workbook")}
          <input name="file" type="file" required accept=".xlsx"/>
        </label>
        <label>{t("目标账套", "Target account")}
          <select name="target" defaultValue="preview-only" aria-label={t("目标账套", "Target account")}>
            <option value="preview-only">{t("仅预检", "Preview only")}</option>
            {targets.map(name => <option value={name} key={name}>{name} · {t("隔离测试", "Isolated")}</option>)}
          </select>
        </label>
        <label>{t("工作表", "Worksheet")}<input name="worksheet" defaultValue="订单" required /></label>
        <label>{t("标题行", "Header row")}<input type="number" name="header_row" min="1" max="1000" defaultValue="1" required /></label>
      </div>
      {!busy && !stale && !targets.length && <p className="ord-notice ord-risk">
        {openExcel ? <>{t("此页只预检标准订单。要填入已接入的桌面软件，请打开 ","This page previews orders. For registered apps, open ")}
          <button type="button" className="of-link" onClick={()=>openExcel({fresh:true})}>{t("Excel 批量填报","Excel to desktop")}</button></> :
          t("本页仅支持预检。运行 Start-Orders.bat 可在独立账套中练习录单。","Preview only. Use Start-Orders.bat for order practice.")}
      </p>}
      <div className="ord-line">
        <h2>{t("核对字段", "Match column headers")}</h2>
        <label className="ord-push">
          <input type="checkbox" name="include_hidden" value="true"/> {t("纳入隐藏数据", "Include hidden data")}
        </label>
      </div>
      <div className="ord-fields">
        {Object.entries(lang === "zh" ? defaults : english).map(([key, label]) =>
          <label key={key}>{label}<input name={key} defaultValue={defaults[key as keyof OrderMapping]} required /></label>)}
      </div>
      <div className="ord-line">
        <p>{!targets.length ? t("只读取原表，预检后可核对每一行的校验结果。","The workbook is read-only. Review each row after preflight.") : t("原表只读。选择隔离账套后预估分组，录单前会再次独立查账。",
          "Read-only input. Select an isolated account for estimates. Each order is checked again before submission.")}</p>
        <button className="ord-primary ord-push" type="submit" disabled={busy}>{t("预检订单", "Preview orders")}</button>
      </div>
    </form>
    {preview && !editing && <OrderRows key={preview.preview_id} lang={lang} record={preview}
      compact={compact} onCompactChange={onCompactChange}
      ribbon={<>
        {onResults && <button type="button" className="ord-flat" onClick={onResults}><Table2/>{t("订单明细", "Orders")}</button>}
        <span className="ord-active"><FileSearch/>{t("导入预检", "Preview")}</span>
      </>}
      notice={<div className="ord-notice">
        <Info/>
        <div>
          <strong>{preview.target} · {preview.worksheet} · {preview.rows.length} {t("行仅预检，尚未开始批次。", "rows previewed. Batch not started.")}</strong>
          {" "}{["INVALID", "CONFLICT", "HOLD", "NEEDS_APPROVAL"].filter(key => preview.counts[key])
            .map(key => orderText(lang, key) + " " + preview.counts[key]).join(" · ")}
          <p>{t("隐藏行", "Hidden rows")} {preview.hidden.length} · {t("排除工作表", "Excluded sheets")} {preview.excluded.join(", ") || "—"}</p>
          {!ready && <p>{t("请确认已选账套、明细非空且查询完整，再重新预检。",
            "Select an account and preview again with data and a complete lookup.")}</p>}
        </div>
        <button type="button" disabled={!ready || busy} className="ord-primary ord-push" onClick={() => onStart(preview)}>
          {t("开始批次", "Start batch")}
        </button>
      </div>}/>}
  </>;
}

export type OrderApprovalTarget = {
  batchId: string;
  sourceRow: number;
  businessId: string;
  target: string;
};

interface ResultsProps extends CommonProps {
  batch: OrderBatch;
  sourceRow?: number;
  onAction: (cmd: OrderCommand) => void;
  onDownload: (file: OrderFileRef) => void;
  onNewBatch?: () => void;
  onOpenApprovals?: (target?: OrderApprovalTarget) => void;
}

export function BatchResults({lang, batch, onAction, onDownload, onNewBatch, onOpenApprovals, sourceRow,
  navigation, filename, compact, onCompactChange, stale}: ResultsProps) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const {rows, counts, state, file_ref: file, revision} = batch;
  const missing = sourceRow != null && !rows.some(row => row.source_row === sourceRow);
  const allowed = stale || missing ? [] : batch.allowed_actions;
  const held = rows.filter(row => row.blocked && !row.release_reason);
  const release = allowed.includes("resume") && held.length > 0 && held.every(r => r.business_state === "UNVERIFIED");
  const remaining = rows.filter(row => ["NOT_STARTED", "READY", "RESERVED", "PENDING_APPROVAL", "SENDING", "WAIT_FIRST"].includes(row.business_state));
  const unresolved = (counts.UNVERIFIED ?? 0) + (counts.SENDING ?? 0);
  const versions = useRef(new Set<OrderFileRef>());
  useEffect(() => { if (file) versions.current.add(file); }, [file]);
  const [confirm, setConfirm] = useState<number>();
  const [recover, setRecover] = useState<number>();
  const resume = allowed.includes("resume") && !held.length && state !== "CANCELLED" && state !== "COMPLETED";
  const interrupted = state === "RUNNING" || state === "AWAITING_APPROVAL";
  const releaseForm = release && <form className="ord-admin" key={revision} onSubmit={event => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const reason = String(form.get("reason") ?? "").trim();
    if (!reason) return;
    onAction({action:"resume", reason, token:String(form.get("token") ?? "")});
    event.currentTarget.reset();
  }}>
    <h3>{t("管理员处理", "Administrator action")}</h3>
    <p>{state === "CANCELLED"
      ? t("仅解除冻结，不再继续已取消的批次。", "Only the hold is released. The cancelled batch stays stopped.")
      : t("仅放行无关订单。", "Only unrelated orders can continue.")}
      {t(" 以下源行仍待核实", " These rows remain unverified")} · {held.map(r => r.source_row).join(", ")}
    </p>
    <label>{t("管理员令牌", "Administrator token")}<input autoComplete="off" name="token" type="password"/></label>
    <label>{t("放行原因", "Reason for release")}<input name="reason" maxLength={240} required pattern=".*\S.*"/></label>
    <button className="ord-btn" type="submit">{state === "CANCELLED" ? t("仅解除冻结", "Release hold only") : t("继续无关订单", "Continue unrelated orders")}</button>
  </form>;

  return <>
    <div className="ord-head">
      <FileSpreadsheet/><h1>{filename || batch.worksheet}</h1>
      <span>{batch.target}</span>
      {batch.workflow_plan && <span data-testid="batch-plan" title={batch.workflow_plan.plan_version}>
        {t("固定流程", "Pinned workflow")} · {batch.workflow_plan.name} · v{batch.workflow_plan.revision}
      </span>}
      {navigation}
      {allowed.includes("export") && <button type="button" className="ord-btn" onClick={() => onAction({action:"export"})}>
        <FileText/>{t("导出结果", "Export results")}</button>}
      {file && <button type="button" className="ord-btn" onClick={() => onDownload(file)}>
        <Download/>{t("下载工作簿", "Download workbook")}</button>}
    </div>
    {confirm === revision && allowed.includes("cancel") && <div className="ord-notice ord-error">
      {t("取消只停止未发订单，已发订单仍需查账。", "Only unsent orders will stop. Submitted orders still require verification.")}
      <button type="button" className="ord-btn" onClick={() => setConfirm(undefined)}>{t("返回", "Back")}</button>
      <button type="button" className="ord-btn" onClick={() => { setConfirm(undefined); onAction({action:"cancel"}); }}>{t("确认取消", "Confirm cancellation")}</button>
    </div>}
    {recover === revision && resume && interrupted && <div className="ord-notice ord-risk">
      {t("仅在确认工作进程中断后恢复队列。未决订单仍须先查账。", "Recover only after confirming a worker interruption. Unresolved orders still require verification.")}
      <button type="button" className="ord-btn" onClick={() => setRecover(undefined)}>{t("返回", "Back")}</button>
      <button type="button" className="ord-btn" onClick={() => { setRecover(undefined); onAction({action:"resume"}); }}>{t("继续", "Resume")}</button>
    </div>}
    {batch.export_state === "FAILED" && <p className="ord-notice ord-error">{exportHelp(lang)}</p>}
    <OrderRows lang={lang} record={batch} sourceRow={sourceRow} compact={compact} onCompactChange={onCompactChange}
      onOpenApprovals={onOpenApprovals} release={releaseForm} onReconcile={allowed.includes("reconcile")
        ? source_row => onAction({action:"reconcile", source_row}) : undefined}
      ribbon={<>
        <span className="ord-active"><Table2/>{t("订单明细", "Orders")}</span>
        {onNewBatch && <button type="button" className="ord-flat" onClick={onNewBatch} aria-label={t("新建批次", "New batch")}>
          <FileSearch/>{t("导入预检", "Preview")}</button>}
        {allowed.includes("pause") && <button type="button" className="ord-btn" onClick={() => onAction({action:"pause"})}>{t("暂停", "Pause")}</button>}
        {resume && !interrupted && <button type="button" className="ord-primary" onClick={() => onAction({action:"resume"})}>{t("继续", "Resume")}</button>}
        {allowed.includes("cancel") && <button type="button" className="ord-flat" onClick={() => setConfirm(revision)}>{t("取消批次", "Cancel batch")}</button>}
      </>}
      notice={<>
        {state === "FROZEN" && !held.length && <p className="ord-notice ord-risk">
          {orderText(lang, state)} · {orderText(lang, batch.reason_code) || t("请核对批次状态", "Review queue state")}
        </p>}
        {state === "COMPLETED" && (counts.VERIFIED ?? 0) < rows.length && <p className="ord-notice ord-risk">{t(
          "队列已结束，仍有未通过核验的行。请查看异常明细。", "Queue finished with unverified rows. Review Exceptions.")}</p>}
      </>}
      footer={<div className="ord-meta">
        <span>{orderText(lang, state)} <code>{state}</code></span>
        <code>{batch.batch_id} · r{revision}</code>
        <span>{t("当前源行", "Current row")} {batch.current_row ?? "—"} · {t("队列剩余", "Remaining")} {remaining.length} · {t("待核实 / 发送中", "Unverified or sending")} {unresolved}</span>
        {batch.reason_code && <span>{orderText(lang, batch.reason_code)}</span>}
        {resume && interrupted && <button type="button" className="ord-link" onClick={() => setRecover(revision)}>{t("恢复中断的队列", "Recover interrupted queue")}</button>}
        <span className="ord-push" title={t("订单结果与异常明细分表保存", "Results and exceptions are saved in separate sheets")}>
          {t("结果副本", "Result file")} · {orderText(lang, batch.export_state)} <code>{batch.export_state}</code>
          {batch.snapshot_at && <> · r{batch.export_revision ?? "—"} · <time dateTime={batch.snapshot_at}>{batch.snapshot_at}</time></>}
        </span>
        {[...versions.current].filter(ref => ref !== file).map(ref => <button type="button" key={ref} className="ord-link"
          onClick={() => onDownload(ref)}>{t("下载", "Download")} {ref.split("-")[0]}</button>)}
      </div>}/>
  </>;
}

type Page = {kind:"upload"; preview: OrderPreview | null; filename?: string} | {kind:"results"; batch: OrderBatch; sourceRow?: number; filename?: string};

interface Props extends DensityProps {
  openExcel?: import("../flash/desktop-excel").OpenExcel;
  restricted?: boolean;
  lang: Lang;
  onClose: () => void;
  onOpenApprovals: (target?: OrderApprovalTarget) => void;
  initialSelection?: {batchId: string; sourceRow?: number; newBatch?: boolean};
  onBatchChange?: (batch: OrderBatch) => void;
}

// A navigation request replaces the entire selection, including drafts, in-flight reads and confirmations.
export function OrderBatchView(props: Props) {
  const entry = props.initialSelection;
  return <Workbook key={JSON.stringify([entry?.batchId, entry?.sourceRow, entry?.newBatch])} {...props}/>;
}

function Workbook({lang, restricted, openExcel, onClose, onOpenApprovals, initialSelection, onBatchChange, compact, onCompactChange}: Props) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const [page, setPage] = useState<Page>({kind:"upload", preview:null});
  const [targets, setTargets] = useState<string[]>([]);
  const [recent, setRecent] = useState<OrderSummary[]>([]);
  const [busy, setBusy] = useState(true);
  const [stale, setStale] = useState(false);
  const [error, setError] = useState("");
  const current = page.kind === "results" ? page.batch : null;
  const request = useRef(0);
  const selected = useRef(initialSelection?.newBatch ? "" : initialSelection?.batchId);
  const callback = useRef(onBatchChange);
  useEffect(() => { callback.current = onBatchChange; }, [onBatchChange]);

  function show(batch: OrderBatch, sourceRow?: number, filename?: string) {
    const prior = recent.find(item => item.batch_id === batch.batch_id);
    if (prior && prior.revision > batch.revision) throw new Error("Obsolete snapshot");
    selected.current = batch.batch_id;
    sessionStorage.setItem(recentKey, batch.batch_id);
    setPage({kind:"results", batch, sourceRow, filename});
    setStale(false);
    setRecent(previous => previous.some(b => b.batch_id === batch.batch_id)
      ? previous.map(b => b.batch_id === batch.batch_id ? batch : b)
      : [batch, ...previous]);
    if (current?.batch_id !== batch.batch_id || current.revision !== batch.revision) callback.current?.(batch);
  }

  function accept(batch: OrderBatch, expected: {batch_id: string; revision: number}, sourceRow?: number) {
    const same = page.kind === "results" && page.batch.batch_id === batch.batch_id;
    if (batch.batch_id !== expected.batch_id || batch.revision < expected.revision ||
      same && batch.revision < page.batch.revision) throw new Error("Unexpected snapshot");
    show(batch, sourceRow ?? (same ? page.sourceRow : undefined), same ? page.filename : undefined);
  }

  async function perform(task: (active: () => boolean) => Promise<void>, recover?: OrderBatch, exporting = false) {
    const seq = ++request.current;
    const active = () => seq === request.current;
    setBusy(true);
    setError("");
    try {
      await task(active);
    } catch (err) {
      if (!active()) return;
      setError(problem(err, lang, exporting));
      setStale(true);
      // A failed mutation is never replayed. Only an independent, matching read re-enables actions.
      if (recover) {
        try {
          const latest = await api.orderBatch(recover.batch_id);
          if (active()) accept(latest, recover);
        } catch (readError) {
          if (active()) setError(problem(readError, lang));
        }
      }
    } finally {
      if (active()) setBusy(false);
    }
  }

  function refresh(initial = false) {
    return perform(async active => {
      const [items, accounts] = await Promise.all([api.orderBatches(), api.orderTargets()]);
      if (!active()) return;
      setTargets(accounts);
      setRecent(items);
      const id = selected.current ?? (items.find(b => b.batch_id === sessionStorage.getItem(recentKey)) ?? items[0])?.batch_id;
      if (!id) { setStale(false); return; }
      if (!/^[a-f0-9]{32}$/.test(id)) throw new Error("Invalid batch ID");
      selected.current = id;
      const batch = await api.orderBatch(id as BatchId);
      const expected = items.find(b => b.batch_id === id) ?? {batch_id:id, revision:1};
      if (active()) accept(batch, expected, initial || !current && initialSelection?.batchId === id ? initialSelection?.sourceRow : undefined);
    });
  }

  useEffect(() => {
    void refresh(true);
    return () => { ++request.current; };
  }, []);

  useEffect(() => {
    if (!current || busy || stale || !["RUNNING", "AWAITING_APPROVAL"].includes(current.state)) return;
    const seq = request.current;
    let active = true;
    const timer = window.setTimeout(async () => {
      try {
        const batch = await api.orderBatch(current.batch_id);
        if (active && seq === request.current) accept(batch, current);
      } catch (err) {
        if (active && seq === request.current) { setError(problem(err, lang)); setStale(true); }
      }
    }, current.state === "RUNNING" ? 1000 : 5000);
    return () => { active = false; window.clearTimeout(timer); };
  }, [current, busy, stale, lang]);

  function select(item: OrderSummary) {
    selected.current = item.batch_id;
    void perform(async active => {
      const batch = await api.orderBatch(item.batch_id);
      if (active()) accept(batch, item);
    });
  }
  function newBatch() {
    if (busy) return;
    ++request.current;
    selected.current = "";
    setPage({kind:"upload", preview:null});
    setStale(false);
    setError("");
  }
  function download(batch: OrderBatch, file: OrderFileRef) {
    void perform(async active => {
      const blob = await api.orderFile(batch.batch_id, file);
      if (!active()) return;
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = file;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    });
  }

  const back = restricted ? t("返回待办","Back to tasks") : t("返回操作台", "Back to workspace");
  const refreshLabel = t("刷新批次", "Refresh batches");
  const approvals = t("审批中心", "Approval center");
  const navigation = <>
    <select className="ord-recent ord-push" aria-label={t("最近批次", "Recent batches")}
      disabled={busy || !recent.length} value={current?.batch_id ?? ""}
      onChange={event => {
        const target = recent.find(item => item.batch_id === event.target.value);
        if (target) select(target);
      }}>
      <option disabled value="">{t("最近批次", "Recent batches")}</option>
      {recent.map(b => <option key={b.batch_id} value={b.batch_id}>
        {b.target} · {orderText(lang, b.state)} · {b.batch_id.slice(0, 12)}
      </option>)}
    </select>
    <button type="button" className="ord-flat" aria-label={refreshLabel} title={refreshLabel} onClick={() => void refresh()}>
      <RefreshCw className={busy ? "animate-spin" : ""}/></button>
    <button type="button" className="ord-flat" aria-label={approvals} title={approvals} onClick={() => onOpenApprovals()}>
      <ShieldCheck/><span>{approvals}</span></button>
    <button type="button" className="ord-flat" aria-label={back} title={back} onClick={onClose}><ArrowLeft/></button>
  </>;
  const last = recent.find(b => b.batch_id === sessionStorage.getItem(recentKey)) ?? recent[0];
  const common = {lang, openExcel, compact, onCompactChange, navigation, filename:page.filename, busy, stale};
  return <div className="bb-orders">
    {error && <p role="alert" className="ord-notice ord-error">{error}</p>}
    <fieldset disabled={busy} aria-busy={busy} className="ord-fieldset"><div className="ord-body">
      {page.kind === "upload" ?
        <OrderUpload {...common} targets={targets} preview={page.preview}
          onResults={last ? () => select(last) : undefined}
          onChange={newBatch}
          onPreview={form => perform(async active => {
            const file = form.get("file");
            setPage({kind:"upload", preview:null});
            const preview = await api.previewOrders(form);
            if (active()) {
              selected.current = "";
              setStale(false);
              setPage({kind:"upload", preview, filename:file instanceof File ? file.name : undefined});
            }
          })}
          onStart={preview => {
            if (busy || stale || preview !== page.preview || !canStart(preview, targets)) return;
            void perform(async active => {
              setPage({kind:"upload", preview:null});
              const batch = await api.startOrders(preview.preview_id);
              if (active()) show(batch, undefined, page.filename);
            });
          }}/>
        : <BatchResults {...common} key={page.batch.batch_id} batch={page.batch} sourceRow={page.sourceRow}
          onNewBatch={newBatch} onOpenApprovals={onOpenApprovals}
          onAction={cmd => {
            if (busy || stale || !page.batch.allowed_actions.includes(cmd.action)) return;
            void perform(async active => {
              const batch = await api.orderAction(page.batch, cmd);
              if (active()) accept(batch, page.batch);
            }, page.batch, cmd.action === "export");
          }}
          onDownload={file => download(page.batch, file)}/>}
    </div></fieldset>
  </div>;
}
