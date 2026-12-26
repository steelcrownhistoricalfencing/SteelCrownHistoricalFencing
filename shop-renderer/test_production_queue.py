from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace as NS

from draft_ledger import DraftLedger
from production_queue import ProductionQueue, LEASE_SECONDS, MAX_ATTEMPTS
from production_preflight import ProductionHold

SID="cs_live_syntheticqueueid"

class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=DraftLedger(Path(tmp.name))
        self.now=100000
        self.calls=[]
        self.reader=NS(webhook_session=lambda raw,sig: SID if sig=="valid" else self.refuse())
        self.worker=NS(process=lambda sid:self.process(sid))
        self.result="submitted_verified"
    def refuse(self):
        raise ProductionHold()
    def process(self,sid):
        self.calls.append(sid)
        return self.result
    def queue(self):
        return ProductionQueue(self.db,self.reader,self.worker,clock=lambda:self.now)
    def test_verified_event_only_and_replay_across_restart(self):
        q=self.queue()
        with self.assertRaises(ProductionHold): q.ingest(b"bad","invalid")
        self.assertEqual(q.status_counts(),{})
        q.ingest(b"valid","valid")
        q.ingest(b"duplicate","valid")
        self.assertEqual(q.status_counts(),{"queued":1})
        self.assertTrue(self.queue().run_one())
        q.ingest(b"duplicate","valid")
        self.assertFalse(self.queue().run_one())
        self.assertEqual(q.status_counts(),{"submitted_verified":1})
        self.assertEqual(self.calls,[SID])
    def test_crash_expired_lease_reclaims_and_stale_owner_cannot_regress(self):
        q=self.queue()
        q.ingest(b"valid","valid")
        old=q.claim()
        self.assertIsNone(self.queue().claim())
        self.now+=LEASE_SECONDS+1
        self.assertTrue(self.queue().run_one())
        q.finish(old,"queued")
        self.assertEqual(q.status_counts(),{"submitted_verified":1})
    def test_failed_retries_are_bounded(self):
        q=self.queue()
        q.ingest(b"valid","valid")
        self.result="unexpected"
        for i in range(MAX_ATTEMPTS):
            self.assertTrue(q.run_one())
            self.assertFalse(q.run_one())
            self.now+=7200
        self.assertEqual(q.status_counts(),{"review_required":1})
    def test_needs_manual_reconciliation_does_not_retry(self):
        q=self.queue()
        q.ingest(b"valid","valid")
        self.result="reconcile_required"
        q.run_one()
        self.now+=7200
        self.assertFalse(q.run_one())
        self.assertEqual(q.status_counts(),{"reconcile_required":1})
