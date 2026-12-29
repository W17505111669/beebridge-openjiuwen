import type React from "react";
import type { api } from "../lib/api";
import type { Lang } from "../types";

export interface ExcelEntry { job?: string; row?: number; fresh?: boolean }
export type OpenExcel = (entry?: ExcelEntry) => void;
export function displayMoney(amount: string | number): string;
export function phaseName(code: string, lang: Lang): string;
export function rowLabel(code: string, lang: Lang, labels?: Record<string, string>): string;
export function createDesktopExcel(
  react: typeof React, client: typeof api, icons: typeof import("./icons")
): React.ComponentType<{
  lang: Lang;
  preferred: string;
  connect: () => void;
  approve: (id: string, job: string) => void;
  entry: ExcelEntry;
  draft: React.MutableRefObject<unknown>;
  connected: {profile: string} | null;
  updateActivity: () => Promise<void>;
  refreshApprovals: () => void;
}>;
