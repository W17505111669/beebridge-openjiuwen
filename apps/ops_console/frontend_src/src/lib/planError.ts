import type {Lang} from "../types";
import {ApiError} from "./api";
import {translate} from "./planSteps";

export function planError(error:unknown, lang:Lang) {
  const t=translate(lang);
  if (error instanceof ApiError) {
    if (error.status===401 || error.status===403) return t("请先核对控制台权限。","Check console access first.");
    if (error.errorCode==="TARGET_CHANGED") return t("目标或策略已变化。请核对目标，重新保存草稿并发布。","Target or policy changed. Check the target, save a new draft and republish.");
    if (lang==="en" && error.en) return error.en;
    if (lang==="zh" && error.errorCode && error.message) return error.message;
    if (error.status===422) return t("请检查名称、字段名、行数和等待时限。","Check names, mappings, row limit and timeouts.");
    if (error.status===409) return t("版本或预览已变化，请刷新核对。","Version or preview changed. Refresh to check.");
  }
  return t("无法确认最新状态。请刷新核对。","Could not confirm the latest state. Refresh to check.");
}
