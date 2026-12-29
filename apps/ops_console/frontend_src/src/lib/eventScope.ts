type Scope = { app_type?: unknown; profile_id?: unknown };
export function sameTarget(kind: string, id: string, event: Scope): boolean {
  return Boolean(id && kind) && event.app_type === kind && event.profile_id === id;
}
