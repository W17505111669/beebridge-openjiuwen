import { useRef, useState } from "react";
import { controlDiagram, mappable, type BindingSnapshot, type BindingValues, type reviewMapping, type compareControls } from "../lib/binding";
import { tr } from "../lib/i18n";
import type { Lang } from "../types";

type Props = {
  lang: Lang;
  snapshot: BindingSnapshot;
  names: BindingValues;
  review: ReturnType<typeof reviewMapping>;
  comparison: ReturnType<typeof compareControls> | null;
  change: (key: string, value: string) => void;
};

export function BindingMap({lang, snapshot, names, review, comparison, change}: Props) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const {controls} = snapshot;
  const roles = {
    input: t("业务输入", "Input"), environment: t("环境开关", "Environment"),
    readonly: t("只读", "Read only"), unknown: t("用途待确认", "Unknown"), action: t("操作按钮", "Action"),
  };
  const rows = useRef<(HTMLButtonElement | null)[]>([]);
  const [index, setIndex] = useState(0);
  const selected = controls[index];
  const {boxes, viewBox} = controlDiagram(controls);
  const evidence = new Map([
    ["native",t("相邻标签","Adjacent label")], ["caption",t("按钮文字","Button caption")],
    ["uia_name",t("辅助功能名称","Accessibility name")], ["reviewed_options",t("已核对选项","Options checked")],
    ["DUPLICATE_ID",t("控件标识重复","Duplicate control ID")], ["DUPLICATE_LABEL",t("同名控件","Duplicate label")],
    ["AMBIGUOUS_LABEL",t("标签指向不明确","Ambiguous label")], ["MISSING_LABEL",t("缺少标签","Missing label")],
    ["HIDDEN",t("隐藏","Hidden")], ["DISABLED",t("不可用","Disabled")],
  ]);
  const select = (i: number) => {
    setIndex(i);
    rows.current[i]?.focus({preventScroll: true});
    rows.current[i]?.scrollIntoView({block: "nearest"});
  };

  return <>
    <p>{t("按原窗口的标签核对每个字段，名称不能重复。标定只保存名称，不会填写或点击目标窗口。",
      "Check each original label and give each input a unique name. Saving names never types or clicks in the window.")}</p>
    {comparison && <div className={comparison.length ? "cb-warning" : "cb-note"} role="status">
      {comparison.length ? <>
        <strong>{t("重新检查发现控件变化", "Controls changed on reinspection")}</strong>
        {comparison.map(({key, before, after, issue}) => <p key={key}>
          {issue === "added" ? t("新增", "Added") : issue === "missing" ? t("缺失", "Missing") : t("标签、类型或用途有变", "Label, type or role changed")}
          {" · "}{before || "—"} → {after || "—"}
        </p>)}
      </> : t("重新检查完成，控件标识、标签和用途一致。","Rechecked. Control identities, labels and roles still match.")}
    </div>}
    {!controls.length ? <p className="cb-warning">{t("当前页没有可识别的控件。","No recognizable controls on this page.")}</p> :
    <div className="cb-layout">
      <div className="cb-list">
        <div className="cb-line cb-columns">
          <strong>{t("窗口控件", "Window control")} · {controls.length}</strong>
          <strong>{t("表单字段名", "Form field")}</strong>
        </div>
        {controls.map((c, i) => {
          const label = c.label || t("无标签", "Unlabeled");
          const problem = Object.hasOwn(review.issues, c.key) ? review.issues[c.key] : "";
          const difference = review.differences.find(d => d.key === c.key);
          return <div key={i} className="cb-line" data-current={index === i} onFocus={() => setIndex(i)}>
            <button type="button" ref={el => {rows.current[i] = el;}} onClick={() => setIndex(i)} aria-pressed={index === i}>
              <span>{i + 1}</span>
              <span>{label}<small>{roles[c.role]}{c.key === snapshot.document_key && " · " + t("业务单号", "Business ID")}</small></span>
            </button>
            {mappable(c) ? <div>
              <input aria-label={t("字段名", "Field name") + " · " + (i + 1) + " · " + label}
                type="text" required autoComplete="off" value={names[c.key] ?? ""}
                aria-invalid={!!problem} onChange={event => change(c.key, event.target.value)}/>
              {problem && <small className="cb-error">{problem === "duplicate" ? t("名称重复", "Duplicate name") :
                problem === "invalid" ? t("请用 1 至 40 个字、数字或常用分隔符。", "Use 1–40 letters, numbers or standard separators.") :
                t("请填写字段名", "Enter a field name")}</small>}
              {snapshot.version && difference && <small>{t("原名称", "Previous")} · {difference.before || "—"}</small>}
            </div> : <small>{t("仅观察", "Observe only")}</small>}
          </div>;
        })}
      </div>
      <aside className="cb-aside">
        <strong>{t("窗口结构", "Window layout")}</strong>
        {boxes.length > 0 && <svg viewBox={viewBox} aria-hidden="true">
          {boxes.map(({x,y,w,h,i}) => <rect key={i} x={x} y={y} width={w} height={h}
            data-current={i === index} vectorEffect="non-scaling-stroke" onClick={() => select(i)}/>)}
        </svg>}
        {selected && <div aria-live="polite">
          <strong>{index + 1} · {selected.label || t("无标签", "Unlabeled")}</strong>
          <small>{selected.kind} · {roles[selected.role]}</small>
          {selected.detail && <small>{evidence.get(selected.detail) || selected.detail}</small>}
        </div>}
        <small>{t("可用键盘在列表中选择。这里只显示结构，不显示窗口内容。", "Select from the list using the keyboard. This diagram omits window values.")}</small>
      </aside>
    </div>}
    {!review.unique && <p role="alert" className="cb-warning">{t("多个控件指向同一标识，无法保存。","Multiple controls share one identity. Saving is blocked.")}</p>}
    {review.differences.length > 0 && <details className="cb-diff">
      <summary>{t("查看版本差异", "Compare versions")} · {review.differences.length}</summary>
      {review.differences.map(({key,before,after},i) => <p key={i}>
        {controls.find(c => c.key === key)?.label || t("无标签", "Unlabeled")} · {before || "—"} → {after || "—"}
      </p>)}
    </details>}
  </>;
}
