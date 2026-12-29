import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ClipboardList, History, RefreshCw, X } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { exactTitle } from "../lib/desktop";
import {
  compareControls, fillRequest, hasPending, pendingHandoff, previewRequest, reviewMapping, sameHandoff, savedNames, windowChoices,
  type BindingTarget, type BindingSnapshot, type BindingPreview, type BindingValues, type Handoff,
} from "../lib/binding";
import { bindingError, bindingReason } from "../lib/bindingText";
import { tr } from "../lib/i18n";
import type { DesktopAppProfile, Lang } from "../types";
import { BindingMap } from "./BindingMap";
import { BindingComparison, BindingForm, BindingHistory } from "./BindingForms";
import { WorkspaceDialog } from "./WorkspaceDialog";
import { WindowsVisionReview } from "./WindowsVisionReview";
import { validVisionInstance } from "../lib/windowsVision";
import "./controlBinding.css";

type Props = {lang: Lang; localPractice?: boolean; profile?: DesktopAppProfile; disabled?: boolean; onOpen?: () => void};
type Page = "mapping" | "form" | "preview" | "history";

export function ControlBindingLauncher({profile, localPractice, lang, disabled, onOpen}: Props) {
  const [open, setOpen] = useState(false);
  const title = profile ? tr(lang,"字段标定与单笔填报","Map fields & fill one form") : tr(lang,"交接记录","Handoffs");
  // Render outside the legacy desktop form. Enter in this dialog must never submit that form.
  return <>
    <button type="button" className="cb-launch" disabled={disabled} aria-haspopup="dialog"
      onClick={() => { onOpen?.(); setOpen(true); }}>
      {profile ? <ClipboardList size={16}/> : <History size={16}/>}{title}
    </button>
    {open && createPortal(<ControlBindingView key={JSON.stringify([profile?.profile_id, profile?.window_title_regex, profile?.executable_name])}
      profile={profile} localPractice={localPractice} lang={lang} title={title} close={() => setOpen(false)}/>, document.body)}
  </>;
}

