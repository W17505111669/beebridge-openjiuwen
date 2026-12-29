import type { DesktopAppProfile, DesktopControlSpec, DesktopWindowInfo, Lang } from "../types";
import { tr } from "./i18n";

export type DesktopDraft = Record<string, string | null>;
export type DesktopAccess = {registered: boolean; read: boolean; create: boolean; options: boolean};
export type ApiCandidate = {path:string; read:boolean; create:boolean; compatible:boolean;
  fields:Record<string,string>; choices:number; matched:number;total:number};
export type LiveChoice = {key: string; source: "API" | "Win32" | "UIA" | "unavailable";
  complete: boolean; current: string | null; options: string[]};

export function accessSummary(access: DesktopAccess, lang: Lang) {
  if (access.create) return tr(lang,"已连接业务 API，自动保存使用接口创建并查账。",
    "Business API connected for automatic creation and independent checks.");
  if (access.read) return tr(lang,"业务 API 可查账，录入使用 Windows 控件。",
    "The API can check records. Windows controls handle entry.");
  if (access.options) return tr(lang,"业务 API 提供选项，其他操作使用 Windows 控件。",
    "The API supplies choices. Windows controls handle other actions.");
  return access.registered ? tr(lang,"已检查业务 API，当前使用 Windows 控件。",
    "API checked. Using Windows controls.") : tr(lang,"没有已登记的业务 API，使用 Win32 和 UI Automation。",
    "No business API enrolled. Using Win32 and UI Automation.");
}

export function exactTitle(title: string) {
  return "^" + title.replace(/[.*+?^$(){}|[\]\\]/g, "\\$&") + "$";
}

export function windowIdentity(window: DesktopWindowInfo) {
  return "PID " + window.pid + " · HWND " + window.hwnd;
}

export function selectableWindow(row: DesktopWindowInfo, windows: DesktopWindowInfo[]) {
  // Older window lists can only disambiguate by title.
  if (!row.window_pin) return !windows.some(other => other !== row && other.title === row.title);
  return /^[0-9a-f]{64}$/.test(row.window_pin);
}

// The same PID and handle may have been recycled since the last enumeration.
export function currentWindow(selected: DesktopWindowInfo, windows: DesktopWindowInfo[]) {
  if (!selected.window_pin) return;
  return windows.find(w => w.window_pin === selected.window_pin && w.pid === selected.pid &&
    w.hwnd === selected.hwnd && w.title === selected.title && w.process_name === selected.process_name &&
    w.suggested_regex === selected.suggested_regex);
}

export function discoveryTarget(pattern: string, process: string, selected?: DesktopWindowInfo) {
  return {
    title_regex: pattern.trim(),
    executable_name: process.trim(),
    ...(selected?.window_pin ? {window_pin: selected.window_pin} : {}),
  };
}

export function draftScopeChanged(previous: DesktopAppProfile, current: DesktopAppProfile) {
  const signature = (profile: DesktopAppProfile) => JSON.stringify([
    profile.profile_id, profile.window_title_regex, profile.window_binding, profile.active_page,
    desktopFields(profile).map(({key, control}) =>
      [key, control.control_type, control.automation_id, control.field_key]).sort(),
  ]);
  return signature(previous) !== signature(current);
}

export type DesktopStep = {
  target: "current" | "child" | "parent";
  page?: string;
  goal: string;
  params: Record<string, string | boolean>;
};

