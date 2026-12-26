import type { DesktopAppProfile, DesktopControlSpec, Lang } from "../types";
import { tr } from "./i18n";

export type DesktopDraft = Record<string, string | null>;

export function exactTitle(title: string) {
  return "^" + title.replace(/[.*+?^$(){}|[\]\\]/g, "\\$&") + "$";
}

export function draftScopeChanged(previous: DesktopAppProfile, current: DesktopAppProfile) {
  const signature = (profile: DesktopAppProfile) => JSON.stringify([
    profile.profile_id, profile.window_title_regex, profile.active_page,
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
    const label = canonicalLabel(control.control_name || "") || control.field_key;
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
    const field = { key, name, control, options: radio ? [group ? group[2] : label] : [] };
    fields.push(field);
    if (group) groups.set(name, field);
  }
  return fields;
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

export function desktopRequest(
  profile: DesktopAppProfile, goal: string, values: DesktopDraft,
  custom: Array<{key: string; value: string}>, dryRun: boolean, approved: boolean, lang: Lang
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
  return {
    title_regex: profile.window_title_regex,
    profile_id: profile.profile_id,
    goal: goal.trim(),
    params: Object.fromEntries(params),
    approved: !dryRun && approved,
    dry_run_dialog_cancel: dryRun,
  };
}
