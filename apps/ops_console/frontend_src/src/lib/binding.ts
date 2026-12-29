
import type { DesktopWindowInfo } from "../types";

export type BindingTarget = {profile_id: string; title_regex: string};
export type BindingValues = Record<string, string>;
export type BindingControl = {
  previous_field?: string;
  key: string; label: string; kind: string; field: string; required: boolean; box: number[]; detail: string;
  role: "input" | "readonly" | "environment" | "unknown" | "action";
};
export type BindingSnapshot = {
  vision_instance?: string;
  window_title: string; application: string; fingerprint: string; version: string;
  document_key: string; eligible: boolean; reasons: string[]; controls: BindingControl[];
};
export type BindingPreview = {
  token: string; window_title: string; business_id: string; allowed: boolean; reasons: string[];
  changes: {key: string; field: string; before: string; after: string}[];
};
export type Handoff = {
  action_id: string; profile_id: string; window_title: string; business_id: string; message: string;
  status: "HANDOFF" | "INPUT_UNVERIFIED" | "MANUAL_SAVED" | "MANUAL_DISCARDED" | "SENDING" | "NOT_SENT";
  fields: {field: string; state: "NOT_STARTED" | "ATTEMPTED" | "MATCH" | "DIFFERENT" | "UNKNOWN"}[];
};

function invalid(): never { throw new Error("INVALID_BINDING_RESPONSE"); }
function hasStrings(value: unknown, ...keys: string[]): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value) &&
    keys.every(key => typeof (value as Record<string, unknown>)[key] === "string");
}
function stringList(value: unknown) {
  return Array.isArray(value) && value.every(item => typeof item === "string");
}

export function parseSnapshot(data: unknown): BindingSnapshot {
  if (!hasStrings(data, "window_title", "application", "fingerprint", "version", "document_key") ||
      !data.window_title || !data.fingerprint || !stringList(data.reasons) || typeof data.eligible !== "boolean" ||
      !Array.isArray(data.controls) || !data.controls.every(c =>
        hasStrings(c, "key", "label", "kind", "role", "field", "detail") && c.key &&
        ["input", "readonly", "environment", "unknown", "action"].includes(String(c.role)) &&
        (c.previous_field == null || typeof c.previous_field === "string") &&
        typeof c.required === "boolean" && Array.isArray(c.box) && c.box.every(Number.isFinite))) invalid();
  return data as BindingSnapshot;
}

export function parsePreview(data: unknown): BindingPreview {
  if (!hasStrings(data, "window_title", "business_id", "token") || typeof data.allowed !== "boolean" ||
      !stringList(data.reasons) || !Array.isArray(data.changes) ||
      !data.changes.every(row => hasStrings(row, "key", "field", "before", "after"))) invalid();
  return data as BindingPreview;
}

export function parseHandoff(data: unknown): Handoff {
  if (!hasStrings(data, "window_title", "action_id", "profile_id", "business_id", "status", "message") ||
      !data.action_id || !data.business_id || !data.profile_id ||
      !["HANDOFF", "INPUT_UNVERIFIED", "MANUAL_SAVED", "MANUAL_DISCARDED", "SENDING", "NOT_SENT"].includes(String(data.status)) ||
      !Array.isArray(data.fields) || !data.fields.every(row => hasStrings(row, "field", "state") &&
        ["NOT_STARTED", "ATTEMPTED", "MATCH", "DIFFERENT", "UNKNOWN"].includes(String(row.state)))) invalid();
  return data as Handoff;
}

export function parseHistory(data: unknown) {
  if (!hasStrings(data) || !Array.isArray(data.items)) invalid();
  return data.items.map(parseHandoff);
}

export function pendingHandoff(item: Handoff) {
  return item.status !== "MANUAL_DISCARDED" && item.status !== "MANUAL_SAVED" && item.status !== "NOT_SENT";
}

export function hasPending(items: Handoff[], profile: string) {
  return items.some(item => item.profile_id === profile && pendingHandoff(item));
}

export function windowChoices(windows: DesktopWindowInfo[], executable: string) {
  const titles = new Set(windows.filter(w => executable && w.title &&
    w.process_name.toLowerCase() === executable.toLowerCase()).map(w => w.title));
  return Array.from(titles, title => ({title, unique: windows.filter(w => w.title === title).length === 1}));
}

export function controlDiagram(controls: BindingControl[]) {
  const boxes = controls.flatMap(({box: [x,y,w,h]}, i) =>
    x >= 0 && y >= 0 && w > 0 && h > 0 ? [{x,y,w,h,i}] : []);
  const width = Math.max(1, ...boxes.map(b => b.x + b.w));
  const height = Math.max(1, ...boxes.map(b => b.y + b.h));
  return {boxes, viewBox: [0, 0, width, height].join(" ")};
}

export function sameHandoff(previous: Handoff, result: Handoff) {
  return previous.action_id === result.action_id && previous.profile_id === result.profile_id &&
    previous.business_id === result.business_id;
}