function ControlBindingView({lang, localPractice, profile, title, close}: Props & {title: string; close: () => void}) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const [windowTitle, setWindowTitle] = useState("");
  const [ambiguous, setAmbiguous] = useState(false);
  const [choices, setChoices] = useState<ReturnType<typeof windowChoices>>();
  const target: BindingTarget | undefined = profile && {
    profile_id: profile.profile_id, title_regex: windowTitle ? exactTitle(windowTitle) : profile.window_title_regex,
  };
  const [page, setPage] = useState<Page>(profile ? "mapping" : "history");
  const [snapshot, setSnapshot] = useState<BindingSnapshot>();
  const [comparison, setComparison] = useState<ReturnType<typeof compareControls> | null>(null);
  const [names, setNames] = useState<BindingValues>({});
  const [values, setValues] = useState<BindingValues>({});
  const [preview, setPreview] = useState<BindingPreview>();
  const [confirmed, setConfirmed] = useState(false);
  const [items, setItems] = useState<Handoff[]>([]);
  const [historyError, setHistoryError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [submitted, setSubmitted] = useState("");
  const [busy, setBusy] = useState("");
  const lock = useRef(false);
  const body = useRef<HTMLDivElement>(null);
  const review = snapshot && reviewMapping(snapshot, names);
  const pending = items.filter(pendingHandoff);
  const unresolved = target && hasPending(items,target.profile_id);
  const request = !unresolved && target && snapshot && review?.canUse && previewRequest(target, snapshot, values);
  const checked = target && snapshot && preview && fillRequest(target, snapshot, values, preview, true);
  const canFill = checked && confirmed && !historyError && !submitted && !unresolved;
  const resetPreview = () => { setPreview(undefined); setConfirmed(false); };
  const navigate = (next: Page) => {
    resetPreview();
    setError(""); setNotice(""); setPage(next);
  };
  async function run(label: string, action: () => Promise<unknown>) {
    if (lock.current) return;
    lock.current = true;
    setBusy(label); setError(""); setNotice("");
    try { await action(); }
    catch (e) { setError(bindingError(e, lang)); }
    finally { lock.current = false; setBusy(""); }
  }

  const history = async () => {
    try {
      const rows = await api.bindingHistory();
      setItems(rows); setHistoryError("");
      if (target && hasPending(rows,target.profile_id)) {
        setPage("history");
        setSnapshot(undefined);
        setValues({});
        resetPreview();
        return true;
      }
    }
    catch (e) { setHistoryError(bindingError(e, lang)); }
    return false;
  };
  function install(next: BindingSnapshot) {
    setSnapshot(next);
    setNames(savedNames(next));
    setValues({});
    resetPreview();
  }
  const inspect = async () => {
    if (!target) return;
    navigate("mapping");
    setSnapshot(undefined);
    setComparison(null);
    setChoices(undefined);
    setAmbiguous(false);
    let live: BindingSnapshot;
    try { live = await api.inspectBinding(target); }
    catch (e) {
      if (e instanceof ApiError && e.errorCode === "WINDOW_AMBIGUOUS") {
        setAmbiguous(true);
        setWindowTitle("");
      }
      throw e;
    }
    install(live);
    if (snapshot) setComparison(compareControls(snapshot, live));
    else if (reviewMapping(live, savedNames(live)).canUse) setPage("form");
  };

  useEffect(() => {
    // These are both read-only. The registry stays available even when the app is closed.
    void run(t("正在读取…","Reading…"), async () => { if (!(await history())) await inspect(); });
  }, []);
  useLayoutEffect(() => {
    if (!busy) body.current?.scrollTo(0,0);
  }, [page, busy, error]);

  const save = async () => {
    if (!snapshot || !target || !review?.canSave) return;
    const next = await api.saveBinding({...target, fingerprint: snapshot.fingerprint,
      version: snapshot.version, mapping: review.mapping});
    install(next);
    setComparison(null);
    setNotice(t("标定已保存。目标窗口未填写。","Mapping saved. No input was sent to the window."));
    if (reviewMapping(next, savedNames(next)).canUse) setPage("form");
  };
  const compare = async () => {
    if (!request) return;
    resetPreview();
    setPreview(await api.previewBinding(request));
    setPage("preview");
  };
  function updateItem(item: Handoff) {
    setItems(old => [item, ...old.filter(row => row.action_id !== item.action_id)]);
  }
  const fill = async () => {
    if (!target || !snapshot || !preview || !canFill) return;
    const body = fillRequest(target, snapshot, values, preview, confirmed);
    if (!body) return;
    // Retire this preview before dispatch, even if the reply is lost.
    setSubmitted(preview.business_id);
    setValues({});
    navigate("history");
    try {
      const result = await api.fillBinding(body);
      if (result.profile_id !== target.profile_id || result.business_id !== preview.business_id ||
          result.window_title !== snapshot.window_title) throw new Error("INVALID_BINDING_RESPONSE");
      updateItem(result);
    } catch (e) {
      await history();
      throw e;
    }
  };
  const check = (item: Handoff) => void run(t("正在查账…","Checking…"), async () => {
    const next = await api.checkHandoff(item.action_id);
    if (!sameHandoff(item, next)) throw new Error("INVALID_BINDING_RESPONSE");
    updateItem(next);
    setNotice(item.business_id + " · " + (pendingHandoff(next) ?
      t("尚无充分证据，继续保护原单。","Evidence incomplete. The original record remains protected.") :
      t("已核实人工处理结果。","Human action verified.")));
  });
  const refreshHistory = () => {
    navigate("history");
    void run(t("正在读取交接记录…","Reading handoffs…"), history);
  };
  const historyOnly = !profile || !!submitted || !!unresolved;
  const showMap = page === "mapping";
  const showHistory = page === "history";
  const unsaved = submitted && !items.some(row => row.business_id === submitted && row.profile_id === target?.profile_id);

  return <WorkspaceDialog title={title} onClose={close}>
    <div className="cb-panel">
      <header className="cb-row">
        <div><h2>{title}</h2>
          {profile && !showHistory && <small>{snapshot ?
            snapshot.application.replace(/^program:/, "") + " · " + snapshot.window_title + " · " +
              (snapshot.version ? t("版本 ", "Version ") + snapshot.version.slice(0,10) : t("尚未标定","Not mapped"))
            : profile.display_name}</small>}
        </div>
        <button type="button" aria-label={t("关闭","Close")} onClick={close}><X size={19}/></button>
      </header>
      <fieldset disabled={!!busy} className="cb-body" aria-busy={!!busy}>
        <div className="cb-switch">
          {!historyOnly && <>
            <button type="button" aria-pressed={showMap} onClick={() => snapshot ? navigate("mapping") : void run(t("正在检查…","Inspecting…"), inspect)}>
              {t("标定字段","Map fields")}
            </button>
            <button type="button" aria-pressed={page === "form" || page === "preview"} disabled={!review?.canUse}
              onClick={() => navigate("form")}>{t("单笔填报","Fill one form")}</button>
          </>}
          <button type="button" aria-pressed={showHistory} onClick={refreshHistory}>
            {t("交接记录","Handoffs")}{pending.length > 0 && " · " + pending.length + t(" 待核对"," pending")}
          </button>
          {(showHistory || showMap) && <button type="button" className="cb-refresh"
            onClick={showHistory ? refreshHistory : () => void run(t("正在检查…","Inspecting…"), inspect)}>
            <RefreshCw size={15}/>{showHistory ? t("刷新记录","Refresh records") : t("重新检查窗口","Reinspect window")}
          </button>}
        </div>
        <div ref={body} className="cb-content">
          <div role="status" aria-live="polite">{(busy || notice) && <p className="cb-note">{busy || notice}</p>}</div>
          {error && <p role="alert" className="cb-warning">{error}</p>}
          {showMap && ambiguous && profile && <>
            <button type="button" onClick={() => void run(t("正在读取窗口…","Reading windows…"), async () => {
              const {windows} = await api.getDesktopWindows();
              setChoices(windowChoices(windows,profile.executable_name));
              setWindowTitle("");
            })}>{t("查看该程序的可见窗口", "List windows of this program")}</button>
            {choices && <label className="cb-choice">
              {t("选择标题唯一的窗口，再重新检查。", "Choose a unique title, then reinspect the window.")}
              <select value={windowTitle} onChange={event => setWindowTitle(event.target.value)}>
                <option value="">{t("选择目标窗口","Choose target window")}</option>
                {choices.map(({title,unique}) => <option key={title} value={title} disabled={!unique}>
                  {title}{!unique && t("（重名）", " (duplicate)")}
                </option>)}
              </select>
            </label>}
          </>}
          {historyError && <p role="alert" className="cb-warning">
            {t("交接记录未刷新，暂不能填入。","Handoffs unavailable. Filling is blocked.")} {historyError}
          </p>}
          {showHistory ? <>
            {unsaved && !busy && <p role="alert" className="cb-warning">{submitted} · {bindingReason("RECHECK_REQUIRED",lang)}</p>}
            {!items.length && !busy && !historyError && !unsaved &&
              <p>{t("暂无交接记录。这里只显示仅填到窗口的单据。","No handoffs yet. Only fill-only records appear here.")}</p>}
            <BindingHistory lang={lang} items={items} check={check}/>
          </> : snapshot && review && <>
            {showMap && <>
              {!localPractice && target && !busy && !historyOnly && !historyError && validVisionInstance(snapshot.vision_instance) &&
                <WindowsVisionReview lang={lang} mapping={snapshot.controls}
                  target={{mode:"B2",profile_id:target.profile_id,title_regex:target.title_regex,
                    fingerprint:snapshot.fingerprint,vision_instance:snapshot.vision_instance}}/>}
              {!!snapshot.reasons.length && <div className="cb-warning">
                {snapshot.reasons.map((reason,i) => <p key={i}>{bindingReason(reason,lang)}</p>)}
              </div>}
              <BindingMap lang={lang} snapshot={snapshot} names={names} review={review} comparison={comparison}
                change={(key,value) => {
                  setNames(old => ({...old, [key]: value})); setValues({}); setNotice(""); resetPreview();
                }}/>
            </>}
            {page === "form" && <BindingForm lang={lang} snapshot={snapshot} values={values}
              change={(key,value) => { setValues(old => ({...old,[key]: value})); setNotice(""); resetPreview(); }}/>}
            {page === "preview" && preview && <BindingComparison lang={lang} snapshot={snapshot}
              values={values} preview={preview} safe={!!checked} confirmed={confirmed} confirm={setConfirmed}/>}
          </>}
        </div>
        {snapshot && review && !showHistory && <footer>
          {showMap && <>
            <small>{Object.keys(review.issues).length ?
              t("请修正标出的字段名称。","Resolve the highlighted names.") :
              t("保存标定不会授予填入权限。","Saving a mapping does not grant permission to fill.")}</small>
            {review.canUse ? <button type="button" className="cb-primary" onClick={() => navigate("form")}>
              {t("填写单据","Fill one form")}</button> :
            <button type="button" className="cb-primary" disabled={!review.canSave}
              onClick={() => void run(t("正在保存标定…","Saving mapping…"), save)}>{t("保存标定","Save mapping")}</button>}
          </>}
          {page === "form" && <>
            <small>{t("预览不会改动窗口。","Preview leaves the window unchanged.")}</small>
            <button type="button" className="cb-primary" disabled={!request}
              onClick={() => void run(t("正在比对…","Comparing…"), compare)}>{t("只读预览","Read-only preview")}</button>
          </>}
          {page === "preview" && <>
            <button type="button" onClick={() => navigate("form")}>{t("返回修改","Edit form")}</button>
            {checked && <button type="button" className="cb-primary" disabled={!canFill}
              onClick={() => void run(t("正在填入并逐项回读…","Filling and checking each field…"), fill)}>
              {t("仅填到窗口","Fill window only")}</button>}
          </>}
        </footer>}
      </fieldset>
    </div>
  </WorkspaceDialog>;
}
