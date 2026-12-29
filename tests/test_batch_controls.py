"""Frozen approval projections and optimistic controls on a private SQLite file."""
import atexit
import logging
import os
from pathlib import Path
import sys
import tempfile
import unittest

if __name__ == "__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    _temp=tempfile.TemporaryDirectory(prefix='bb-queue-')
    atexit.register(logging.shutdown)
    os.environ.update(BEEBRIDGE_LOCAL_ONLY='true',HF_HUB_OFFLINE='1',JIUWENSWARM_DATA_DIR=_temp.name)

from packages.swarm_agents import order_batch as batch
from packages.openjiuwen_legacy_mcp import operation_store as store


class BatchControls(unittest.TestCase):
    def setUp(self):
        home=tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.db=Path(home.name)/'test.db'
        self.service=batch.OrderBatchService(self.db,checkpoint=None,ledger=None,
            threshold=lambda:50000,resolve=lambda _:None,export=None)
        self.service._initialize()
        self.key=batch._json(('test','qa','CREATE','000007'))
        with store.transaction(self.db) as con:
            con.execute('INSERT INTO order_previews VALUES(?,?)',('qa',batch._json({'rows':[{}]})))
            con.execute("""INSERT INTO batches(batch_id,preview_id,revision,target,plan_version,state,account,skill)
                         VALUES('b','qa',0,'qa','v1','RUNNING','isolated','v1')""")
            detail=batch._json(dict(run_id="r1",interrupt_id="i1",action_id="",verified_at="",erp_id="",evidence_ref=""))
            con.execute("""INSERT INTO batch_rows(batch_id,source_row,operation_key,first_row,state,reason_code,
                            receipt_ref,updated_at,detail) VALUES('b',2,?,2,'NOT_STARTED','','','',?)""",(self.key,detail))
            batch._queue(con,'b','RUNNING')

    def test_pause_accepts_progress_only(self):
        with store.transaction(self.db) as con:
            batch._event(con,'b','CHECK',source=2)
            batch._transition(con,'b',2,'RESERVED')
        self.assertEqual(self.service.control('b',1,'pause')['state'],'PAUSED')

    def test_cancel_accepts_progress_only(self):
        with store.transaction(self.db) as con:
            batch._transition(con,'b',2,'READY')
        result=self.service.control('b',1,'cancel')
        self.assertEqual(result['state'],'CANCELLED')
        self.assertEqual(result['rows'][0]['state'],'CANCELLED')

    def test_old_controls_cannot_cross_pause_and_resume(self):
        with store.transaction(self.db) as con:
            batch._queue(con,'b','PAUSED')
            batch._queue(con,'b','RUNNING')
        for op in ('pause','cancel','resume'):
            with self.subTest(op=op), self.assertRaises(batch.Conflict):
                self.service.control('b',1,op)

    def test_guarded_approval_is_not_pending_on_reload(self):
        with store.transaction(self.db) as con:
            batch._transition(con,'b',2,'PENDING_APPROVAL')
            batch._queue(con,'b','FROZEN')
            con.execute("INSERT INTO operation_decisions VALUES(?,?,?,?)",('i1','r1',self.key,'APPROVED'))
        data=self.service.get('b')
        self.assertEqual(data['state'],'FROZEN')
        self.assertEqual(data['rows'][0]['business_state'],'APPROVED_WAITING')
        self.assertEqual(data['counts'],{'APPROVED_WAITING':1})
        # An approval is not execution permission. A worker still needs to claim it.
        self.assertEqual(data['rows'][0]['state'],'PENDING_APPROVAL')
        self.assertNotIn('pause',data['allowed_actions'])

    def test_wrong_receipt_does_not_hide_real_approval(self):
        with store.transaction(self.db) as con:
            batch._transition(con,'b',2,'PENDING_APPROVAL')
            con.execute("INSERT INTO operation_decisions VALUES(?,?,?,?)",('i1','another',self.key,'APPROVED'))
        self.assertEqual(self.service.get('b')['counts'],{'PENDING_APPROVAL':1})


if __name__=='__main__':
    unittest.main()