export function workflowRequest(profile: DesktopAppProfile, text: string, dryRun: boolean, lang: Lang) {
  let parsed: unknown;
  try { parsed = JSON.parse(text); }
  catch { throw new Error(tr(lang, "请输入有效的 JSON 步骤数组。", "Enter a valid JSON array of steps.")); }
  if (!Array.isArray(parsed) || !parsed.length || parsed.length > 12)
    throw new Error(tr(lang, "请列出 1 到 12 个步骤。", "Specify 1 to 12 steps."));

  let depth = 0;
  let propertyCount = 0;
  const steps = parsed.map((entry, index): DesktopStep => {
    const error = (zh: string, en: string) => new Error(tr(lang, "第 " + (index+1) + " 步 · " + zh, "Step " + (index+1) + " · " + en));
    if (!entry || typeof entry !== "object" || Array.isArray(entry) ||
        Object.keys(entry).some(k => !["target","page","goal","params"].includes(k)))
      throw error("仅支持 target、page、goal 和 params。", "Use only target, page, goal and params.");
    const {target = "current", page, goal, params = {}} = entry;
    if (!["current","child","parent"].includes(target) || (index === 0 && target !== "current"))
      throw error("首步须为 current，后续可选 current、child 或 parent。",
                  "Start with current, then use current, child or parent.");
    if (target === "child") depth++;
    if (target === "parent" && --depth < 0)
      throw error("请先进入子窗口，再返回上级。", "Enter a child window before returning to the parent.");
    if (typeof goal !== "string" || !goal.trim() || (page !== undefined && (typeof page !== "string" || !page.trim())))
      throw error("填写目标，若指定页名则不能为空。", "Enter a goal and a non-empty page name if provided.");
    if ([...goal.trim()].length > 300 || (page && [...page.trim()].length > 200))
      throw error("目标最多 300 字，页名最多 200 字。", "Use at most 300 characters for the goal and 200 for the page.");
    if (!params || typeof params !== "object" || Array.isArray(params) ||
        Object.entries(params).some(([key, value]) => !key.trim() || !["string","boolean"].includes(typeof value)))
      throw error("params 需提供字段名，值为字符串或布尔值。", "Use named fields with string or boolean values in params.");
    if (page && Object.keys(params).some(key => key.includes("::")))
      throw error("请在 page 和字段前缀中任选一种方式指定页名。", "Choose page or a field prefix, not both.");
    propertyCount += Object.keys(entry).length + Object.keys(params).length;
    return {target, ...(page ? {page:page.trim()} : {}), goal:goal.trim(), params};
  });
  // JSON.parse keeps only the last value of repeated keys. Count member names
  // in the validated source, consuming whole string literals including escapes.
  const strings = text.match(/"(?:[^"\\]|\\.)*"\s*:?/g) ?? [];
  if (strings.filter(s => s.endsWith(":")).length !== propertyCount)
    throw new Error(tr(lang,"步骤内存在重复的 JSON 键，请分步列出同名字段。","Duplicate JSON key. Put repeated fields in separate steps."));
  return {title_regex: profile.window_title_regex, profile_id: profile.profile_id, steps, dry_run_dialog_cancel: dryRun};
}
type Field = { key: string; name: string; control: DesktopControlSpec; options: string[] };

function canonicalLabel(name: string) {
  // Some older profiles include the left-hand row marker, e.g. "01 1 行物料编码".
  return name.trim().replace(/^(?:0*(\d+)\s+)?(\d+)\s*行\s*(?=\S)/,
    (match, marker, row) => !marker || marker === row ? row + "行" : match);
}

export function desktopFields(profile: DesktopAppProfile) {
  const fields: Field[] = [];
  const counts = new Map<string, number>();
  const groups = new Map<string, Field>();
  for (const control of profile.controls) {
    // Monitored scene switches and unresolved labels are inspection evidence only.
    if (control.action === "read_text") continue;
    if (!["Edit", "ComboBox", "CheckBox", "RadioButton"].includes(control.control_type)) continue;
    const label = control.class_name==="CUA:VisualEdit" ? control.control_name :
      canonicalLabel(control.control_name || "") || control.field_key;
    const radio = control.control_type === "RadioButton";
    const group = radio && label.match(/^(.+?)\s*[：:]\s*(.+)$/);
    const name = group ? group[1] : label;
    if (group && groups.has(name)) {
      groups.get(name)!.options.push(group[2]);
      continue;
    }
    const n = (counts.get(name) ?? 0) + 1;
    counts.set(name, n);
    const key = n === 1 ? name : name + "#" + n;
    const field = { key, name, control, options: radio ? [group ? group[2] : label] : control.options ?? [] };
    fields.push(field);
    if (group) groups.set(name, field);
  }
  return fields;
}

