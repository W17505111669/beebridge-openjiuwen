import React, { useLayoutEffect, useRef, useState } from "react";
import { BookOpen, ChevronLeft, ChevronRight, Wrench, X } from "lucide-react";
import { tr } from "../lib/i18n";
import type { AppKind, Lang } from "../types";
import { tutorialLessons } from "./TutorialLessons";
import { useTutorialTools } from "./TutorialTools";
import "./tutorial.css";

export interface TutorialDrawerProps {
  lang: Lang;
  open: boolean;
  activeFaults: string[];
  faultsKnown?:boolean;
  onClose: () => void;
  onJumpToWorkspace: (kind: AppKind, profileId: string) => void;
  onLocalScreenshots: (profileId: string, prod?: string, twin?: string) => void;
  onRefresh: () => Promise<void>;
}

export function TutorialDrawer(props: TutorialDrawerProps) {
  const {lang, open} = props;
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const dialog = useRef<HTMLDialogElement>(null);
  const reader = useRef<HTMLElement>(null);
  const [page, setPage] = useState(0);
  const [developer, setDeveloper] = useState(false);
  const tools = useTutorialTools(props);

  useLayoutEffect(() => {
    if (!open) {
      setDeveloper(false);
      return;
    }
    const modal = dialog.current!;
    modal.showModal();
    return () => modal.close();
  }, [open]);

  if (!open) return null;
  const lessons = tutorialLessons(lang);
  const lesson = lessons[page];
  const devLabel = t("开发者工具", "Developer tools");
  const contents = t("教程目录", "Contents");

  function onClose() {
    // Native focus restoration requires the dialog to still be in the document.
    dialog.current?.close();
    props.onClose();
  }

  function show(index: number) {
    setDeveloper(index === -1);
    if (index >= 0) setPage(index);
    if (reader.current) reader.current.scrollTop = 0;
  }

  return (
    <dialog className="bb-help" aria-labelledby="bb-help-title" ref={dialog}
      onCancel={e => { e.preventDefault(); onClose(); }}
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="bb-help-layout">
        <div className="bb-help-header">
          <BookOpen size={19} aria-hidden />
          <h2 id="bb-help-title">{t("使用教程", "Tutorials")}</h2>
          <button type="button" onClick={onClose} aria-label={t("关闭教程", "Close tutorials")}><X size={19} aria-hidden /></button>
        </div>
        <nav className="bb-help-nav" aria-label={contents}>
          <select aria-label={contents} value={developer ? -1 : page} onChange={e => show(Number(e.target.value))}>
            {lessons.map(({title}, i) => <option key={i} value={i}>{title}</option>)}
            <option value={-1}>{devLabel}</option>
          </select>
          <div className="bb-help-topics">
            {lessons.map(({title}, i) =>
              <button type="button" key={i} aria-current={!developer && i === page ? "page" : undefined}
                onClick={() => show(i)}>{title}</button>)}
          </div>
          <button type="button" aria-current={developer ? "page" : undefined} onClick={() => show(-1)}>
            <Wrench size={16} aria-hidden />{devLabel}
          </button>
        </nav>
        <article className="bb-help-reader" ref={reader} tabIndex={0} aria-labelledby="bb-help-topic">
          <h3 id="bb-help-topic" aria-live="polite">{developer ? devLabel : lesson.title}</h3>
          {developer ? tools : <>
            <p>{lesson.intro}</p>
            {lesson.command && <>
              <h4>{lesson.commandHint ?? t("在测试台目录运行，示例目录须为全新路径", "Run from the test app folder using a new data path")}</h4>
              <code dir="ltr">{lesson.command}</code>
            </>}
            <ol>
              {lesson.steps.map((step, i) => <li key={i}>{step}</li>)}
            </ol>
            <div className="bb-help-check">
              <h4>{t("怎样核对", "What to verify")}</h4>
              <p>{lesson.check}</p>
            </div>
            <div className="bb-help-stop">
              <h4>{t("什么时候停下", "When to stop")}</h4>
              <p>{lesson.stop}</p>
            </div>
          </>}
        </article>
        <div className="bb-help-footer">
          {developer
            ? <button type="button" onClick={() => show(page)}><ChevronLeft size={16} aria-hidden />{t("返回教程", "Back to guide")}</button>
            : <>
              <button type="button" disabled={page === 0} onClick={() => show(page - 1)}>
                <ChevronLeft size={16} aria-hidden />{t("上一节", "Previous")}
              </button>
              <span>{page + 1} / {lessons.length}</span>
              {page + 1 === lessons.length
                ? <button type="button" onClick={onClose}>{t("关闭教程", "Close tutorials")}</button>
                : <button type="button" onClick={() => show(page + 1)}>{t("下一节", "Next")}<ChevronRight size={16} aria-hidden /></button>}
            </>}
        </div>
      </div>
    </dialog>
  );
}
