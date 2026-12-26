"""Synthetic provider responses; never sends a real order."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import unittest

from confirmation_ledger import simulate_confirmation_once
from draft_ledger import DraftObservation, LedgerError, LookupUnavailable
from sandbox_drafts import SandboxDrafts

REF = "sc-" + "f"*24
FP = "a"*64


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/"sandbox-orders"
        self.sandbox = SandboxDrafts(self.path)
        self.draft = self.sandbox.process(REF,FP)

    def count(self):
        with sqlite3.connect(self.sandbox.ledger.path) as db:
            return db.execute("SELECT count(*) FROM sandbox_confirmations").fetchone()[0]

    def run_confirm(self, confirm=None, lookup=None, eligible=True):
        return simulate_confirmation_once(self.sandbox.confirmations,
            reference=REF, fingerprint=FP, provider_id=self.draft.provider_id,
            eligible=eligible, lookup=lookup or (lambda ref:self.sandbox.confirmation_lookup(ref,FP)),
            confirm=confirm or (lambda pid:self.sandbox.confirm_simulated_receipt(pid,REF,FP)))

    def test_restart_and_concurrency(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: self.run_confirm(), range(12)))
        reopened = SandboxDrafts(self.path)
        self.assertTrue(reopened.confirmation_verified(REF,FP))
        self.assertEqual(reopened.process_confirmation(REF,FP,self.draft.provider_id).state,"submitted_verified")
        self.assertEqual(self.count(),1)

    def test_claim_before_crash_never_retries(self):
        self.sandbox.confirmations.claim(REF,FP,self.draft.provider_id)
        for _ in range(3):
            self.assertEqual(self.run_confirm().state,"reconcile_required")
        self.assertEqual(self.count(),0)

    def test_timeout_after_write_reconciles(self):
        def timeout(pid):
            self.sandbox.confirm_simulated_receipt(pid,REF,FP)
            raise TimeoutError
        self.assertEqual(self.run_confirm(confirm=timeout).state,"submitted_verified")
        self.assertEqual(self.run_confirm().state,"submitted_verified")
        self.assertEqual(self.count(),1)

    def test_unknown_lookup_never_confirms(self):
        def unavailable(_):
            raise LookupUnavailable
        self.assertEqual(self.run_confirm(lookup=unavailable).state,"queued")
        self.assertEqual(self.count(),0)

    def test_mismatch_and_unexpected_already_submitted(self):
        wrong = DraftObservation(REF,self.draft.provider_id,"pending",True)
        self.assertEqual(self.run_confirm(lookup=lambda _:wrong).state,"review_required")
        self.assertEqual(self.run_confirm().state,"review_required")
        self.assertEqual(self.count(),0)

    def test_late_stale_lookup_does_not_regress_verified_submission(self):
        draft = self.sandbox.confirmation_lookup(REF,FP)
        self.assertEqual(self.run_confirm().state,"submitted_verified")
        row = self.sandbox.confirmations.observe(REF,FP,self.draft.provider_id,draft,expected_state="queued")
        self.assertEqual(row.state,"submitted_verified")
        self.assertTrue(self.sandbox.confirmation_verified(REF,FP))

    def test_ineligible_no_write(self):
        with self.assertRaises(LedgerError):
            self.run_confirm(eligible=False)
        self.assertEqual(self.count(),0)

    def test_failed_provider_status_never_reconfirms(self):
        failed = DraftObservation(REF,self.draft.provider_id,"failed",True)
        self.sandbox.confirmations.claim(REF,FP,self.draft.provider_id)
        self.assertEqual(self.run_confirm(lookup=lambda _:failed).state,"review_required")
        self.assertEqual(self.run_confirm().state,"review_required")
        self.assertEqual(self.count(),0)

    def test_post_submission_missing_receipt_needs_review(self):
        self.assertEqual(self.run_confirm().state,"submitted_verified")
        with self.sandbox.ledger.transaction() as db:
            db.execute("DELETE FROM sandbox_confirmations")
        self.assertFalse(self.sandbox.confirmation_verified(REF,FP))
        self.assertEqual(self.run_confirm().state,"review_required")
        self.assertEqual(self.count(),0)


if __name__ == "__main__":
    unittest.main()