export function liveDesktopFields(profile: DesktopAppProfile, choices: LiveChoice[]) {
  return desktopFields(profile).map(field => {
    const matches = choices.filter(c => c.key === field.control.field_key);
    const item = matches.length === 1 ? matches[0] : undefined;
    const valid = field.control.control_type === "ComboBox" && item?.complete === true &&
      ["API", "Win32", "UIA"].includes(item.source) && Array.isArray(item.options) &&
      item.options.length > 0 && item.options.length <= 256 &&
      item.options.every(x => typeof x === "string" && x.length > 0 && x.length <= 256) &&
      new Set(item.options).size === item.options.length &&
      (item.current === "" || (typeof item.current === "string" && item.options.includes(item.current)));
    return {...field, choice:valid ? item : undefined,
      options:valid ? item.options : matches.length && field.control.control_type === "ComboBox" ? [] : field.options};
  });
}

function desktopBindings(profile: DesktopAppProfile) {
  const groups = new Map<string, Field[]>();
  for (const field of desktopFields(profile)) {
    if (!groups.has(field.name)) groups.set(field.name, []);
    groups.get(field.name)!.push(field);
  }
  return groups;
}

// The first, unsuffixed value is just as order-dependent as "#2".
export function changedDuplicateKeys(previous: DesktopAppProfile, current: DesktopAppProfile) {
  const before = desktopBindings(previous);
  const after = desktopBindings(current);
  const stale = new Set<string>();
  for (const name of new Set([...before.keys(), ...after.keys()])) {
    const oldGroup = before.get(name) ?? [];
    const newGroup = after.get(name) ?? [];
    if (Math.max(oldGroup.length, newGroup.length) < 2) continue;
    if (oldGroup.length === newGroup.length && oldGroup.every(({control}, i) => {
      const next = newGroup[i].control;
      return control.automation_id === next.automation_id &&
        control.field_key === next.field_key && control.control_type === next.control_type;
    })) continue;
    for (const field of [...oldGroup, ...newGroup]) stale.add(field.key);
  }
  return stale;
}

export function receiptButton(profile: DesktopAppProfile): string {
  const actions = profile.controls.filter(c => c.control_type === "Button" &&
    /^(?:保存|提交|登记|入账|确认提交|save|add|insert|commit|register|submit|post|apply)/i.test(c.control_name));
  if (actions.length !== 1 || profile.high_risk_actions?.length || actions[0].high_risk ||
      actions[0].action !== "click") return "";
  const name = actions[0].control_name;
  return /^(?:保存(?:单据|记录|表单|数据|订单|采购单|申请单|发运单|明细|合同)?|提交(?:申请|报销|表单|单据)|save(?: record| entry| form| data| order| document)?)$/i.test(name)
    ? name : "";
}

export function importDesktopValues(profile: DesktopAppProfile, text: string, lang: Lang) {
  const invalid = () => new Error(tr(lang, "请提供一份扁平的 JSON 对象，字段名不能重复，值须为文本或布尔值。",
    "Use a flat JSON object with unique keys and text or boolean values."));
  let data: unknown;
  if (text.length > 100000) throw invalid();
  try { data = JSON.parse(text.replace(/^\uFEFF/, "")); } catch { throw invalid(); }
  if (!data || typeof data !== "object" || Array.isArray(data)) throw invalid();
  const entries = Object.entries(data);
  const tokens = text.match(/"(?:[^"\\]|\\.)*"\s*:?/g) ?? [];
  if (!entries.length || entries.length > 256 || tokens.filter(t => t.endsWith(":")).length !== entries.length)
    throw invalid();
  const fields = new Map(desktopFields(profile).map(f => [f.key, f]));
  const locked = new Set(profile.controls.filter(c => c.action === "read_text").map(c => c.control_name));
  const values: DesktopDraft = {};
  const custom: Array<{key: string; value: string}> = [];
  for (const [key, value] of entries) {
    if (!key.trim() || key.trim() !== key || key.length > 160 ||
        /^(?:__proto__|constructor|prototype|goal|title_regex|profile_id|approved|auto_save|save_with_receipt|dismiss_save_notice|save_profile|dry_run_dialog_cancel|params|business_ref)$/i.test(key) ||
        locked.has(key) || (typeof value !== "string" && typeof value !== "boolean") ||
        (typeof value === "string" && (!value.trim() || value.includes("\0")))) throw invalid();
    const field = fields.get(key);
    if (!field) {
      // Conditional controls still go through the ordinary binding check during preflight.
      custom.push({key, value: String(value)});
      continue;
    }
    if (field.control.control_type === "CheckBox" ? !["true","false"].includes(String(value)) :
        (typeof value !== "string" || (field.options.length > 0 && !field.options.includes(value))))
      throw new Error(tr(lang, "请核对选项 ", "Check the option for ") + key);
    values[key] = String(value);
  }
  return {values, custom};
}

