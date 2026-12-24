type FieldDefault = { key: string; default_value?: string; field_type?: string; multiple?: boolean };
type NativeForm = {
  base_url: string;
  entry_path: string;
  write_endpoint_paths: string[];
  native_post_defaults?: Record<string, string>;
};

export function nativePostNotice(form: NativeForm, lang: string) {
  const names = Object.keys(form.native_post_defaults ?? {}).sort();
  if (!names.length) return "";
  const note = lang === "zh"
    ? "此表单在同一地址打开和提交。浏览器会附带下列字段的默认值，包括空值、只读或隐藏字段。请先核对原页面，确认其中没有未授权的金额、收款方或操作指令。是否登记这些字段？"
    : "This form opens and submits at the same URL. The browser includes defaults for these fields, including empty, read-only or hidden entries. Check the page for unintended amounts, recipients or actions. Register these fields?";
  return [note, form.base_url + form.entry_path, names.join(", ")].join("\n\n");
}

export function canRefreshNativePost(saved: NativeForm, fresh: NativeForm) {
  if (!Object.keys(saved.native_post_defaults ?? {}).length &&
      !Object.keys(fresh.native_post_defaults ?? {}).length) return true;
  return !!Object.keys(fresh.native_post_defaults ?? {}).length &&
    fresh.base_url === saved.base_url && fresh.entry_path === saved.entry_path &&
    saved.write_endpoint_paths.length === 1 && fresh.write_endpoint_paths.length === 1 &&
    saved.write_endpoint_paths[0] === saved.entry_path && fresh.write_endpoint_paths[0] === fresh.entry_path;
}

export function compatibleDraft<T>(previous: Record<string, T>, fields: FieldDefault[], prior: FieldDefault[]) {
  const byKey = new Map(prior.map(field => [field.key, field]));
  return Object.fromEntries(fields.flatMap(field => {
    const last = byKey.get(field.key);
    if (!last || last.field_type !== field.field_type || !!last.multiple !== !!field.multiple ||
        !Object.prototype.hasOwnProperty.call(previous, field.key)) return [];
    return [[field.key, previous[field.key]] as const];
  })) as Record<string, T>;
}

export function mergeDraft(prev: Record<string, string>, fields: FieldDefault[]): Record<string, string> {
  return Object.fromEntries(fields.map(field => [
    field.key,
    Object.prototype.hasOwnProperty.call(prev, field.key) ? prev[field.key] : field.default_value ?? "",
  ]));
}
