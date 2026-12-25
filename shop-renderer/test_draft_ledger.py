"""Offline restart and duplicate-delivery tests; no provider API calls."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from draft_ledger import (DraftLedger, LedgerError, DraftObservation,
                          LookupUnavailable, simulate_draft_once)

REF = "sc-" + "1"*24
OTHER = "sc-" + "2"*24
PLAN = "a"*64
CHANGED = "b"*64


class DraftLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ledger = DraftLedger(self.root)

    def test_claim_requires_verified_absence(self):
        self.ledger.enqueue(REF,PLAN)
        with self.assertRaises(LedgerError):
            self.ledger.claim_creation(REF,PLAN)
        self.assertEqual(self.ledger.get(REF,PLAN).state,"queued")

    def test_duplicate_enqueue_and_restart_claim_once(self):
        self.assertEqual(self.ledger.enqueue(REF,PLAN).state,"queued")
        self.assertTrue(self.ledger.claim_creation(REF,PLAN,authoritative_absence=True))
        restarted=DraftLedger(self.root)
        self.assertEqual(restarted.enqueue(REF,PLAN).state,"create_started")
        self.assertFalse(restarted.claim_creation(REF,PLAN,authoritative_absence=True))

    def test_concurrent_workers_only_one_claim(self):
        self.ledger.enqueue(REF,PLAN)
        with ThreadPoolExecutor(max_workers=8) as pool:
            claims=list(pool.map(lambda _: DraftLedger(self.root).claim_creation(
                REF,PLAN,authoritative_absence=True),range(16)))
        self.assertEqual(sum(claims),1)

    def test_timeout_after_remote_write_then_reconcile(self):
        self.ledger.enqueue(REF,PLAN)
        self.assertTrue(self.ledger.claim_creation(REF,PLAN,authoritative_absence=True))
        # A timed-out POST might have written successfully at the provider.
        restarted=DraftLedger(self.root)
        self.assertEqual(restarted.reconcile_missing(REF,PLAN).state,"reconcile_required")
        self.assertFalse(restarted.claim_creation(REF,PLAN,authoritative_absence=True))
        row=restarted.reconcile_found(REF,PLAN,provider_id=123,observed_reference=REF,
                                      status="draft",verified_plan_match=True)
        self.assertEqual((row.state,row.provider_id),("draft_verified",123))
        self.assertFalse(restarted.claim_creation(REF,PLAN,authoritative_absence=True))

    def test_crash_before_remote_write_still_never_recreates(self):
        self.ledger.enqueue(REF,PLAN)
        self.ledger.claim_creation(REF,PLAN,authoritative_absence=True)
        for _ in range(3):
            restarted=DraftLedger(self.root)
            self.assertEqual(restarted.reconcile_missing(REF,PLAN).state,"reconcile_required")
            self.assertFalse(restarted.claim_creation(REF,PLAN,authoritative_absence=True))

    def test_existing_matching_draft_no_create(self):
        self.ledger.enqueue(REF,PLAN)
        row=self.ledger.reconcile_found(REF,PLAN,provider_id=123,observed_reference=REF,
                                        status="draft",verified_plan_match=True)
        self.assertEqual(row.state,"draft_verified")
        self.assertFalse(self.ledger.claim_creation(REF,PLAN,authoritative_absence=True))

    def test_changed_plan_does_not_overwrite(self):
        self.ledger.enqueue(REF,PLAN)
        with self.assertRaises(LedgerError):
            self.ledger.enqueue(REF,CHANGED)
        with self.assertRaises(LedgerError):
            self.ledger.claim_creation(REF,CHANGED,authoritative_absence=True)
        self.assertEqual(self.ledger.get(REF,PLAN).state,"queued")

    def test_wrong_reference_status_or_payload_go_to_review(self):
        for i,patch in enumerate(({"observed_reference":OTHER},{"status":"pending"},
                {"verified_plan_match":False},{"provider_id":True},{"provider_id":0})):
            ref="sc-"+str(i+3)*24
            self.ledger.enqueue(ref,PLAN)
            args=dict(provider_id=123,observed_reference=ref,status="draft",verified_plan_match=True)
            args.update(patch)
            self.assertEqual(self.ledger.reconcile_found(ref,PLAN,**args).state,"review_required")
            self.assertEqual(self.ledger.reconcile_found(ref,PLAN,provider_id=123,observed_reference=ref,
                         status="draft",verified_plan_match=True).state,"review_required")
            self.assertFalse(self.ledger.claim_creation(ref,PLAN,authoritative_absence=True))

    def test_provider_id_cannot_be_bound_to_two_orders(self):
        for reference in (REF,OTHER):
            self.ledger.enqueue(reference,PLAN)
        self.assertEqual(self.ledger.reconcile_found(REF,PLAN,provider_id=123,observed_reference=REF,
                          status="draft",verified_plan_match=True).state,"draft_verified")
        self.assertEqual(self.ledger.reconcile_found(OTHER,PLAN,provider_id=123,observed_reference=OTHER,
                          status="draft",verified_plan_match=True).state,"review_required")

    def test_known_draft_disappears_or_changes(self):
        self.ledger.enqueue(REF,PLAN)
        self.ledger.reconcile_found(REF,PLAN,provider_id=123,observed_reference=REF,
                                    status="draft",verified_plan_match=True)
        self.assertEqual(self.ledger.reconcile_missing(REF,PLAN).state,"review_required")
        self.assertFalse(self.ledger.claim_creation(REF,PLAN,authoritative_absence=True))

    def test_complete_offline_workflow_idempotent(self):
        calls=[]
        provider={}
        def create(ref):
            calls.append(ref)
            provider[ref]=DraftObservation(ref,123,"draft",True)
        for _ in range(3):
            record=simulate_draft_once(DraftLedger(self.root),reference=REF,fingerprint=PLAN,
                       approved=True,lookup=provider.get,create_unconfirmed=create)
            self.assertEqual(record.state,"draft_verified")
        self.assertEqual(calls,[REF])

    def test_offline_timeout_after_write(self):
        calls=[]
        provider={}
        def create(ref):
            calls.append(ref)
            provider[ref]=DraftObservation(ref,123,"draft",True)
            raise TimeoutError()
        row=simulate_draft_once(self.ledger,reference=REF,fingerprint=PLAN,approved=True,
                        lookup=provider.get,create_unconfirmed=create)
        self.assertEqual(row.state,"draft_verified")
        simulate_draft_once(DraftLedger(self.root),reference=REF,fingerprint=PLAN,
                     approved=True,lookup=provider.get,create_unconfirmed=create)
        self.assertEqual(calls,[REF])

    def test_offline_lookup_unavailable_no_create(self):
        def lookup(_):
            raise LookupUnavailable()
        calls=[]
        row=simulate_draft_once(self.ledger,reference=REF,fingerprint=PLAN,approved=True,
                        lookup=lookup,create_unconfirmed=calls.append)
        self.assertEqual(row.state,"queued")
        self.assertEqual(calls,[])
        with self.assertRaises(LedgerError):
            simulate_draft_once(self.ledger,reference=OTHER,fingerprint=PLAN,approved=False,
                    lookup=lambda r: None,create_unconfirmed=calls.append)
        self.assertEqual(calls,[])

    def test_offline_timeout_without_visible_draft_never_recreates(self):
        calls=[]
        def create(ref):
            calls.append(ref)
            raise TimeoutError()
        for _ in range(3):
            row=simulate_draft_once(DraftLedger(self.root),reference=REF,fingerprint=PLAN,
                   approved=True,lookup=lambda r: None,create_unconfirmed=create)
            self.assertEqual(row.state,"reconcile_required")
        self.assertEqual(calls,[REF])

    def test_private_storage_required(self):
        self.assertEqual(self.ledger.path.stat().st_mode & 0o777,0o600)
        directory=self.root/"public"
        directory.mkdir(mode=0o755)
        with self.assertRaises(LedgerError):
            DraftLedger(directory)
        with self.assertRaises(LedgerError):
            self.ledger.enqueue("not-valid",PLAN)


if __name__ == "__main__":
    unittest.main()
