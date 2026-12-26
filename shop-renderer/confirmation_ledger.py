"""Offline, durable confirmation stage; **no** network or money movement.

A provider write is never retried automatically once claimed. A future live
adapter must verify the immutable order, actual fees, tax, final costs, stock,
and approved artwork before passing eligible=True. The sandbox uses SQLite
receipts exclusively.
"""
from dataclasses import dataclass

from draft_ledger import DraftObservation, LedgerError, LookupUnavailable

SUBMITTED = frozenset({"pending", "inreview", "inprocess", "partial", "fulfilled"})


@dataclass(frozen=True)
class Confirmation:
    reference: str
    provider_id: int
    state: str


class ConfirmationLedger:
    def __init__(self, drafts):
        self.drafts = drafts
        with drafts.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS confirmation_claims(
                reference TEXT PRIMARY KEY,
                provider_id INTEGER NOT NULL UNIQUE,
                fingerprint TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('queued','confirm_started',
                   'reconcile_required','submitted_verified','review_required'))
            )""")

    def _row(self, db, reference, fingerprint, provider_id):
        self.drafts._identity(reference, fingerprint)
        draft = self.drafts._read(db, reference, fingerprint)
        if (draft.state != "draft_verified" or type(provider_id) is not int
                or draft.provider_id != provider_id):
            raise LedgerError("A matching verified draft is required.")
        db.execute("INSERT OR IGNORE INTO confirmation_claims VALUES (?,?,?,'queued')",
                   (reference, provider_id, fingerprint))
        row = db.execute("SELECT provider_id,fingerprint,state FROM confirmation_claims WHERE reference=?",
                         (reference,)).fetchone()
        if row is None or row[:2] != (provider_id, fingerprint):
            raise LedgerError("Confirmation identity changed.")
        return Confirmation(reference, provider_id, row[2])

    def get(self, reference, fingerprint, provider_id):
        with self.drafts.transaction() as db:
            return self._row(db, reference, fingerprint, provider_id)

    def observe(self, reference, fingerprint, provider_id, observation, *, expected_state=None):
        """Only a fresh independent lookup can establish submitted status.

        A missing result, unknown status or any identity mismatch after a
        claim must not authorize a second submission.
        """
        with self.drafts.transaction() as db:
            row = self._row(db, reference, fingerprint, provider_id)
            if row.state == "review_required":
                return row
            # A concurrent worker may have changed the claim while the
            # provider lookup was in flight. Never regress based on that
            # stale observation or grant a fresh confirmation claim.
            if expected_state is not None and row.state != expected_state:
                return row
            if observation is None:
                state = ("reconcile_required" if row.state in
                         {"confirm_started", "reconcile_required"}
                         else "review_required")
            elif (not isinstance(observation, DraftObservation)
                  or observation.reference != reference
                  or type(observation.provider_id) is not int
                  or observation.provider_id != provider_id
                  or observation.plan_match is not True):
                state = "review_required"
            elif observation.status in SUBMITTED:
                # An independently submitted order before our claim needs
                # review: we cannot establish who initiated it.
                state = ("submitted_verified" if row.state in
                         {"confirm_started", "reconcile_required", "submitted_verified"}
                         else "review_required")
            elif observation.status == "draft":
                state = ("queued" if row.state == "queued" else
                         "review_required" if row.state == "submitted_verified" else
                         "reconcile_required")
            else:
                # failed, onhold, canceled, archived, or unknown: owner review.
                state = "review_required"
            db.execute("UPDATE confirmation_claims SET state=? WHERE reference=?",
                       (state, reference))
            return Confirmation(reference, provider_id, state)

    def claim(self, reference, fingerprint, provider_id):
        with self.drafts.transaction() as db:
            row = self._row(db, reference, fingerprint, provider_id)
            if row.state != "queued":
                return False
            db.execute("UPDATE confirmation_claims SET state='confirm_started' WHERE reference=?",
                       (reference,))
            return True


def simulate_confirmation_once(ledger, *, reference, fingerprint, provider_id,
                               eligible, lookup, confirm):
    """Exercise independent lookup + at-most-one confirmation in sandbox.

    The injected transport must be offline. Never treat the return value of
    confirm as evidence of success. A crashed/ambiguous write is reconciled
    only by later lookup, never by blind retry. No order is actually sent.
    """
    if eligible is not True:
        raise LedgerError("Final verification is required before confirmation.")
    row = ledger.get(reference, fingerprint, provider_id)
    if row.state == "review_required":
        return row

    def reconcile():
        before = ledger.get(reference, fingerprint, provider_id)
        try:
            observed = lookup(reference)
        except LookupUnavailable:
            return ledger.get(reference, fingerprint, provider_id), False
        result = ledger.observe(reference, fingerprint, provider_id, observed, expected_state=before.state)
        return result, result.state == "queued"

    row, fresh_draft = reconcile()
    if not fresh_draft:
        return row
    if not ledger.claim(reference, fingerprint, provider_id):
        return ledger.get(reference, fingerprint, provider_id)
    try:
        confirm(provider_id)
    except Exception:
        pass
    row, _ = reconcile()
    return row
