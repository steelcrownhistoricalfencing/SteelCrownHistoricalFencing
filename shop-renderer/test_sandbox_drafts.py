"""Local receipt and owner-review integration tests; no external order writes."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from checkout import Checkout, CheckoutError
from draft_ledger import LedgerError
from owner_review import OwnerReview, verified_state
from sandbox_drafts import SandboxDrafts
from test_owner_review import (
    ReviewStripe, HatRenderer, OWNER, SID, JID, KEY, signed_review_event
)

REF = "sc-" + "f"*24
PLAN = "a"*64


class DurableSandboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"sandbox-orders"
        self.drafts = SandboxDrafts(self.path)

    def count(self):
        with sqlite3.connect(self.drafts.ledger.path) as db:
            return db.execute("SELECT count(*) FROM sandbox_receipts").fetchone()[0]

    def test_duplicate_and_restart_create_one_local_receipt(self):
        row = self.drafts.process(REF,PLAN)
        self.assertEqual(row.state,"draft_verified")
        for _ in range(3):
            reopened = SandboxDrafts(self.path)
            self.assertEqual(reopened.process(REF,PLAN),row)
            self.assertTrue(reopened.verified(REF,PLAN))
        self.assertEqual(self.count(),1)
        self.assertEqual(self.path.stat().st_mode & 0o777,0o700)
        self.assertEqual(self.drafts.ledger.path.stat().st_mode & 0o777,0o600)
        with self.assertRaises(LedgerError):
            self.drafts.process(REF,"b"*64)
        self.assertEqual(self.count(),1)

    def test_crash_after_receipt_reconciles_without_duplicate(self):
        self.drafts.ledger.enqueue(REF,PLAN)
        self.drafts.ledger.claim_creation(REF,PLAN,authoritative_absence=True)
        self.drafts.create_simulated_receipt(REF,PLAN)
        self.assertEqual(SandboxDrafts(self.path).process(REF,PLAN).state,"draft_verified")
        self.assertEqual(self.count(),1)

    def test_crash_before_receipt_is_never_recreated(self):
        self.drafts.ledger.enqueue(REF,PLAN)
        self.drafts.ledger.claim_creation(REF,PLAN,authoritative_absence=True)
        for _ in range(3):
            self.assertEqual(SandboxDrafts(self.path).process(REF,PLAN).state,"reconcile_required")
        self.assertEqual(self.count(),0)

    def test_unmounted_storage_never_falls_back(self):
        with self.assertRaises(OSError):
            SandboxDrafts.open_mounted(self.path)

    def test_paid_order_connects_to_durable_receipt_and_replay_is_safe(self):
        stripe,renderer = ReviewStripe(),HatRenderer()
        checkout = Checkout(renderer,stripe,shipping_form=True)
        owner = OwnerReview(checkout,renderer,OWNER,sandbox_drafts=self.drafts)
        checkout.automatic_review = owner.auto_process
        checkout.webhook(*signed_review_event())
        meta = stripe.sessions[SID]["metadata"]
        self.assertEqual(meta["sc_review_state"],"auto_ready")
        self.assertEqual(meta["sc_review_ledger"],"simulated_v2")
        self.assertTrue(self.drafts.confirmation_verified(meta["sc_draft_ref"],meta["sc_review_hash"]))
        self.assertTrue(self.drafts.verified(meta["sc_draft_ref"],meta["sc_review_hash"]))
        self.assertEqual(self.count(),1)
        reopened = OwnerReview(checkout,renderer,OWNER,sandbox_drafts=SandboxDrafts(self.path))
        checkout.automatic_review = reopened.auto_process
        checkout.webhook(*signed_review_event())
        self.assertEqual(self.count(),1)
        self.assertEqual(len(stripe.writes),1)
        self.assertEqual(reopened.durable_status(stripe.sessions[SID],"auto_ready"),"verified")
        self.assertIn("Local sandbox draft verified",reopened.page("chris"))
        self.assertEqual([call[:2] for call in renderer.calls],
                          [("GET","/store/products/@6b2967b4a1dbf2"),("POST","/orders/estimate-costs")])
        # A personalized mixed order must never enter the ledger.
        checkout.webhook(*signed_review_event(JID))
        self.assertEqual(verified_state(stripe.sessions[JID],KEY),"blocked")
        self.assertEqual(self.count(),1)

    def test_storage_failure_is_retryable_and_never_marks_ready(self):
        stripe,renderer = ReviewStripe(),HatRenderer()
        checkout = Checkout(renderer,stripe,shipping_form=True)
        owner = OwnerReview(checkout,renderer,{**OWNER,"SHOP_SANDBOX_LEDGER_DIR":str(self.path)})
        checkout.automatic_review = owner.auto_process
        with self.assertRaises(CheckoutError):
            checkout.webhook(*signed_review_event())
        self.assertEqual(stripe.sessions[SID]["metadata"]["sc_review_auto_error"],"storage")
        self.assertEqual(verified_state(stripe.sessions[SID],KEY),"auto_error")
        self.assertEqual(self.count(),0)
        owner.sandbox_drafts = self.drafts
        checkout.webhook(*signed_review_event())
        self.assertEqual(verified_state(stripe.sessions[SID],KEY),"auto_ready")
        self.assertEqual(self.count(),1)

    def test_ambiguous_claim_stays_in_review_and_owner_hold_not_overridden(self):
        stripe,renderer = ReviewStripe(),HatRenderer()
        checkout = Checkout(renderer,stripe,shipping_form=True)
        owner = OwnerReview(checkout,renderer,OWNER,sandbox_drafts=self.drafts)
        checkout.automatic_review = owner.auto_process
        ref = stripe.sessions[SID]["metadata"]["sc_draft_ref"]
        fp = owner.plan_hash(stripe.sessions[SID])
        self.drafts.ledger.enqueue(ref,fp)
        self.drafts.ledger.claim_creation(ref,fp,authoritative_absence=True)
        checkout.webhook(*signed_review_event())
        self.assertEqual(stripe.sessions[SID]["metadata"]["sc_review_auto_error"],"reconciliation")
        self.assertEqual(owner.auto_process(SID,"chris"),"auto_error")
        self.assertEqual(self.count(),0)
        stripe.sessions[SID]["metadata"]["sc_review_state"]="held"
        checkout.webhook(*signed_review_event())
        self.assertEqual(verified_state(stripe.sessions[SID],KEY),"held")
        self.assertEqual(self.count(),0)

    def test_missing_receipt_flagged_without_recreating_on_duplicate_event(self):
        stripe,renderer = ReviewStripe(),HatRenderer()
        checkout = Checkout(renderer,stripe,shipping_form=True)
        owner = OwnerReview(checkout,renderer,OWNER,sandbox_drafts=self.drafts)
        checkout.automatic_review = owner.auto_process
        checkout.webhook(*signed_review_event())
        with self.drafts.ledger.transaction() as db:
            db.execute("DELETE FROM sandbox_receipts")
        page = owner.page("chris")
        self.assertIn("Needs attention",page)
        self.assertIn("could not be reverified",page)
        checkout.webhook(*signed_review_event())
        self.assertEqual(self.count(),0)


if __name__ == "__main__":
    unittest.main()
