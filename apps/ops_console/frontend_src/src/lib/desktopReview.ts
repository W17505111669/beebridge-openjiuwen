import {api} from "./api";

export type DesktopReviewRequest =
  | {action_id:string; decision:"check"}
  | {action_id:string; decision:"saved" | "unsaved"; token:string};

const statuses = ["MATCH", "ABSENT", "DRAFT", "MISMATCH", "UNAVAILABLE", "SAVED", "NOT_SAVED"] as const;
const reasons = ["RESTART_IDENTITY_MISSING", "WINDOW_UNAVAILABLE", "AUTO_SAVE_UNKNOWN", "LEGACY_REBOUND"] as const;
export interface DesktopReviewResponse {
  action_id:string;
  run_id:string;
  business_id:string;
  status:typeof statuses[number];
  closed_status?:"SAVED" | "NOT_SAVED";
  token?:string;
  fields:number;
  rows:number;
  unread:string[];
  reason?:string;
}
export type ReviewDecision = DesktopReviewRequest["decision"];
export type ReviewResult = Omit<DesktopReviewResponse, "token" | "reason"> & {reason?:typeof reasons[number]};
export interface ReviewView {
  busy?:boolean;
  stale?:boolean;
  result?:ReviewResult;
  allowed?:"saved" | "unsaved";
}

export function reviewUnread(value:unknown): string[] | undefined {
  return Array.isArray(value) && value.every(name => typeof name === "string") ? value : undefined;
}

export function desktopReviewId(kind:unknown, id:unknown) {
  return kind === "desktop" && typeof id === "string" && /^[a-f0-9]{32}$/.test(id) ? id : undefined;
}

export function closedReviewWarning(result?: ReviewResult) {
  return !!result?.closed_status && result.status !== result.closed_status;
}

export function reviewClosed(result?: ReviewResult) {
  return !!result?.closed_status || result?.status === "SAVED" || result?.status === "NOT_SAVED";
}

// Keep the single-use token out of report data, history, and rendered state.
export function desktopReviewSession(action_id:string, notify:(view:ReviewView) => void, closed = false) {
  const controller = new AbortController();
  let busy = false;
  let approval: {decision:"saved" | "unsaved"; token:string; expires:number} | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  function clear() {
    clearTimeout(timer);
    approval = undefined;
  }
  function expire() {
    clear();
    if (!controller.signal.aborted) notify({stale:true});
  }
  async function decide(decision:ReviewDecision) {
    if (busy || controller.signal.aborted || !desktopReviewId("desktop", action_id)) return;
    let request: DesktopReviewRequest;
    if (decision === "check") request = {action_id, decision};
    else {
      if (approval?.decision !== decision) return;
      if (Date.now() >= approval.expires) return expire();
      request = {action_id, decision, token:approval.token};
    }
    busy = true;
    clear();
    notify({busy:true});
    // Start at dispatch so network latency never extends the two-minute validity window.
    const expires = Date.now() + 120_000;
    try {
      const reply = await api.reviewDesktop(request, controller.signal);
      if (controller.signal.aborted) return;
      const {run_id, business_id, status, closed_status, fields, rows, unread, token} = reply;
      const reason = reasons.find(code => code === reply.reason);
      if (reply.action_id !== action_id || !statuses.includes(status) ||
          (closed_status !== undefined && closed_status !== "SAVED" && closed_status !== "NOT_SAVED") ||
          typeof run_id !== "string" || typeof business_id !== "string" ||
          !Number.isSafeInteger(fields) || fields < 0 || !Number.isSafeInteger(rows) || rows < -1 ||
          !reviewUnread(unread)) return expire();
      if (status === "SAVED" || status === "NOT_SAVED") {
        if ((closed_status && closed_status !== status) || rows < 0 || !run_id || !business_id) return expire();
        closed = true;
      }
      if (closed_status) closed = true;
      if (status === "MATCH" || status === "ABSENT") {
        const remaining = expires - Date.now();
        if (closed || (reason && !(status === "MATCH" && reason === "LEGACY_REBOUND")) ||
            decision !== "check" || typeof token !== "string" || !token.trim() ||
            remaining <= 0 || rows < 0 || !run_id || !business_id) return expire();
        approval = {decision:status === "MATCH" ? "saved" : "unsaved", token, expires};
        timer = setTimeout(expire, remaining);
      }
      notify({result:{action_id, run_id, business_id, status, fields, rows, unread, closed_status, reason}, allowed:approval?.decision});
    } catch {
      expire();
    } finally {
      busy = false;
    }
  }
  return {decide, dispose() {clear(); controller.abort();}};
}
