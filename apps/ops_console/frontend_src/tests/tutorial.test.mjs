import { after, test } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const server = await createServer({
  root: fileURLToPath(new URL("../", import.meta.url)), configFile: false,
  server: { middlewareMode: true, hmr: false, watch: null }, optimizeDeps: { noDiscovery: true },
});
after(() => server.close());
const { TutorialDrawer } = await server.ssrLoadModule("/src/components/TutorialDrawer.tsx");

test("opening Help shows a bilingual lesson navigator, separate from sandbox actions", () => {
  for (const lang of ["zh", "en"]) {
    const markup = open => renderToStaticMarkup(createElement(TutorialDrawer, {lang, open, activeFaults: []}));
    assert.equal(markup(false), "");
    const html = markup(true);
    assert.match(html, /<dialog /);
    assert.match(html, /<nav [^>]*aria-label=/);
    assert.match(html, /FormLab Pro/);
    assert.match(html, lang === "zh" ? /开发者工具/ : /Developer tools/);
    assert.doesNotMatch(html, /type="checkbox"|\/api\/|legacy-expense-portal|dolibarr-erp-sync/);
  }
});

test("unavailable tutorial actions and cancelled changes cannot make requests", async t => {
  const { executeTutorialTool } = await server.ssrLoadModule("/src/components/TutorialTools.tsx");
  t.mock.method(globalThis, "fetch", assert.fail);
  globalThis.window = {confirm: () => true};
  t.after(() => { delete globalThis.window; });
  for (const action of ["reset", "start", "check", "A", "B", "C"]) {
    assert.equal(await executeTutorialTool({action,lang:"en",faults:[]}), undefined);
  }
  window.confirm = () => false;
  for (const action of ["apply","clear"]) {
    assert.equal(await executeTutorialTool({action,lang:"zh",faults:["F01"]}), undefined);
  }
});

test("only explicitly confirmed changes reach the fault API", async t => {
  const {executeTutorialTool} = await server.ssrLoadModule("/src/components/TutorialTools.tsx");
  const calls = [];
  t.mock.method(globalThis,"fetch",async (url,req) => {
    calls.push([url,req.method]);
    return Response.json({active_faults: url.endsWith("/set") ? ["F01"] : []});
  });
  globalThis.window = {confirm: () => true};
  t.after(() => { delete globalThis.window; });
  for (const action of ["apply","clear"]) {
    const res=await executeTutorialTool({action,lang:"en",faults:["F01"]});
    assert.deepEqual(res.faults,action==="apply"?["F01"]:[]);
  }
  assert.deepEqual(calls,[["/api/chaos/set","POST"],["/api/chaos/reset","POST"]]);
});

test("both lesson catalogs have working links, icons and an Excel workflow", async () => {
  const {guideLessons} = await import("../src/flash/tutorial-lessons.js");
  const icons = await server.ssrLoadModule("/src/flash/icons.ts");
  const zh = guideLessons("zh");
  const ids = zh.map(x=>x.id);
  assert.equal(ids.length,new Set(ids).size);
  assert.deepEqual(guideLessons("en").map(x=>x.id),ids);
  assert.ok(ids.includes("desktop-excel"));
  for (const lesson of zh) {
    assert.ok(icons[lesson.icon], lesson.icon);
    for(const link of lesson.links || []) assert.ok(link==="tools" || ids.includes(link),link);
  }
});
