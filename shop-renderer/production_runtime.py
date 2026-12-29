"""Gated production webhook, order queue and email runtime."""
import logging
import os
import threading
import time

from live_catalog import LiveCatalog
from production_orders import PrintfulProduction, ProductionWorker
from production_payment import ProductionStripeReader
from production_preflight import ProductionHold
from production_queue import ProductionQueue
from named_jacket import PrintArt
from order_mail import OrderMail

class ProductionRuntime:
    def __init__(self, env=None):
        self.env = os.environ if env is None else env
        self.queue = None
        self.catalog = LiveCatalog(self.env)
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
                catalog = LiveCatalog(self.env)
                reader = ProductionStripeReader(self.env, catalog=catalog)
                provider = PrintfulProduction(self.env)
                # Validate the live Stripe account, tax registration and
                # Printful access before accepting real orders. Each product is
                # checked again at checkout and before fulfillment.
                reader.verified_catalog()
                provider.verify_order_access()
                directory = self.env.get("SHOP_ARTWORK_DIR", "")
                if directory:
                    catalog.art = PrintArt(directory, reader.secret)
                worker = ProductionWorker.open_mounted(provider,
                    self.env.get("SHOP_LIVE_LEDGER_DIR",""), catalog, reader.secret,
                    reader.verified_plan, registration_verified=True)
                self.catalog = catalog
                self.queue = ProductionQueue(worker.ledger, reader, worker)
                self.mail = OrderMail(self.env, worker.ledger, reader, provider, catalog)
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