export function compareControls(previous: BindingSnapshot, current: BindingSnapshot) {
  const old = new Map(previous.controls.map(c => [c.key, c]));
  const next = new Map(current.controls.map(c => [c.key, c]));
  const differences = [];
  for (const key of new Set([...old.keys(), ...next.keys()])) {
    const before = old.get(key);
    const after = next.get(key);
    if (before && after && before.label === after.label && before.role === after.role &&
        before.kind === after.kind && before.required === after.required) continue;
    differences.push({key, before: before?.label ?? "", after: after?.label ?? "",
      issue: !before ? "added" : !after ? "missing" : "changed"});
  }
  return differences;
}

export function fieldObservations(data: unknown) {
  const flag = (v: unknown) => typeof v === "boolean" ? v : null;
  if (!Array.isArray(data)) return [];
  return data.flatMap(row => hasStrings(row, "field") ? [{
    field: String(row.field), attempted: flag(row.attempted), changed: flag(row.changed), verified: flag(row.verified),
    ...(row.unchanged_verified === true && row.attempted === false && row.changed === false
      && row.verified == null ? { unchanged_verified: true } : {}),
  }] : []);
}

export function mappable(control: BindingControl) {
  return control.role === "input" || control.role === "unknown";
}

export function reviewMapping(snapshot: BindingSnapshot, draft: BindingValues) {
  const rows = snapshot.controls.filter(mappable);
  const mapping = Object.fromEntries(rows.map(({key}) => [key, Object.hasOwn(draft, key) ? draft[key].trim() : ""]));
  const normalize = (name: string) => name.normalize("NFKC").toLowerCase().replace(/[\s_:*：第]/gu, "");
  const counts = new Map<string, number>();
  for (const name of Object.values(mapping)) {
    const folded = normalize(name);
    counts.set(folded, (counts.get(folded) ?? 0) + 1);
  }
  const issues = Object.fromEntries(rows.flatMap(({key}) => {
    if (!mapping[key]) return [[key, "missing"]];
    const folded = normalize(mapping[key]);
    if (!folded || !/^[\p{L}\p{N}_ .()（）/·-]{1,40}$/u.test(mapping[key])) return [[key, "invalid"]];
    if (counts.get(folded) !== 1) return [[key, "duplicate"]];
    return [];
  }));
  const differences = rows.flatMap(({key, field, previous_field}) => {
    const before = snapshot.version ? previous_field ?? field : "";
    return before === mapping[key] ? [] : [{key, before, after: mapping[key]}];
  });
  const unique = new Set(snapshot.controls.map(c => c.key)).size === snapshot.controls.length;
  const valid = unique && rows.length > 0 && !Object.keys(issues).length;
  return {mapping, issues, differences, unique,
    canSave: valid && (differences.length > 0 || snapshot.reasons.includes("TEMPLATE_CHANGED")),
    canUse: valid && !differences.length && !!snapshot.version.trim() &&
      snapshot.eligible === true && !snapshot.reasons.length && rows.every(c => c.role === "input" && !!c.label.trim()) &&
      rows.some(c => c.key === snapshot.document_key)};
}

export function savedNames(snapshot: BindingSnapshot) {
  return Object.fromEntries(snapshot.controls.filter(mappable).map(c => [c.key, c.field]));
}

export function validValue(snapshot: BindingSnapshot, key: string, value: string) {
  return key === snapshot.document_key ? /^[A-Za-z0-9_-]{1,48}$/.test(value) :
    value === value.trim() && /^[^|\p{C}\p{Zl}\p{Zp}]{1,80}$/u.test(value);
}

export function previewRequest(target: BindingTarget, snapshot: BindingSnapshot, values: BindingValues) {
  if (!reviewMapping(snapshot, savedNames(snapshot)).canUse) return null;
  const inputs = snapshot.controls.filter(c => c.role === "input");
  if (Object.keys(values).some(key => !inputs.some(c => c.key === key) || (values[key] && !validValue(snapshot, key, values[key]))) ||
      inputs.some(c => c.required && (!Object.hasOwn(values, c.key) || !values[c.key].trim()))) return null;
  // Keep identifiers as text. An omitted value never means "clear the control".
  const supplied = Object.entries(values).filter(([, value]) => value.trim());
  if (!supplied.length) return null;
  return {...target, fingerprint: snapshot.fingerprint, version: snapshot.version, values: Object.fromEntries(supplied)};
}

export function fillRequest(target: BindingTarget, snapshot: BindingSnapshot, values: BindingValues,
                            preview: BindingPreview, confirmed: boolean) {
  const request = previewRequest(target, snapshot, values);
  if (!request || !confirmed || preview.allowed !== true || !preview.token.trim() || !preview.business_id.trim() ||
      preview.window_title !== snapshot.window_title || preview.business_id !== request.values[snapshot.document_key] ||
      preview.reasons.length) return null;
  const rows = new Map(preview.changes.map(row => [row.key, row]));
  if (rows.size !== preview.changes.length || rows.size !== Object.keys(request.values).length) return null;
  for (const [key, value] of Object.entries(request.values)) {
    const row = rows.get(key);
    if (!row || row.field !== snapshot.controls.find(c => c.key === key)?.field ||
        row.after !== value || (row.before !== "" && row.before !== value)) return null;
  }
  return {...request, token: preview.token};
}
