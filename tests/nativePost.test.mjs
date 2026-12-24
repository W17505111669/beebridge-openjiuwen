import {test} from "node:test";
import assert from "node:assert/strict";
import * as draft from "../apps/ops_console/frontend_src/src/lib/draft.ts";

const form = {base_url: "https://form.invalid", entry_path: "/entry",
  write_endpoint_paths: ["/entry"], native_post_defaults: {fixed: "hidden:private-digest", limit: "range:private-digest"}};

test("confirm the destination and field names without displaying values or digests", () => {
  for (const lang of ["zh", "en"]) {
    assert.equal(typeof draft.nativePostNotice, "function");
    assert.equal(draft.nativePostNotice({ ...form, native_post_defaults: {} }, lang), "");
    const text = draft.nativePostNotice(form, lang);
    assert.ok(text.includes("https://form.invalid/entry") && text.includes("fixed") && text.includes("limit"));
    assert.ok(!text.includes("private-digest"));
  }
});

test("refresh must not silently replace a different write endpoint or move the form", () => {
  assert.equal(typeof draft.canRefreshNativePost, "function");
  assert.ok(draft.canRefreshNativePost(form, form));
  assert.ok(!draft.canRefreshNativePost({...form, write_endpoint_paths:["/save"]}, form));
  assert.ok(!draft.canRefreshNativePost(form, {...form, base_url:"https://other.invalid"}));
  assert.ok(!draft.canRefreshNativePost(form, {...form, entry_path:"/entry?revision=2"}));
  assert.ok(!draft.canRefreshNativePost(form, {...form, write_endpoint_paths:["/save"]}));
  assert.ok(!draft.canRefreshNativePost(form, {...form, native_post_defaults:undefined}));
});
