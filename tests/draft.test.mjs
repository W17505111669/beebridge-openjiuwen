import test from 'node:test'
import assert from 'node:assert/strict'
import { mergeDraft, compatibleDraft } from '../apps/ops_console/frontend_src/src/lib/draft.ts'
test("drop only fields whose types or multiplicity changed", () => {
  const prior = [{key:"a", field_type:"password"}, {key:"b", field_type:"file",multiple:true}, {key:"c", field_type:"text"}]
  const next = [{key:"a", field_type:"text"}, {key:"b", field_type:"file"}, prior[2]]
  assert.deepEqual(compatibleDraft({a:"secret",b:"file",c:"keep"}, next, prior), {c:"keep"})
})
test("refresh keeps typed and deliberately empty values", () => {
  const next = mergeDraft({product:"草稿",amount:"",old:"去除"},
    [{key:"product"},{key:"amount",default_value:"100"},{key:"city",default_value:"杭州"}])
  assert.deepEqual(next,{product:"草稿",amount:"",city:"杭州"})
})
