import test from 'node:test'
import assert from 'node:assert/strict'
import { runLabel } from '../apps/ops_console/frontend_src/src/lib/runLabel.ts'
test("show user-facing order number first",()=>{
  assert.equal(runLabel({idempotency_key:"UI-REJECT-002",run_id:"swarm_2980b3fe"}),"UI-REJECT-002")
  assert.equal(runLabel({run_id:"r"}),"r")
  assert.equal(runLabel({}),"—")
})