export function desktopRequest(
  profile: DesktopAppProfile, goal: string, values: DesktopDraft,
  custom: Array<{key: string; value: string}>, dryRun: boolean, approved: boolean, lang: Lang,
  autoSave = false, dismissNotice = false, useReceipt = false
) {
  const params = new Map<string, string | boolean>();
  const add = (key: string, value: string | boolean) => {
    if (params.has(key)) throw new Error(tr(lang, "参数重复，请检查 ", "Duplicate parameter ") + key);
    params.set(key, value);
  };
  for (const { key, control } of desktopFields(profile)) {
    if (!Object.hasOwn(values, key) || values[key] === "") continue;
    // null is an explicit request to clear. Never coerce digit-only text to a number.
    add(key, control.control_type === "CheckBox" ? values[key] === "true" : values[key] ?? "");
  }
  for (const {key, value} of custom) {
    if (key.trim() && value !== "") add(key.trim(), value);
  }
  const saveEntry = autoSave && !goal.trim();
  if (useReceipt && (saveEntry || !goal || goal !== receiptButton(profile) || !params.size))
    throw new Error(tr(lang,"请先录入资料并核对原保存目标。","Enter the record and check the save target first."));
  return {
    title_regex: profile.window_title_regex,
    profile_id: profile.profile_id,
    goal: goal.trim(),
    params: Object.fromEntries(params),
    ...(saveEntry ? {auto_save:true} : {}),
    ...(saveEntry && dismissNotice ? {dismiss_save_notice:true} : {}),
    ...(useReceipt ? {save_with_receipt:true} : {}),
    approved: !dryRun && !saveEntry && !useReceipt && approved,
    dry_run_dialog_cancel: dryRun,
  };
}

export function layoutFeedback(meta: import("../types").AiEnhancementMeta | undefined, lang: import("../types").Lang) {
const t = (zh:string, en:string) => lang === "zh" ? zh : en;
if (!meta || !meta.vlm_status)
return "";
if (meta.vlm_status === "skipped")
return t("原生控件超过 " + meta.threshold + " 个，本次无需视觉补充。", "Over " + meta.threshold + " native controls. No visual scan needed.");
if (meta.vlm_status === "unconfigured" && !meta.vlm_requested)
return t("本次未向视觉模型发送请求。请检查「设置 → 模型配置」中的密钥和自动视觉识别授权，再从列表选中窗口重新识别。", "No vision request was sent. Check the key and automatic vision permission under Settings → Models, then select a window from the list and scan again.");
const messages: Record<string,[string,string]> = {
ok: ["视觉布局分析完成", "Visual layout analyzed"],
auth: ["模型服务拒绝了密钥，请在模型配置中测试并核对密钥。", "The service rejected the key. Check it in Models."],
quota: ["模型额度或调用频率受限。", "Model quota or rate limit reached."],
unsupported: ["模型服务未接受图片请求。", "The model did not accept the image request."],
timeout: ["本次视觉识别超时。", "Vision scan timed out."],
invalid: ["模型已返回结果，但无法核实区域格式。", "The model returned an invalid region format."],
image: ["未取得可用的窗口布局图，请检查窗口是否可见。", "No usable layout. Check that the window is visible."],
busy: ["视觉识别繁忙，请稍后重试。", "Vision is busy. Try again later."],
disabled: ["本次未启用视觉识别。", "Vision was off for this scan."]
};
const status=messages[meta.vlm_status];
if (meta.vlm_status === "ok") {
const n = meta.regions ?? 0;
return (meta.model_name || "VLM") + " · " + t("视觉布局分析完成，发现 " + n + " 个候选区域。", "Layout analyzed. Candidate regions: " + n + ".");
}
return status ? t(...status) : t("视觉识别未完成，请核对本次识别记录。", "Vision incomplete. Check the scan history.");
}
