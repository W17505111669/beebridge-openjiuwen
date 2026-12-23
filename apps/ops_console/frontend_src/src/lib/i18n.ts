import type { Lang } from "../types";

export const ROLE_LABELS: Record<Lang, Record<string, string>> = {
  zh: {
    leader: "蜂王调度",
    scout: "侦察勘探",
    weaver: "孪生织网",
    runner: "工蜂执行",
    guardian: "风控守卫",
    auditor: "对账审计",
  },
  en: {
    leader: "Leader",
    scout: "Scout",
    weaver: "Weaver",
    runner: "Runner",
    guardian: "Guardian",
    auditor: "Auditor",
  },
};

export const FAULT_CATALOG: Array<{ id: string; zh: string; en: string }> = [
  { id: "F01", zh: "ID/类名漂移", en: "ID/Class Drift" },
  { id: "F02", zh: "同义文案替换", en: "Synonym Copy" },
  { id: "F03", zh: "表格列序调换", en: "Table Columns" },
  { id: "F04", zh: "嵌套 iframe", en: "Nested iframe" },
  { id: "F05", zh: "合规提示弹窗", en: "Policy Modal" },
  { id: "F06", zh: "二次金额确认", en: "Double Confirm" },
  { id: "F07", zh: "双保存按钮歧义", en: "Dual Save Btn" },
  { id: "F08", zh: "Canvas 图形按钮", en: "Canvas Button" },
  { id: "F09", zh: "异步延迟抖动", en: "Async Jitter" },
  { id: "F10", zh: "图形验证码门控", en: "CAPTCHA Gate" },
  { id: "F11", zh: "下游 500 故障", en: "Downstream 500" },
  { id: "F12", zh: "假成功金额篡改", en: "Silent Tamper" },
];

export function tr(lang: Lang, zh: string, en: string): string {
  return lang === "zh" ? zh : en;
}
