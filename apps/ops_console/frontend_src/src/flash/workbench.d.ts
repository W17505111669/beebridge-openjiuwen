import type React from "react";
import type { api } from "../lib/api";
import type { orderText } from "../lib/orderText";
import type { AppKind, ConsoleScope, NavSection, SettingsPayload } from "../types";
import type { ShellProps, Shortcut } from "../components/OfficeShell";
import type { OfficeInbox } from "../components/OfficeInbox";
import type { OpenExcel } from "./desktop-excel";

interface RecentJob {
  id: string;
  state: string;
  filename: string;
  counts: Record<string, number>;
}
export interface Activity {
  jobs: RecentJob[];
  state: "loading" | "ready" | "failed";
  refresh: () => Promise<void>;
}
export function needsAction(job: RecentJob): boolean;
export function useDesktopActivity(react: typeof React, client: typeof api, enabled: boolean, nav: NavSection): Activity;
type HomeProps = React.ComponentProps<typeof OfficeInbox> & {
  scope: ConsoleScope;
  openExcel?: OpenExcel;
  activity: Activity;
  apps: Shortcut[];
  catalogState: "loading" | "ready" | "error";
  open: (kind: AppKind, profileId: string) => void;
  settings: (index: number) => void;
  settingsData: SettingsPayload | null;
  limit: number;
  go: (page: NavSection) => void;
};
export function makeWorkbench(
  react: typeof React, icons: typeof import("./icons"), client: typeof api, statusText: typeof orderText
): {Shell: React.ComponentType<ShellProps>; Home: React.ComponentType<HomeProps>};
