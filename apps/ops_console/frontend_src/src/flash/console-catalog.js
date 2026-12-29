// Keep retired built-in profiles out of the console, regardless of which server
// alias is returned. Match identifiers only. A user's display name is not an ID.
const retired = new Set([
  "legacy-desktop-engineering", "systemview-dsp-template", "systemview-5-0",
  "dolibarr-erp-sync", "legacy-expense-portal", "internal-expense-ticket"
]);
const retiredTools = new Set(["erp.create_voucher", "erp.void_voucher", "finance.reconcile_ledger"]);

function hidden(id) {
  return typeof id === "string" && retired.has(id.trim().toLowerCase().replaceAll("_", "-"));
}

function available(record) {
  const tool = typeof record?.tool_name === "string" ? record.tool_name : "";
  if ([record?.profile_id, record?.skill_id, record?.payload?.profile_id,
       record?.evidence_v2?.profile_id, record?.evidence_v2?.skill_id].some(hidden)) return false;
  if (retiredTools.has(tool)) return false;
  // The API uses both desktop.auto.<profile> and desktop.<profile>.auto_run.
  return !tool.split(".").some(hidden);
}

export function visibleRows(rows) {
  return Array.isArray(rows) ? rows.filter(available) : rows;
}

export function profiles(data) {
  const profiles = visibleRows(data.profiles);
  return {
    profiles, count: profiles?.length, desktop_supported: data.desktop_supported,
    mcp_tools: visibleRows(data.mcp_tools),
    registered_server_tools: visibleRows(data.registered_server_tools)
  };
}

export function planCatalog(data) {
  return { ...data, targets: data.targets.filter(target => !hidden(target.id)) };
}

export function records(data) {
  // Preserve the server's chain validation and global audit total. Do not
  // rewrite the status, approval details or evidence of the remaining records.
  return { ...data, items: visibleRows(data.items),
    ...(data.review_required && {review_required: visibleRows(data.review_required)}) };
}

export function ecosystem(data) {
  const skill = data.evolution_and_skill_rail;
  if (!hidden(skill?.active_skill_id)) return data;
  const {active_skill_id, active_skill_version, ...stats} = skill;
  return { ...data, evolution_and_skill_rail: stats };
}
