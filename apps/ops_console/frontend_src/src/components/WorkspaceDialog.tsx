import React, { useLayoutEffect, useRef } from "react";
import "./workspace-office.css";

// Native dialogs keep focus inside the active panel, restore it on close, and handle Esc.
export function WorkspaceDialog({ title, onClose, children, image = false }: {
  title: string;
  onClose: () => void;
  children: React.ReactNode;
  image?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog aria-label={title} ref={ref} className={image ? "ws-dialog ws-image" : "ws-dialog"}
      onCancel={e => { e.preventDefault(); e.stopPropagation(); onClose(); }}
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      {children}
    </dialog>
  );
}
