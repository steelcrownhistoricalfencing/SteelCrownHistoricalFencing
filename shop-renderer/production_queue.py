"""Durable live payment intake and fulfillment scheduler.

Stores only Stripe session IDs, timestamps, attempts and safe states on the
mounted private production ledger. A signed webhook is acknowledged only
after durable enqueue. Restarts replay an abandoned lease through the
worker's independently reconciled at-most-once draft/confirmation claims.
"""
import logging
import time
from uuid import uuid4

from production_orders import LIVE_SESSION
from production_preflight import ProductionHold

TERMINAL = {"submitted_verified", "review_required", "reconcile_required"}
LEASE_SECONDS = 300
MAX_ATTEMPTS = 8

class ProductionQueue:
    def __init__(self, ledger, reader, worker, *, clock=time.time):
        self.ledger, self.reader, self.worker, self.clock = ledger, reader, worker, clock
        with self.ledger.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS live_payment_queue(
                session_id TEXT PRIMARY KEY, state TEXT NOT NULL, attempts INTEGER NOT NULL,
                next_at INTEGER NOT NULL, lease_until INTEGER NOT NULL,
                lease_id TEXT NOT NULL)""")

    def ingest(self, raw, signature):
        sid = self.reader.webhook_session(raw, signature)
        if sid is None:
            return
        self._enqueue_verified_trigger(sid)

    def _enqueue_verified_trigger(self, sid):
        # Only an authenticated webhook or a Stripe-retrieved, signed paid
        # session may reach this function. The worker independently checks
        # capture, fees, tax, and fulfillment before any provider write.
        if not isinstance(sid, str) or not LIVE_SESSION.fullmatch(sid):
            raise ProductionHold("Invalid live Checkout Session.")
        with self.ledger.transaction() as db:
            db.execute("INSERT OR IGNORE INTO live_payment_queue VALUES (?, 'queued', 0, ?, 0, '')",
                       (sid, int(self.clock())))

    def reconcile_public_status(self, sid, *, jacket=False):
        state, payment = self.reader.public_status(sid, jacket=jacket)
        if state == "paid":
            self._enqueue_verified_trigger(sid)
        return state, payment

    def claim(self):
        now = int(self.clock())
        with self.ledger.transaction() as db:
            db.execute("""UPDATE live_payment_queue
                SET state='review_required', lease_until=0, lease_id=''
                WHERE state IN ('queued','processing') AND attempts>=? AND lease_until<=?""",
                (MAX_ATTEMPTS, now))
            row = db.execute("""SELECT session_id, attempts FROM live_payment_queue
                 WHERE state IN ('queued','processing') AND next_at<=? AND lease_until<=?
                 ORDER BY next_at, session_id LIMIT 1""", (now, now)).fetchone()
            if not row:
                return None
            sid, attempts = row
            lease = uuid4().hex
            db.execute("""UPDATE live_payment_queue SET state='processing', attempts=?,
                       lease_until=?,lease_id=? WHERE session_id=?""",
                       (attempts+1, now+LEASE_SECONDS, lease, sid))
            return sid, attempts+1, lease

    def finish(self, claim, state):
        sid, attempts, lease = claim
        now = int(self.clock())
        if state not in TERMINAL:
            state = "queued" if attempts < MAX_ATTEMPTS else "review_required"
        due = now + min(3600, 30 * 2**attempts) if state == "queued" else now
        with self.ledger.transaction() as db:
            db.execute("""UPDATE live_payment_queue SET state=?,next_at=?,lease_until=0,lease_id=''
                        WHERE session_id=? AND lease_id=? AND state='processing'""",
                       (state, due, sid, lease))

    def run_one(self):
        claim = self.claim()
        if claim is None:
            return False
        try:
            result = self.worker.process(claim[0])
            if result not in TERMINAL:
                # Unexpected state means retry, never guess fulfillment.
                result = "queued"
        except ProductionHold:
            # Some holds are transient (Stripe charge/balance or provider
            # unavailable). Retry verification with a hard attempt limit.
            result = "queued"
        except Exception:
            logging.getLogger(__name__).warning("Live fulfillment reconciliation needs a retry.")
            result = "queued"
        self.finish(claim, result)
        return True

    def status_counts(self):
        with self.ledger.transaction() as db:
            return dict(db.execute("SELECT state,COUNT(*) FROM live_payment_queue GROUP BY state"))

