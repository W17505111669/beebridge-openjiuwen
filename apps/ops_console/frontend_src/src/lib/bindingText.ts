import type { Lang } from "../types";
import { tr } from "./i18n";
import { ApiError } from "./api";
import { diagnosticText } from "./desktopDiagnostic";

const messages: Record<string, [string, string]> = {
  UNSUPPORTED: ["尚未证实填写不会自动保存，或缺少独立查账方式。仅可标定。可用 tests/manual/Start-D1-Practice.cmd 练习。",
    "Mapping only. Safe editing without auto-save and independent verification are both required."],
  UNMAPPED: ["有标签缺失或重名的控件。核实用途后重新检查。",
    "Some controls have missing or duplicate labels. Check their purpose and inspect again."],
  PROTECTED: ["存在敏感或不支持的输入项。请人工核对。","Sensitive or unsupported inputs require manual review."],
  TEMPLATE_CHANGED: ["窗口结构与原版本不同。请重新检查控件。","The layout has changed. Inspect the controls again."],
  OCCUPIED: ["目标已有内容。请保留原窗口并人工核对。","The target contains data. Preserve the window for review."],
  PENDING: ["该单已有待核对记录。请查看交接记录，勿重复填写。","This record is pending. Review handoffs and do not fill again."],
  POLICY: ["当前策略未允许填入。","Current policy does not permit filling."],
  NEED_MAPPING: ["请先核对字段名称并保存标定。","Review field names and save the mapping first."],
  BINDING_CONFLICT: ["标定版本已更新。请重新检查并比对。","The mapping has changed. Inspect and compare again."],
  INVALID_BINDING: ["请核对字段名称、必填项和输入格式。","Check names, required fields and input formats."],
  TARGET_CHANGED: ["目标与预览不符。请重新检查窗口。","The target differs from the preview. Inspect it again."],
  WINDOW_AMBIGUOUS: ["存在多个匹配窗口。请先确认目标，只保留一个匹配窗口，再重新检查。",
    "Multiple windows match. Identify the target and inspect again with only that window open."],
  WINDOW_BLOCKED: ["窗口暂时不可用。请核对遮挡、弹窗和访问权限。","The window is blocked. Check dialogs and access permissions."],
  WINDOW_NOT_FOUND: ["请先在本机打开已登记的软件和对应业务页，再重新检查。","Open the registered app and its business form locally, then inspect again."],
  WINDOW_CHANGED: ["未找到原窗口或窗口已变化。请打开已登记的业务页并重新检查。","The original window is missing or has changed. Open the registered form and inspect again."],
  REVIEW_REQUIRED: ["窗口或程序与登记不符。请核对应用配置。","The window or program differs from the registered app. Check the profile."],
  RECHECK_REQUIRED: ["结果待核实。请按原单号只读查账，勿重投。","Outcome unknown. Check the original record without retrying."],
  PREVIEW_EXPIRED: ["预览已失效。请重新核对目标和单据。","The preview has expired. Recheck the window and record."],
  NOT_ELIGIBLE: ["该窗口未满足仅填条件。可查看字段并人工核对。","This window is not eligible for filling. Review the fields manually."],
  STORE_UNAVAILABLE: ["登记记录暂时不可用。请保留窗口并稍后查账。","Registration records unavailable. Keep the window open and check again later."],
  INVALID_BINDING_RESPONSE: ["返回的记录不完整。请保留窗口并核对登记。","Incomplete response. Keep the window open and check handoffs."],
};

export function bindingReason(code: string, lang: Lang) {
  if (Object.hasOwn(messages, code)) return tr(lang, ...messages[code]);
  return tr(lang, "需人工核对", "Manual review required") + " · " + code;
}

export function bindingError(error: unknown, lang: Lang) {
  if (error instanceof ApiError) {
    if (error.diagnostic) return diagnosticText(error.diagnostic,lang);
    if (error.errorCode) return bindingReason(error.errorCode, lang);
    return tr(lang, "请求未完成", "Request failed") + " · HTTP " + error.status;
  }
  if (error instanceof Error && error.message === "INVALID_BINDING_RESPONSE") return bindingReason(error.message, lang);
  return tr(lang, "无法取得结果。请检查本机服务。", "Result unavailable. Check the local service.");
}
