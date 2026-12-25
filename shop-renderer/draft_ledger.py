"""Offline reconciliation primitives for a future durable fulfillment worker.

This module has no network transport. The sandbox service only exercises it
using local synthetic receipts. It cannot create or confirm Printful orders. A future worker
must validate a paid Stripe session, approved product mappings and fresh costs
before deriving its keyed plan fingerprint and invoking these primitives.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import hmac
import os
import re
import sqlite3
import stat

REFERENCE = re.compile(r"sc-[a-f0-9]{24}")
FINGERPRINT = re.compile(r"[a-f0-9]{64}")
DRAFT_STATUSES = frozenset({"draft"})
STATES = frozenset({"queued", "create_started", "reconcile_required", "draft_verified", "review_required"})


class LedgerError(RuntimeError):
    """Safe diagnostic; never includes addresses, payment IDs or raw payload."""


@dataclass(frozen=True)
class DraftRecord:
    reference: str
    fingerprint: str
    state: str
    provider_id: int | None


class DraftLedger:
    """One durable creation claim per external ID, even across worker restarts.

    Store only the deterministic external ID, keyed fingerprint (HMAC of the
    verified plan, not unkeyed personal data), state and verified provider ID.
    Use in a private directory on a durable disk. A missing or ambiguous lookup
    after a creation claim MUST NOT cause a second create request.
    """

    def __init__(self, directory):
        root = Path(directory)
        if not root.is_absolute() or root.is_symlink() or not root.is_dir():
            raise LedgerError("A private durable directory is required.")
        st = root.stat()
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
            raise LedgerError("Ledger directory must be owner-only.")
        self.path = root / "draft-ledger.sqlite3"
        # Create the database with private permissions before SQLite opens it.
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
                raise LedgerError("Ledger file must be a private regular file.")
        finally:
            os.close(fd)
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS draft_claims(
                reference TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('queued','create_started',
                    'reconcile_required','draft_verified','review_required')),
                provider_id INTEGER UNIQUE CHECK(provider_id IS NULL OR provider_id > 0)
            )""")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _identity(reference, fingerprint):
        if (not isinstance(reference,str) or not REFERENCE.fullmatch(reference)
                or not isinstance(fingerprint,str) or not FINGERPRINT.fullmatch(fingerprint)):
            raise LedgerError("Invalid verified plan identity.")

    @staticmethod
    def _read(db, reference, fingerprint):
        row = db.execute("SELECT reference,fingerprint,state,provider_id FROM draft_claims WHERE reference=?",
                         (reference,)).fetchone()
        if not row or not hmac.compare_digest(row[1],fingerprint):
            raise LedgerError("Verified order plan changed or is not recorded.")
        return DraftRecord(*row)

    def enqueue(self, reference, fingerprint):
        self._identity(reference,fingerprint)
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO draft_claims VALUES (?,?,?,NULL)",
                       (reference,fingerprint,"queued"))
            return self._read(db,reference,fingerprint)

    def get(self, reference, fingerprint):
        self._identity(reference,fingerprint)
        with self.transaction() as db:
            return self._read(db,reference,fingerprint)

    def claim_creation(self, reference, fingerprint, *, authoritative_absence=False):
        """Claim only after provider lookup verified external ID is absent.

        Commit the claim BEFORE the worker sends one unconfirmed draft request.
        A crash after this commit deliberately fails closed: the same order
        can be reconciled by external ID, but another automatic create is
        forbidden, even if a lookup initially returns absence.
        """
        self._identity(reference,fingerprint)
        if authoritative_absence is not True:
            raise LedgerError("A successful provider absence check is required.")
        with self.transaction() as db:
            record = self._read(db,reference,fingerprint)
            if record.state != "queued":
                return False
            db.execute("UPDATE draft_claims SET state='create_started' WHERE reference=?",(reference,))
            return True

    def reconcile_missing(self, reference, fingerprint):
        """Post-claim 404, timeout, or ambiguous response: no further create."""
        self._identity(reference,fingerprint)
        with self.transaction() as db:
            record = self._read(db,reference,fingerprint)
            if record.state == "create_started":
                db.execute("UPDATE draft_claims SET state='reconcile_required' WHERE reference=?",(reference,))
            elif record.state == "draft_verified":
                # A previously found provider draft must not be recreated, or
                # treated as still verified after it disappears.
                db.execute("UPDATE draft_claims SET state='review_required' WHERE reference=?",(reference,))
            return self._read(db,reference,fingerprint)

    def reconcile_found(self, reference, fingerprint, *, provider_id,
                        observed_reference, status, verified_plan_match=False):
        """Persist an independently verified provider GET, never a POST result.

        Future adapter must compare all mapped items, quantities, recipient,
        shipping method and approved artwork. Unknown status, wrong reference,
        mismatch, or an already used provider ID fails closed for human review.
        A review_required state is never automatically reopened.
        """
        self._identity(reference,fingerprint)
        with self.transaction() as db:
            record = self._read(db,reference,fingerprint)
            if record.state == "review_required":
                return record
            valid_id = type(provider_id) is int and 0 < provider_id < 2**63
            matches = (valid_id and observed_reference == reference
                       and isinstance(status,str) and status in DRAFT_STATUSES
                       and verified_plan_match is True
                       and record.provider_id in (None,provider_id))
            if matches:
                duplicate=db.execute("SELECT 1 FROM draft_claims WHERE provider_id=? AND reference<>?",
                                     (provider_id,reference)).fetchone()
                matches = duplicate is None
            if not matches:
                db.execute("UPDATE draft_claims SET state='review_required' WHERE reference=?",(reference,))
            else:
                db.execute("UPDATE draft_claims SET state='draft_verified',provider_id=? WHERE reference=?",
                           (provider_id,reference))
            return self._read(db,reference,fingerprint)


