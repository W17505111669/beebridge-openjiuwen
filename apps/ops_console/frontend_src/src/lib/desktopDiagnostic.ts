import type {Lang} from "../types";

// Closed vocabulary from desktop_diagnostics.py. Do not echo arbitrary messages,
// evidence, window titles, process names or provider errors into a diagnostic.
const steps:Record<string,[string,string]>={
  DESKTOP_UNAVAILABLE:["请核实当前 Windows 桌面及其访问权限。","Check the Windows desktop and its access permissions."],
  ADMISSION_FAILED:["请核对本地程序版本及隔离环境的准入条件。","Check the app version and isolated environment requirements."],
  PROCESS_CREATE_FAILED:["请核对程序的运行前提及启动权限。","Check the app prerequisites and launch permissions."],
  PROCESS_IDENTITY_UNVERIFIED:["请核对程序实例和隔离环境。","Verify the app instance and isolated environment."],
  PROCESS_EXITED:["请在本机查看应用退出记录。","Check the local app exit log."],
  WINDOW_WAIT_TIMEOUT:["请在本机确认当前实例是否仍在加载。","Check whether this instance is still loading."],
  NO_MAIN_WINDOW:["请确认目标程序已显示可见主窗口。","Check that the app has a visible main window."],
  WINDOW_AMBIGUOUS:["请在本机辨认目标实例并选择唯一窗口。","Identify the intended instance and choose a unique window."],
  WINDOW_BLOCKED:["请核对当前弹窗及窗口状态。","Check dialogs and the current window state."],
  WINDOW_CHANGED:["请重新确认当前实例和窗口。","Recheck the app instance and window."],
  STARTUP_BLOCKED:["请在本机核对程序显示的启动错误。","Check the startup error shown in the app."],
  CONTROL_SCAN_FAILED:["请在本机核对窗口中的控件是否可读取。","Check whether the window controls can be read."],
  UIA_TIMEOUT:["请确认当前窗口的辅助功能接口已响应。","Check whether UI Automation is responding."],
  IMAGE_SCOPE_DENIED:["请在本机核对窗口范围及敏感内容。","Check the window boundaries and any sensitive content."],
  IMAGE_CAPTURE_FAILED:["请核对当前窗口的显示状态及采集权限。","Check the window visibility and capture permissions."],
  IMAGE_BLANK:["请在本机确认窗口已绘制可见内容。","Check that the window has drawn visible content."],
};

export function parseDiagnostic(raw:unknown) {
  if (!raw || typeof raw!=="object") return;
  const {reason,correlation_id,next_step,action_dispatched}=raw as Record<string,unknown>;
  if (typeof reason!=="string" || !Object.hasOwn(steps,reason) || next_step!==steps[reason][0] ||
      typeof correlation_id!=="string" || !/^[0-9a-f]{16}$/.test(correlation_id)) return;
  return {reason,correlation_id,next_step,action_dispatched:action_dispatched===false ? false : undefined};
}

export function diagnosticText(raw:unknown,lang:Lang) {
  const data=parseDiagnostic(raw);
  if (!data) return "";
  const {reason,correlation_id,next_step,action_dispatched}=data;
  const paused=action_dispatched===false ? (lang==="zh" ? "未下发操作。" : "No action dispatched. ") : "";
  return paused+(lang==="zh" ? next_step : steps[reason][1])+" · "+reason+" · ID "+correlation_id;
}
