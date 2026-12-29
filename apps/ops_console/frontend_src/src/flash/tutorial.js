import { guideLessons } from "./tutorial-lessons.js";

const bookmark = "beebridge.guide.flash18";
const translations = { zh: (zh, en) => zh, en: (zh, en) => en };
const catalogs = { zh: guideLessons("zh"), en: guideLessons("en") };
const index = catalogs.zh.map((page, i) => {
  const searchable = Object.values(catalogs).flatMap(list => {
    const { title, intro, check, stop, steps, keywords, group, command, sample, table } = list[i];
    return [title, intro, ...steps.flat(), check, stop, group, keywords, command, ...(sample || table || []).flat()];
  });
  return { id: page.id, titles: [page.title, catalogs.en[i].title].join(" ").toLowerCase(), text: searchable.filter(Boolean).join(" ").toLowerCase() };
});
const valid = id => index.some(page => page.id === id);

function loadProgress() {
  let data;
  try { data = JSON.parse(localStorage.getItem(bookmark)); } catch {}
  return {
    current: valid(data?.current) ? data.current : "practice",
    read: Array.isArray(data?.read) ? [...new Set(data.read.filter(valid))] : []
  };
}

// Reuse the console's React instance, icons and guarded tools. The exercise uses only local fixtures.
export function makeGuide(React, icons, useTutorialTools) {
  const { createElement: h, useState, useRef, useEffect, useLayoutEffect } = React;
  const icon = (name, size = 17) => h(icons[name], { size, strokeWidth: 1.85, "aria-hidden": true });
  const btn = (attrs, ...children) => h("button", { type: "button", ...attrs }, ...children);

  function Practice({ t, stage, advance }) {
    const [error, setError] = useState("");
    const view = useRef();
    const prompts = [
      t("找出标签为 SHIP01 的发运单 A", "Find shipment A tagged SHIP01"),
      t("原单收货地是苏州。点出填错的一栏", "The destination is 苏州. Pick the incorrect field"),
      t("只检查草稿，不改动窗口。该选哪种方式？", "Which mode checks the draft without editing the window?"),
      t("模拟预检完成", "Simulation complete")
    ];
    function next() {
      setError("");
      advance(stage === 3 ? 0 : stage + 1);
      view.current.focus({ preventScroll: true });
    }
    const choice = (id, ok, reason, ...children) => btn({
      key: id, className: "tg-choice", onClick: ok ? next : () => setError(reason),
      "data-choice": id
    }, ...children);
    const windowChoice = (letter, tag) => choice(letter, letter === "A",
      t("这是另一张单。核对标题中的 A 和标签 SHIP01。", "This is another shipment. Look for A and SHIP01."),
      h("span", { className: "tg-monitor" }, icon("Monitor", 21)),
      h("span", null, h("b", null, "发运单 " + letter + " · " + tag), h("small", null, "FormLabPro.exe")),
      icon("ChevronRight", 16));
    const fieldChoice = (field, val, ok) => choice(field, ok,
      t("这项与原单一致。请再看收货地，原单写的是苏州。", "This value matches. Compare 收货地 with 苏州."),
      h("span", null, field), h("b", null, val));
    return h("section", { className: "tg-exercise", "aria-label": t("交互练习", "Interactive practice") },
      h("div", { className: "tg-stages" }, [t("选择窗口", "Window"), t("核对字段", "Fields"), t("选择方式", "Mode")].map((label, i) =>
        h("div", { key: label, "data-state": stage === i ? "current" : stage > i ? "done" : "next",
          "aria-current": stage === i ? "step" : undefined },
          h("span", null, stage > i ? icon("Check", 15) : i + 1), label))),
      h("div", { className: "tg-board" },
        h("div", { className: "tg-simulator", tabIndex: -1, ref: view, role: "group", "aria-labelledby": "tg-prompt" },
          h("div", { className: "tg-simbar" }, icon("PanelsTopLeft", 15), "BeeBridge", h("span", null, t("操作模拟", "Simulation")),
            stage > 0 && stage < 3 && btn({ onClick: () => { setError(""); advance(0); view.current.focus(); } },
              icon("RotateCcw", 13), t("重来", "Restart"))),
          h("div", { key: stage, className: "tg-task" },
            h("h4", { id: "tg-prompt", "aria-live": "polite" }, stage === 3 && icon("CircleCheck", 22), prompts[stage]),
            stage === 0 && h("div", { className: "tg-pair" }, windowChoice("A", "SHIP01"), windowChoice("B", "SHIP02")),
            stage === 1 && h("div", { className: "tg-fields" },
              fieldChoice("发运单号", "DO-26017", false), fieldChoice("收货人", "星洲实验室", false), fieldChoice("收货地", "杭州", true)),
            stage === 2 && h(React.Fragment, null,
              h("div", { className: "tg-correction" }, icon("Check", 15), t("草稿已订正", "Draft corrected"), " · 收货地", h("del", null, "杭州"), icon("ArrowRight", 14), "苏州"),
              h("div", { className: "tg-pair" },
                choice("preview", true, "", icon("ScanLine", 20), t("仅预检", "Preflight only")),
                choice("live", false, t("实际执行可能改变原窗口。要保留原样，请选「仅预检」。", "Live execution may edit the window. Pick Preflight only to keep it unchanged."), icon("Play", 18), t("实际执行", "Live execution")))),
            stage === 3 && h("div", { className: "tg-success" },
              h("p", null, "发运单 A · DO-26017 · 星洲实验室 · 苏州"),
              h("p", null, t("已核对 3 个字段。没有填写、点击或保存。", "3 fields reviewed. No edits, clicks or saves.")),
              btn({onClick: next}, icon("RotateCcw", 15), t("再练一次", "Try again"))),
            error && h("p", { role: "status", className: "tg-feedback" }, icon("Info", 16), error)
          )
        )
      ),
      h("div", { className: "tg-note" }, icon("ShieldCheck", 17),
        t("练习只在教程内模拟，不会读取或操作你的桌面。", "This exercise cannot read or operate your desktop."))
    );
  }

  function Copy({ t, text }) {
    const [label, setLabel] = useState("");
    useEffect(() => {
      if (!label) return;
      const timer = setTimeout(() => setLabel(""), 2200);
      return () => clearTimeout(timer);
    }, [label]);
    async function copy() {
      try { await navigator.clipboard.writeText(text); setLabel("ok"); }
      catch { setLabel("manual"); }
    }
    return btn({ onClick: copy, className: "tg-copy", "aria-live": "polite" },
      icon(label === "ok" ? "Check" : "Copy", 14),
      label === "ok" ? t("已复制", "Copied") : label === "manual" ? t("请手动选择复制", "Select and copy") : t("复制", "Copy"));
  }

  function instructions(text) {
    return text.split(/(「[^」]+」)/g).map((part,i) => i % 2
      ? h("strong", { key:i }, part.slice(1,-1)) : part);
  }

  function Lesson({ t, lesson, expanded }) {
    const { steps, command, sample, table, example, check, stop } = lesson;
    const note = (name, title, message) => h("section", { className: "tg-tip" },
      icon(name, 19), h("div", null, h("h4", null, title), h("p", null, message)));
    return h(React.Fragment, null,
      command && h("details", { className: "tg-command", open: expanded.has(lesson.id),
        onToggle: e => e.currentTarget.open ? expanded.add(lesson.id) : expanded.delete(lesson.id) },
        h("summary", null, icon("Terminal", 16), t("用 PowerShell 打开练习窗口", "Launch from PowerShell"), icon("ChevronDown", 16)),
        h("p", null, t("在 lab 文件夹运行。先确认数据目录未使用，重复练习请更换目录和标签。", "Run in lab. Use a fresh data folder and unique tag each time.")),
        h("div", null, h("code", null, command), h(Copy, { t, text: command }))),
      h("ol", { className: "tg-instructions" }, steps.map(([heading, body], i) =>
        h("li", { key: i }, h("h4", null, heading), h("p", null, instructions(body))))),
      example && h("section", { className: "tg-data" },
        h("div", null, icon("Code", 17), h("h4", null, t("预检示例 · JSON", "Preflight example · JSON")),
          h(Copy, { t, text: example })),
        h("pre", null, h("code", null, example))),
      (sample || table) && h("section", { className: "tg-data" },
        h("div", null, icon("Table2", 17), h("h4", null, t("模拟数据", "Sample data")),
          h(Copy, { t, text: (sample || table).map(row => row.join("\t")).join("\n") })),
        sample && h("dl", null, sample.map(([key, value]) =>
          h("div", {key}, h("dt", null, key), h("dd", null, value)))),
        table && h("table", null,
          h("thead", null, h("tr", null, table[0].map((label,i) => h("th", {key:i, scope:"col"}, label)))),
          h("tbody", null, table.slice(1).map((row,i) => h("tr",{key:i},row.map((v,j) => h("td",{key:j},v))))))),
      h("div", { className: "tg-tips" },
        note("CircleCheck", t("怎样核对", "Verify the result"), check),
        note("TriangleAlert", t("什么时候停下", "When to stop"), stop))
    );
  }

  return function TutorialDrawer(props) {
    const lang = props.lang === "zh" ? "zh" : "en";
    const t = translations[lang];
    const lessons = catalogs[lang];
    const tools = useTutorialTools(props);
    const [progress, setProgress] = useState(loadProgress);
    const [dev, setDev] = useState(false);
    const [filter, setFilter] = useState("");
    const [menu, setMenu] = useState(false);
    const [stage, setStage] = useState(0);
    const dialog = useRef(), article = useRef(), search = useRef(), list = useRef(), menuButton = useRef();
    const positions = useRef(new Map());
    const expanded = useRef(new Set());
    const page = lessons.findIndex(l => l.id === progress.current);
    const lesson = lessons[page];
    const current = dev ? "tools" : lesson.id;
    const devLabel = t("开发者工具", "Developer tools");
    const contents = t("教程目录", "Contents");
    const read = progress.read.includes(current);
    const term = filter.trim().toLowerCase();
    const words = term.split(/\s+/);
    const results = !term ? lessons : index
      .filter(item => words.every(word => item.text.includes(word)))
      .sort((a,b) => Number(b.titles.includes(term)) - Number(a.titles.includes(term)))
      .map(item => lessons.find(l => l.id === item.id));
    const groups = [...new Set(results.map(l => l.group))];
    function remember() {
      if (article.current?.clientHeight) positions.current.set(current, article.current.scrollTop);
    }
    function show(id) {
      remember();
      setMenu(false);
      setDev(id === "tools");
      if (id !== "tools") setProgress(prev => ({ ...prev, current: id }));
      requestAnimationFrame(() => article.current?.focus({ preventScroll:true }));
    }
    function close() {
      remember();
      dialog.current?.close();
      props.onClose();
    }
    function toggleRead() {
      const ids = read ? progress.read.filter(id => id !== current) : [...progress.read, current];
      setProgress({ ...progress, read: ids });
    }
    function focusSearch() {
      remember();
      if (menuButton.current.offsetWidth) setMenu(true);
      requestAnimationFrame(() => { search.current?.focus(); search.current?.select(); });
    }
    function keydown(e) {
      if (e.nativeEvent.isComposing) return;
      if ((e.key === "/" && !e.ctrlKey && !e.altKey && !e.metaKey && e.target !== search.current) ||
          ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k")) {
        e.preventDefault();
        focusSearch();
      } else if (e.key === "Escape" && (menu || (filter && e.target === search.current))) {
        e.preventDefault();
        if (filter && e.target === search.current) setFilter("");
        else { setMenu(false); menuButton.current?.focus(); }
      }
    }
    useEffect(() => {
      if (props.open) {
        try { localStorage.setItem(bookmark, JSON.stringify(progress)); } catch {}
      }
    }, [props.open, progress]);
    useLayoutEffect(() => {
      if (!props.open) { setDev(false); setMenu(false); setFilter(""); return; }
      const modal = dialog.current;
      modal.showModal();
      article.current.focus({ preventScroll:true });
      return () => modal.close();
    }, [props.open]);
    useLayoutEffect(() => {
      if (!props.open) return;
      if (!menu) article.current.scrollTop = positions.current.get(current) || 0;
    }, [props.open, current, menu]);
    useLayoutEffect(() => {
      if (!props.open) return;
      if (!term) list.current.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
    }, [props.open, current, menu, term]);
    useLayoutEffect(() => {
      if (term && list.current) list.current.scrollTop = 0;
    }, [term]);
    if (!props.open) return null;

    const title = dev ? devLabel : lesson.title;
    const label = id => id === "tools" ? devLabel : lessons.find(l => l.id === id).title;
    const closeTitle = t("关闭教程", "Close tutorials");
    const clear = t("清空搜索", "Clear search");
    const navItem = item => btn({
      key: item.id, "aria-current": item.id === current ? "page" : undefined,
      onClick: () => show(item.id), className: "tg-nav-item"
    }, icon(item.icon), h("span", null, item.title),
       progress.read.includes(item.id) && h("span", { className: "tg-done", "aria-label": t("已读", "Read") }, icon("Check", 15)));
    const toggleMenu = () => {
      if (menu) { setMenu(false); menuButton.current.focus(); }
      else focusSearch();
    };
    const link = id => btn({ key:id, onClick: () => show(id) },
      icon(id === "tools" ? "Wrench" : lessons.find(l => l.id === id).icon), label(id), icon("ArrowUpRight", 14));
    const pageButton = (delta) => {
      const dest = lessons[page + delta];
      const prev = delta === -1;
      const name = prev ? t("上一节", "Previous") : t("下一节", "Next");
      return btn({ className: prev ? "tg-back" : "tg-next ts-button", disabled: !dest, title: dest?.title,
        onClick: () => show(dest.id) }, prev && icon("ChevronLeft", 16), name, !prev && icon("ChevronRight", 16));
    };
    return h("dialog", { className:"bb-guide", ref:dialog, lang:lang === "zh" ? "zh-CN" : "en",
      "aria-labelledby":"bb-help-title", onKeyDown:keydown,
      onCancel:e => { e.preventDefault(); close(); },
      onClick:e => { if (e.target === e.currentTarget) close(); }
    }, h("div", { className:"tg-layout", "data-menu": menu },
      h("header", { className:"tg-header" },
        h("div", { className:"tg-brand" }, icon("BookOpen", 22), h("h2", {id:"bb-help-title"}, t("使用教程", "Tutorials")), h("span", null, "Flash-18")),
        btn({ className:"tg-menu", ref:menuButton, "aria-expanded":menu, onClick:toggleMenu },
          icon(menu ? "ChevronLeft" : "List", 18), menu ? t("返回正文", "Back") : contents),
        h("div", { className:"tg-track" }, h("span", null, t("已读", "Read"), " ", progress.read.length, " / ", lessons.length),
          h("progress", { max:lessons.length, value:progress.read.length, "aria-label":t("阅读进度","Reading progress") })),
        btn({className:"tg-close", "aria-label":closeTitle, title:closeTitle, onClick:close}, h("kbd", null, "Esc"), icon("X", 22))
      ),
      h("nav", { className:"tg-nav", "aria-label":contents },
        h("div", { className:"tg-search" }, icon("Search", 16),
          h("input", { ref:search, placeholder:t("搜索教程或问题","Search tutorials"), value:filter, "aria-label":t("搜索教程","Search tutorials"),
            onChange:e => setFilter(e.target.value), autoComplete:"off",
            onKeyDown:e => { if (e.key === "Enter" && !e.nativeEvent.isComposing && results.length) show(results[0].id); } }),
          filter ? btn({ "aria-label":clear, onClick:() => { setFilter(""); search.current.focus(); } }, icon("X", 15)) : h("kbd", null, "/")),
        h("div", { ref:list, className:"tg-list" },
          term && h("p", {role:"status"}, t("找到 " + results.length + " 节", results.length + " results")),
          !results.length && h("div", { className:"tg-empty" }, t("试试「预检」或「查账」", "Try “preflight” or “ledger”"), btn({onClick:()=>setFilter("")},clear)),
          term ? results.map(navItem) : groups.map(group => h("section", { key:group }, h("h3", null, group), results.filter(l => l.group === group).map(navItem)))),
        h("div", { className:"tg-tools" }, navItem({ id:"tools", title:devLabel, icon:"Wrench" }))
      ),
      h("article", { ref: article, className:"tg-reader", tabIndex:-1, "aria-labelledby":"bb-help-topic" },
        h("div", { key:current, className:"tg-content" },
          h("div", {className:"tg-path"}, dev ? t("高级","Advanced") : lesson.group, !dev && h(React.Fragment, null, icon("ChevronRight", 14),
            t("第 " + (page+1) + " 节", "Lesson " + (page+1)))),
          h("h3", { id:"bb-help-topic", "aria-live":"polite" }, title),
          dev ? tools : h(React.Fragment, null,
            h("p", { className:"tg-intro" }, lesson.intro),
            current === "practice" ? h(Practice, { t, stage, advance:setStage }) : h(Lesson, { t, lesson, expanded:expanded.current }),
            lesson.links && h("section", { className:"tg-related" },
              h("h4", null, current === "practice" ? t("查看实操步骤", "Go to a walkthrough") : t("相关教程", "Related lessons")),
              h("div", null, lesson.links.map(link))))
        )
      ),
      h("footer", { className:"tg-footer" },
        dev ? btn({className:"tg-back",onClick:()=>show(lesson.id)},icon("ChevronLeft",16),t("返回教程", "Back to guide")) :
          h(React.Fragment,null,
            pageButton(-1),
            btn({className:"tg-mark", "aria-pressed":read, onClick:toggleRead},
              icon(read ? "CircleCheck" : "Circle", 16), read ? t("已读","Read") : t("标为已读","Mark as read")),
            page+1 < lessons.length ? pageButton(1) : btn({className:"tg-next",onClick:close}, closeTitle))
      )
    ));
  };
}
