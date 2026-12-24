import test from 'node:test'
import assert from 'node:assert/strict'
import { once } from '../apps/ops_console/frontend_src/src/lib/catalog.ts'
test("coalesce only in-flight work and recover after failure",async()=>{
  let n=0
  const load=once(async()=>++n)
  assert.deepEqual(await Promise.all([load(),load()]),[1,1])
  assert.equal(await load(),2)
  let tries=0
  const retry=once(async()=>{if(++tries===1)throw Error("offline");return 3})
  await assert.rejects(retry())
  assert.equal(await retry(),3)
})
