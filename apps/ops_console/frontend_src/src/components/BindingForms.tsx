import { ShieldCheck } from "lucide-react";
import { pendingHandoff, validValue, type BindingSnapshot, type BindingValues, type BindingPreview, type Handoff } from "../lib/binding";
import { bindingReason } from "../lib/bindingText";
import { tr } from "../lib/i18n";
import type { Lang } from "../types";

export function BindingForm({lang, snapshot, values, change}: {
  lang: Lang; snapshot: BindingSnapshot; values: BindingValues; change: (key: string, value: string) => void;
}) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  return <>
    <p>{t("请按原单手填一张测试单。先预览每项的去向，确认后才会填到窗口。", "Enter one test record. Review the destination of each value before confirming any input.")}</p>
    <div className="cb-inputs">
      {snapshot.controls.filter(c => c.role === "input").map(c => {
        const value = Object.hasOwn(values,c.key) ? values[c.key] : "";
        const invalid = !!value && !validValue(snapshot, c.key, value);
        const document = c.key === snapshot.document_key;
        return <label key={c.key}>
          <strong>{c.field}</strong>{c.required && <span> · {t("必填", "Required")}</span>}
          <small>{t("窗口字段", "Window field")} · {c.label}</small>
          <input type="text" autoComplete="off" spellCheck={false} required={c.required}
            aria-label={c.field} aria-invalid={invalid} value={value} onChange={e => change(c.key, e.target.value)}/>
          {document && <small className={invalid ? "cb-error" : ""}>
            {t("单号最多 48 位，可用英文字母、数字、短横线或下划线，保留开头的零。",
              "ID up to 48 letters, digits, hyphens or underscores. Leading zeros are preserved.")}
          </small>}
          {!document && invalid && <small className="cb-error">
            {t("最多 80 个字，不能有竖线或首尾空格。","Use up to 80 characters without | or leading or trailing spaces.")}
          </small>}
        </label>;
      })}
    </div>
  </>;
}

export function BindingComparison({lang, snapshot, values, preview, safe, confirmed, confirm}: {
  lang: Lang; snapshot: BindingSnapshot; values: BindingValues; preview: BindingPreview;
  safe: boolean; confirmed: boolean; confirm: (next: boolean) => void;
}) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  return <>
    <h3>{t("只读预览", "Read-only preview")} · {preview.business_id}</h3>
    {!safe && <div className="cb-warning" role="alert">
      {preview.reasons.length ? preview.reasons.map((code,i) => <p key={i}>{bindingReason(code,lang)}</p>) :
        t("无法确认字段或窗口一致，已停止。","The fields or window could not be confirmed. Filling is blocked.")}
    </div>}
    {!!preview.changes.length && <div className="cb-compare">
      {preview.changes.map(({key,field,before,after},i) => <div key={i}>
        <div><strong>{field}</strong><small>{t("窗口字段", "Window field")} · {snapshot.controls.find(c => c.key === key)?.label || "—"}</small></div>
        <dl>
          <div><dt>{t("手填值","Entered")}</dt><dd>{Object.hasOwn(values,key) ? values[key] : "—"}</dd></div>
          <div><dt>{t("窗口原值","Current")}</dt><dd>{before || t("空白","Empty")}</dd></div>
          <div><dt>{t("拟填值","Proposed")}</dt><dd>{after}</dd></div>
        </dl>
        <span>{before === after ? t("保留","Keep") : before ? t("冲突","Conflict") : t("填入空栏","Fill empty field")}</span>
      </div>)}
    </div>}
    {safe && <label className="cb-confirm">
      <input type="checkbox" checked={confirmed} onChange={e => confirm(e.target.checked)}/>
      <span>{t("我已核对单号、目标窗口和逐项内容。仅填到窗口，由我人工核对并决定是否保存。",
        "I checked the ID, window and every field. Fill the window only. I will review and decide whether to save.")}</span>
    </label>}
  </>;
}

export function BindingHistory({lang, items, check}: {
  lang: Lang; items: Handoff[]; check: (item: Handoff) => void;
}) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const states = {
    MATCH: t("回读一致","Readback matched"), DIFFERENT: t("回读不一致","Readback differed"),
    ATTEMPTED: t("已尝试，未确认","Attempted, unconfirmed"), NOT_STARTED: t("未开始","Not started"),
    UNKNOWN: t("变化未知","Change unknown"),
  };
  const status = {
    HANDOFF: t("字段已填，待人工核对","Fields filled, awaiting review"),
    NOT_SENT: t("未派发录入","Input not sent"),
    INPUT_UNVERIFIED: t("部分输入未核实","Input not fully verified"),
    SENDING: t("录入结果待查","Input outcome unknown"),
    MANUAL_SAVED: t("已核实人工保存","Manual save verified"),
    MANUAL_DISCARDED: t("已核实人工放弃","Manual discard verified"),
  };
  const guidance = {
    HANDOFF: "No automatic submission. Review in the original window and check the outcome here afterwards.",
    NOT_SENT: "No input was dispatched. Check the target. The original ID remains protected.",
    INPUT_UNVERIFIED: "Fields may have changed. Keep the original window open. Check the record without repeating the input.",
    SENDING: "Input may have stopped. Keep the window open and check the original record. Do not retry.",
    MANUAL_SAVED: "The independent record matches this order. The save was made by a person.",
    MANUAL_DISCARDED: "Discard and an empty draft were verified. The original ID remains protected.",
  };
  return <div className="cb-history">
    {items.map((item,i) => <article key={item.action_id} data-pending={pendingHandoff(item)}>
      <div className="cb-row">
        <h3>{item.business_id} · {status[item.status]}</h3>
        {pendingHandoff(item) && <button type="button" onClick={() => check(item)}>
          <ShieldCheck size={16}/>{t("只读查账", "Check record")}
        </button>}
      </div>
      <small>{item.window_title} · {item.profile_id} · {item.action_id}</small>
      <p>{lang === "zh" ? item.message : guidance[item.status]}</p>
      <details open={i === 0 || pendingHandoff(item)}>
        <summary>{t("查看字段变化", "Review field changes")} · {item.fields.length}</summary>
        {!item.fields.length && <p>{t("没有逐项记录，窗口变化未知。", "Field changes are unknown.")}</p>}
        {item.fields.map(({field,state}, j) => <div className="cb-row" key={j}>
          <span>{field}</span><span data-state={state}>{states[state]}</span>
        </div>)}
      </details>
    </article>)}
  </div>;
}