@dataclass(frozen=True)
class DraftObservation:
    """Normalized, independently verified provider GET by external ID."""
    reference: str
    provider_id: int
    status: str
    plan_match: bool


class LookupUnavailable(RuntimeError):
    """Unknown result, never authoritative absence."""


def simulate_draft_once(ledger, *, reference, fingerprint, approved, lookup, create_unconfirmed):
    """Exercise the reconciliation flow only with an injected offline transport.

    NO production adapter is provided. The lookup fixture returns None only
    for authoritative absence; errors are unknown. The create fixture receives
    just the deterministic external ID. The future adapter must additionally
    use the verified immutable plan and explicit confirm=false and
    update_existing=false. Neither this function nor the ledger confirms an
    order, charges a payment, or holds raw customer data.
    """
    if approved is not True:
        raise LedgerError("Approved draft eligibility is required.")
    record=ledger.enqueue(reference,fingerprint)
    if record.state == "review_required":
        return record

    def reconcile():
        try:
            observed=lookup(reference)
        except LookupUnavailable:
            # A transient GET failure doesn't mean absence and never
            # grants permission to create a draft.
            return ledger.get(reference,fingerprint),False
        if observed is None:
            return ledger.reconcile_missing(reference,fingerprint),True
        if not isinstance(observed,DraftObservation):
            # An unrecognized provider result can never justify a write.
            observed=DraftObservation("",0,"unknown",False)
        return ledger.reconcile_found(reference,fingerprint,provider_id=observed.provider_id,
             observed_reference=observed.reference,status=observed.status,
             verified_plan_match=observed.plan_match),False

    record,absent=reconcile()
    if not absent or record.state != "queued":
        return record
    if not ledger.claim_creation(reference,fingerprint,authoritative_absence=True):
        return ledger.get(reference,fingerprint)
    try:
        create_unconfirmed(reference)
    except Exception:
        # A network timeout can occur after the remote write. Never
        # retry the create blindly; rely on a fresh external-ID GET.
        pass
    record,_=reconcile()
    return record
