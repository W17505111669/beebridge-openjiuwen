import React from "react";
import * as icons from "../flash/icons";
import { makeGuide } from "../flash/tutorial";
import type { Lang } from "../types";
import { useTutorialTools } from "./TutorialTools";

export interface TutorialDrawerProps {
  lang: Lang;
  open: boolean;
  activeFaults: string[];
  faultsKnown?: boolean;
  onClose: () => void;
  onRefresh: () => Promise<void>;
}

export const TutorialDrawer = makeGuide(React, icons, useTutorialTools);
