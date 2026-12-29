"""Gated production webhook runtime; the public checkout remains sandbox-only."""
import json
import logging
import os
import re
import threading
import time

from production_orders import ApprovedHat, PrintfulProduction, ProductionWorker, approved_items
from production_payment import ProductionStripeReader, hat_quote
from production_preflight import ProductionHold
from production_queue import ProductionQueue
from named_jacket import PrintArt
from order_mail import OrderMail

def approved_manifest(env):
    try:
        raw = json.loads(env.get("SHOP_LIVE_APPROVED_HATS", "{}"))
        if not isinstance(raw, dict) or not raw or set(raw)-{"Black", "Dark Grey"}:
            raise ValueError()
        result = {}
        for color, item in raw.items():
            if (not isinstance(item,dict) or set(item) != {"sync_id","catalog_id","design_hash"}
                    or any(type(item[k]) is not int or item[k] <= 0 for k in ("sync_id","catalog_id"))
                    or not isinstance(item["design_hash"],str)
                    or re.fullmatch(r"[a-f0-9]{64}",item["design_hash"]) is None):
                raise ValueError()
            result[color] = ApprovedHat(**item)
        return result
    except (TypeError, ValueError, KeyError):
        raise ProductionHold("Approved physical sample manifest required.") from None

class ProductionRuntime:
    def __init__(self, env=None):
        self.env = os.environ if env is None else env
        self.queue = None
        self.art = None
        self.mail = None
        self._start_lock = threading.Lock()
        self._thread = None
        self._recovery_thread = None

    def enabled(self):
        return all(self.env.get(k) == "enabled" for k in (
            "SHOP_LIVE_WEBHOOK", "SHOP_LIVE_FULFILLMENT", "SHOP_LIVE_PAYMENT_VERIFICATION"))

    def start(self):
        if not self.enabled():
            return False
        with self._start_lock:
            if self.queue is not None and self._thread is not None and self._thread.is_alive():
                return True
            try:
                reader = ProductionStripeReader(self.env)
                provider = PrintfulProduction(self.env)
                approved = approved_manifest(self.env)
                # Validate the exact live Stripe account, price and active tax
                # registration before accepting real fulfillment events.
                reader.verified_catalog()
                provider.verify_order_access()
                approved_items(hat_quote([{"product":"dad-hat","quantity":1,"color":color}
                                         for color in approved]),provider.product(),approved)
                directory = self.env.get("SHOP_ARTWORK_DIR", "")
                if self.env.get("SHOP_LIVE_PUBLIC_JACKETS") == "enabled" and directory:
                    self.art = PrintArt(directory, reader.secret)
                worker = ProductionWorker.open_mounted(provider,
                    self.env.get("SHOP_LIVE_LEDGER_DIR",""), approved, reader.secret,
                    reader.verified_plan, registration_verified=True, art=self.art)
                self.queue = ProductionQueue(worker.ledger, reader, worker)
                self.mail = OrderMail(self.env, worker.ledger, reader, provider)
                self._thread = threading.Thread(target=self._loop,name="live-order-queue",daemon=True)
                self._thread.start()
                return True
            except Exception:
                self.queue = None
                logging.getLogger(__name__).warning("Live fulfillment startup prerequisites not verified.")
                return False

    def recover_on_worker_start(self):
        if not self.enabled() or self._recovery_thread is not None:
            return
        def recover():
            while self.enabled():
                if self.start():
                    return
                time.sleep(30)
        self._recovery_thread = threading.Thread(target=recover,
            name="live-order-recovery",daemon=True)
        self._recovery_thread.start()

    def _loop(self):
        while self.enabled():
            try:
                # Orders first. Email only when no order needs work.
                if self.queue is None or not (self.queue.run_one() or self.mail.run_one()):
                    time.sleep(5)
            except Exception:
                # Never disclose payment IDs, provider payloads or credentials.
                logging.getLogger(__name__).warning("Live order queue needs a retry.")
                time.sleep(15)

    def webhook(self, raw, signature):
        if not self.start() or self.queue is None:
            return 503, {"error":"Live fulfillment is not released."}
        try:
            self.queue.ingest(raw, signature)
        except ProductionHold:
            return 400, {"error":"Invalid live webhook."}
        except Exception:
            return 503, {"error":"Live payment could not be safely recorded."}
        return 200, {"received":True}

    def counts(self):
        if not self.enabled() or self.queue is None:
            return None
        return self.queue.status_counts()
