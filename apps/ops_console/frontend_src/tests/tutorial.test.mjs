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

const target = "legacy-expense-portal";
const status = {
  expense_portal: {available: true, auto_startable: true, url: "http://127.0.0.1:8104"},
  dolibarr: {available: false, requires_docker: true, url: "http://127.0.0.1:8080"},
};
const callbacks = {onJumpToWorkspace: assert.fail, onLocalScreenshots: assert.fail};
function browserDialogs(t, dialogs) {
  globalThis.window = dialogs;
  t.after(() => { delete globalThis.window; });
}

test("cancelled checks, starts, runs, fault changes and resets make no requests", async t => {
  const { executeTutorialTool } = await server.ssrLoadModule("/src/components/TutorialTools.tsx");
  t.mock.method(globalThis, "fetch", assert.fail);
  browserDialogs(t, {confirm: () => false, prompt: () => "no"});
  for (const action of ["check", "start", "A", "B", "C", "apply", "clear", "reset"]) {
    const result = await executeTutorialTool({action, lang: "zh", target, status, faults: ["F01"]}, callbacks);
    assert.equal(result, undefined);
  }
});

test("runs need a checked, available target and use the selected profile and returned evidence", async t => {
  const { executeTutorialTool } = await server.ssrLoadModule("/src/components/TutorialTools.tsx");
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push([url, init.method]);
    return Response.json({status: "HOLD", idempotency_key: "EXP-B-123", screenshot_b64: "snap"});
  });
  browserDialogs(t, {confirm: () => true});
  const base = {action: "B", lang: "en", target, faults: []};
  await assert.rejects(executeTutorialTool(base, callbacks));
  await assert.rejects(executeTutorialTool({...base, status, target: "dolibarr-erp-sync"}, callbacks));
  assert.deepEqual(calls, []);
  const result = await executeTutorialTool({...base, status}, {
    onJumpToWorkspace: (...args) => calls.push(args),
    onLocalScreenshots: (...args) => calls.push(args),
  });
  assert.deepEqual(calls, [
    ["web", target], ["/api/scenarios/B?profile_id=legacy-expense-portal", "POST"], [target, "snap", undefined],
  ]);
  assert.match(result.message, /HOLD/);
  assert.match(result.message, /EXP-B-123/);
});

test("reset requires typed confirmation and reports a partial cleanup", async t => {
  const { executeTutorialTool } = await server.ssrLoadModule("/src/components/TutorialTools.tsx");
  const fetch = t.mock.method(globalThis, "fetch", async () =>
    Response.json({status: "partial_reset", warnings: ["expense_cleanup_skipped"]}));
  let answer = "wrong";
  browserDialogs(t, {confirm: () => true, prompt: () => answer});
  const request = {action: "reset", lang: "en", target, status, faults: []};
  assert.equal(await executeTutorialTool(request, callbacks), undefined);
  assert.equal(fetch.mock.callCount(), 0);
  answer = "RESET";
  const result = await executeTutorialTool(request, callbacks);
  assert.equal(fetch.mock.callCount(), 1);
  assert.equal(fetch.mock.calls[0].arguments[0], "/api/demo/reset");
  assert.equal(result.warning, true);
  assert.match(result.message, /expense_cleanup_skipped/);
});
