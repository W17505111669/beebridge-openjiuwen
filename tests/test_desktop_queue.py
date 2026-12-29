import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from packages.swarm_agents.desktop_batch import Queue, Conflict

class QueueTest(unittest.TestCase):
    def setUp(self):
        self.d=tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.q=Queue(Path(self.d.name))

    def new(self,sig="A",ref="001"):
        return self.q.create({"profile":"App","name":"Alpha","mode":"receipt","threshold":50000,
                              "window":[40,25,"T"],"mapping":{"Ref":"ID"}},
                             [{"state":"READY","row":2,"ref":ref,"params":{"Ref":ref},
                               "amount":"","note":"","signature":sig}])

    def test_no_writes_on_preview_and_single_start(self):
        batch=self.new()
        self.assertEqual(batch["state"],"PREVIEW")
        self.assertEqual(self.new()["rows"][0]["state"],"READY")
        self.q.control(batch["id"],1,"start")
        with self.assertRaises(Conflict):
            self.q.control(batch["id"],1,"start")
        row=self.q.take(batch["id"])
        self.assertEqual(row["ref"],"001")
        self.q.complete(batch["id"],2,"RECEIPT","test",run="receipt-1")
        self.assertEqual(self.new()["rows"][0]["state"],"REUSED")
        self.assertEqual(self.new("B")["rows"][0]["state"],"CONFLICT")

    def test_two_previews_must_recheck_prior_dispatch(self):
        a=self.new()
        b=self.new()
        self.q.control(a["id"],1,"start")
        self.q.take(a["id"])
        self.q.complete(a["id"],2,"UNCERTAIN","no receipt")
        self.q.control(b["id"],1,"start")
        self.assertIsNone(self.q.take(b["id"]))
        self.assertEqual(self.q.get(b["id"])["rows"][0]["state"],"HELD")
        with self.assertRaises(Conflict):
            self.q.control(a["id"],self.q.get(a["id"])["revision"],"resume")

    def test_pause_and_cancel_preserve_history(self):
        batch=self.new()
        k=batch["id"]
        self.q.control(k,1,"start")
        self.q.control(k,2,"pause")
        self.assertIsNone(self.q.take(k))
        previous=self.q.get(k)
        self.q.control(k,previous["revision"],"cancel")
        self.assertEqual(self.q.get(k)["rows"][0]["state"],"CANCELLED")

    def test_old_cancel_cannot_cross_pause_and_restart(self):
        k=self.new()["id"]
        self.q.control(k,1,"start")
        self.q.control(k,2,"pause")
        self.q.take(k)
        self.q.control(k,self.q.get(k)["revision"],"resume")
        with self.assertRaises(Conflict):
            self.q.control(k,2,"cancel")

    def test_crash_recovers_without_retrying_dispatched_row(self):
        k=self.new()["id"]
        self.q.control(k,1,"start")
        self.q.take(k)
        restarted=Queue(Path(self.d.name))
        restarted.recover(k)
        self.assertEqual(restarted.get(k)["state"],"STOPPED")
        self.assertEqual(self.new()["rows"][0]["state"],"HELD")

    def test_workbench_summary_and_search_follow_the_actual_job(self):
        draft=self.new(ref="000009")
        self.assertEqual(self.q.recent(),[])
        self.assertEqual(self.q.search("000009"),[])
        k=draft["id"]
        self.q.control(k,1,"start")
        self.q.take(k)
        self.q.complete(k,2,"PENDING","review",run="r1",interrupt="INT-T")
        card,=self.q.recent()
        self.assertEqual((card["id"],card["state"],card["counts"],card["interrupt"]),
                         (k,"WAITING",{"PENDING":1},"INT-T"))
        self.q.complete(k,2,"RECEIPT","receipt only",approved=True)
        self.assertEqual(self.q.recent()[0]["counts"],{"RECEIPT":1})
        found,=self.q.search("000009")
        self.assertEqual((found["id"],found["ref"],found["row"],found["state"]),(k,"000009",2,"RECEIPT"))
        self.assertNotIn("params",found)
        self.assertFalse(self.q.search("%"))

if __name__=="__main__":
    unittest.main()
