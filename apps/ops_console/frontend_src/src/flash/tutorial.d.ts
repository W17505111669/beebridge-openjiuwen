import type React from "react";
import type { TutorialDrawerProps } from "../components/TutorialDrawer";
export function makeGuide(react: typeof React, icons: typeof import("./icons"),
  tools: (props: TutorialDrawerProps) => React.ReactNode
): React.ComponentType<TutorialDrawerProps>;
