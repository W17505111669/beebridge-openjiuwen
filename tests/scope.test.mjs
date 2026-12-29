import test from 'node:test'
import assert from 'node:assert/strict'
import { sameTarget } from '../apps/ops_console/frontend_src/src/lib/eventScope.ts'
test("reject stale and unscoped events",()=>{
  assert.equal(sameTarget("web","A",{app_type:"web",profile_id:"A"}),true)
  for (const e of [{},{app_type:"web",profile_id:"B"},{app_type:"desktop",profile_id:"A"}])
    assert.equal(sameTarget("web","A",e),false)
})
