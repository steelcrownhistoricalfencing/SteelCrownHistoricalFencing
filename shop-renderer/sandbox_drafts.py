"""Durable, LOCAL-ONLY simulated draft receipts; no provider transport.

This database is exclusively for test sessions. Synthetic integer receipt IDs
are not Printful IDs. Never use or migrate it as a production order ledger.
"""
import hmac
import os
from pathlib import Path
import sqlite3

from draft_ledger import DraftLedger, DraftObservation, LookupUnavailable, simulate_draft_once


class SandboxDrafts:
    def __init__(self, directory):
        path = Path(directory)
        # The mount is verified by open_mounted for the running service.
        # Create only the dedicated subdirectory, never an arbitrary tree.
        path.mkdir(mode=0o700, exist_ok=True)
        self.ledger = DraftLedger(path)
        with self.ledger.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sandbox_receipts(
                id INTEGER PRIMARY KEY,
                reference TEXT NOT NULL UNIQUE,
                fingerprint TEXT NOT NULL
            )""")

    @classmethod
    def open_mounted(cls, directory):
        path = Path(directory)
        if (not path.is_absolute() or path.name != "sandbox-orders"
                or path.parent.is_symlink() or not os.path.ismount(path.parent)):
            raise OSError("Sandbox ledger requires a dedicated mounted disk.")
        return cls(path)

    def lookup(self, reference, fingerprint):
        try:
            with self.ledger.transaction() as db:
                row = db.execute("SELECT id,reference,fingerprint FROM sandbox_receipts WHERE reference=?",
                                 (reference,)).fetchone()
        except sqlite3.Error:
            raise LookupUnavailable() from None
        if row is None:
            return None
        return DraftObservation(row[1],row[0],"draft",hmac.compare_digest(row[2],fingerprint))

    def create_simulated_receipt(self, reference, fingerprint):
        # This is deliberately SQLite-only and has no network access.
        # INSERT, never replace: a second attempted creation fails.
        with self.ledger.transaction() as db:
            db.execute("INSERT INTO sandbox_receipts(reference,fingerprint) VALUES (?,?)",
                       (reference,fingerprint))

    def process(self, reference, fingerprint):
        return simulate_draft_once(self.ledger, reference=reference, fingerprint=fingerprint,
                    approved=True, lookup=lambda ref: self.lookup(ref,fingerprint),
                    create_unconfirmed=lambda ref: self.create_simulated_receipt(ref,fingerprint))

    def verified(self, reference, fingerprint):
        record = self.ledger.get(reference,fingerprint)
        observed = self.lookup(reference,fingerprint)
        return (record.state == "draft_verified" and observed is not None
                and observed.plan_match is True and observed.provider_id == record.provider_id)
