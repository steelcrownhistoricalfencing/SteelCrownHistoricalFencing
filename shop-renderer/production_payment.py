"""Private, fail-closed Stripe live-payment verifier.

No HTTP routes, checkout creation, charges, refunds or fulfillment writes.
A future live checkout producer must sign the exact server-quoted cart and
destination before allowing payment. Only the verified result is accepted
by the private Printful worker. The public sandbox application stays isolated.
"""
import hashlib
import hmac
import json
import os
import re
import time

import stripe as stripe_sdk

from checkout import CheckoutError
from live_catalog import PRICE_ID, TAX_CODE, pack, unpack
from production_orders import VerifiedPlan, LIVE_SESSION
from production_preflight import ProductionHold
from shipping import full_destination, METHOD

MARKER = "steel_crown_live_v2"
ACCOUNT_ID = re.compile(r"acct_[A-Za-z0-9]{10,200}")
SIG = re.compile(r"[a-f0-9]{64}")
MAX_WEBHOOK = 256 * 1024


def hold(message="Live payment needs review."):
    raise ProductionHold(message)


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def require(condition, reason="Live payment needs review."):
    if condition is not True:
        hold(reason)


def order_quote(catalog, lines):
    try:
        return catalog.quote(lines)
    except CheckoutError:
        hold("Invalid live cart.")


def _signed_fields(secret, sid, catalog, lines, method, shipping_cents, address):
    """No address or other PII in Stripe metadata; bind it cryptographically."""
    require(isinstance(secret, bytes) and len(secret) >= 32 and matches(LIVE_SESSION, sid)
            and matches(METHOD, method) and type(shipping_cents) is int and 0 < shipping_cents < 10**7)
    quote = order_quote(catalog, lines)
    prices = {key: price for key, (price, _) in catalog.prices(catalog.quantities(quote)).items()}
    try:
        dest = {key: value.casefold() for key, value in full_destination(address).items()}
    except CheckoutError:
        hold("Invalid live shipping destination.")
    fields = {"sc_live_mode": MARKER, "sc_live_lines": pack(quote["lines"]),
              "sc_live_shipping": method, "sc_live_shipping_cents": str(shipping_cents)}
    payload = json.dumps([sid, fields, prices, dest], sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode()
    fields["sc_live_signature"] = hmac.new(secret, b"stripe-live-plan-v2:" + payload,
                                           hashlib.sha256).hexdigest()
    return fields


def sign_checkout_plan(secret, sid, catalog, lines, shipping_method, shipping_cents, address):
    """For a server-owned, freshly cost-verified quote only; never sign raw client values."""
    return _signed_fields(secret, sid, catalog, lines, shipping_method, shipping_cents, address)


def carries(metadata, signed):
    """Whether Stripe metadata holds exactly these signed fields. Names may be non-ASCII."""
    return all(isinstance(metadata.get(key), str) and hmac.compare_digest(metadata[key].encode(), value.encode())
               for key, value in signed.items())


def signed_order(session, secret, catalog):
    """(lines, quote, method, shipping, address) if the session carries our signature."""
    meta = session["metadata"]
    require(meta["sc_live_mode"] == MARKER)
    lines, shipping = unpack(meta["sc_live_lines"]), int(meta["sc_live_shipping_cents"])
    address = session["collected_information"]["shipping_details"]["address"]
    signed = _signed_fields(secret, session["id"], catalog, lines, meta["sc_live_shipping"], shipping, address)
    require(matches(SIG, meta["sc_live_signature"])
            and carries(meta, signed), "Live shipping or order signature changed.")
    return lines, order_quote(catalog, lines), meta["sc_live_shipping"], shipping, address


def verify_price(price, product, price_id, tax_code):
    require(price["id"] == price_id and price["livemode"] is True
            and price["active"] is True and price["type"] == "one_time"
            and price["currency"] == "usd" and price["unit_amount"] == product.price
            and price["tax_behavior"] == "exclusive" and price.get("custom_unit_amount") is None)
    item = price["product"]
    require(item["object"] == "product" and item["livemode"] is True
            and item["active"] is True and item["tax_code"] == tax_code)


def verify_event(raw, signature, webhook_secret, account_id, *, clock=time.time):
    """Return a live paid-event session ID, or None for nonfulfillment events.

    Reject stale or forged events, sandbox events and foreign account events.
    An authenticated event is only a trigger; payment state must be fetched
    again independently before the worker takes any action.
    """
    require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_WEBHOOK
            and isinstance(signature, str) and 0 < len(signature) <= 4096
            and isinstance(webhook_secret, str) and webhook_secret.startswith("whsec_")
            and len(webhook_secret) >= 20 and matches(ACCOUNT_ID, account_id),
            "Invalid live webhook.")
    try:
        event = stripe_sdk.Webhook.construct_event(raw, signature, webhook_secret, tolerance=300)
        event = event.to_dict()
        require(event["livemode"] is True and event.get("account") in (None, account_id)
                and event["object"] == "event" and type(event["created"]) is int
                and event["created"] <= int(clock()) + 300, "Unexpected live webhook.")
        if event["type"] not in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
            return None
        session = event["data"]["object"]
        require(session["object"] == "checkout.session" and session["livemode"] is True
                and matches(LIVE_SESSION, session["id"]))
        if session["payment_status"] != "paid":
            return None
        if (session.get("metadata") or {}).get("sc_live_mode") != MARKER:
            # Ignore payment links, membership payments and other live flows.
            return None
        return session["id"]
    except (stripe_sdk.StripeError, ValueError, TypeError, KeyError, AttributeError):
        hold("Invalid live webhook.")


def verify_paid_plan(session, line_items, prices, *, secret, catalog):
    """Check a Stripe-retrieved signed order, current product/price, and exact line items.

    `prices` maps each product key to its Stripe price, freshly retrieved. The
    production contribution gate independently checks capture, refund and dispute
    flags, actual fees, and Printful costs immediately before writes.
    """
    try:
        sid = session["id"]
        require(matches(LIVE_SESSION, sid) and session["livemode"] is True
                and session["mode"] == "payment" and session["status"] == "complete"
                and session["payment_status"] == "paid" and session["currency"] == "usd")
        lines, quote, method, shipping, address = signed_order(session, secret, catalog)
        quantities = catalog.quantities(quote)
        settings = catalog.prices(quantities)
        require(set(prices) == set(quantities))
        for key, (price_id, tax_code) in settings.items():
            verify_price(prices[key], catalog.products[key], price_id, tax_code)
        by_price = {price_id: key for key, (price_id, _) in settings.items()}
        require(len(by_price) == len(settings) and line_items["has_more"] is False
                and isinstance(line_items["data"], list))
        paid, item_tax = {}, 0
        for line in line_items["data"]:
            key, qty = by_price.get(line["price"]["id"]), line["quantity"]
            require(key is not None and type(qty) is int and qty > 0 and line["currency"] == "usd"
                    and line["price"]["livemode"] is True
                    and line["amount_subtotal"] == qty * catalog.products[key].price
                    and line["amount_discount"] == 0 and type(line["amount_tax"]) is int
                    and line["amount_tax"] >= 0 and line["amount_total"] ==
                    line["amount_subtotal"] + line["amount_tax"])
            paid[key] = paid.get(key, 0) + qty
            item_tax += line["amount_tax"]
        require(paid == quantities, "Live quantities changed.")
        details = session["total_details"]
        shipping_cost = session["shipping_cost"]
        require(session["automatic_tax"]["enabled"] is True and session["automatic_tax"]["status"] == "complete"
                and session["amount_subtotal"] == quote["total"] and details["amount_discount"] == 0
                and details["amount_shipping"] == shipping and shipping_cost["amount_subtotal"] == shipping
                and type(shipping_cost["amount_tax"]) is int and shipping_cost["amount_tax"] >= 0
                and shipping_cost["amount_total"] == shipping + shipping_cost["amount_tax"]
                and details["amount_tax"] == item_tax + shipping_cost["amount_tax"]
                and session["amount_total"] == quote["total"] + shipping + details["amount_tax"],
                "Live tax and shipping amounts do not reconcile.")
        require(address["state"] != "NC" or item_tax > 0, "North Carolina merchandise sales tax is missing.")
        return VerifiedPlan(session, lines, method, shipping)
    except ProductionHold:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, CheckoutError):
        hold("Live payment or signed order data is incomplete.")


class ProductionStripeReader:
    """Live-only read adapter; no method creates a session or performs a write."""

    def __init__(self, env=None, client=None, *, catalog):
        self.env, self.catalog = os.environ if env is None else env, catalog
        key = self.env.get("STRIPE_LIVE_SECRET_KEY", "")
        self.account = self.env.get("STRIPE_LIVE_ACCOUNT_ID", "")
        test_prices = {self.env.get(k) for k in ("STRIPE_TEST_HAT_PRICE_ID", "STRIPE_TEST_JACKET_PRICE_ID")}
        self.webhook = self.env.get("STRIPE_LIVE_WEBHOOK_SECRET", "")
        secret = self.env.get("SHOP_LIVE_PLAN_SECRET", "")
        require(self.env.get("SHOP_LIVE_PAYMENT_VERIFICATION") == "enabled"
                and isinstance(key, str) and key.startswith("rk_live_") and len(key) >= 24
                and matches(ACCOUNT_ID, self.account)
                and not test_prices & {p for p, _ in catalog.prices(catalog.products).values()}
                and isinstance(self.webhook, str) and self.webhook.startswith("whsec_")
                and len(self.webhook) >= 20 and self.webhook != self.env.get("STRIPE_TEST_WEBHOOK_SECRET")
                and isinstance(secret, str) and SIG.fullmatch(secret) is not None
                and secret not in {self.webhook, self.env.get("SHOP_OWNER_PASSWORD"), self.env.get("STRIPE_TEST_WEBHOOK_SECRET")},
                "Isolated live Stripe credentials and approved catalog are required.")
        self.secret = bytes.fromhex(secret)
        self.client = client or stripe_sdk.StripeClient(key, stripe_version="2026-12-16.endive",
                       max_network_retries=1, http_client=stripe_sdk.RequestsClient(timeout=18))

    def _enabled(self):
        require(self.env.get("SHOP_LIVE_PAYMENT_VERIFICATION") == "enabled",
                "Live payment verification is paused.")

    def webhook_session(self, raw, signature):
        self._enabled()
        return verify_event(raw, signature, self.webhook, self.account)

    def verified_catalog(self, keys=()):
        """Verify the account, tax registration and these products. Returns their prices."""
        self._enabled()
        try:
            api = self.client.v1
            account = api.accounts.retrieve_current().to_dict()
            require(account["id"] == self.account and account["charges_enabled"] is True
                    and account["payouts_enabled"] is True, "Stripe live account needs review.")
            settings = api.tax.settings.retrieve().to_dict()
            require(settings["livemode"] is True and settings["status"] == "active",
                    "Live Stripe Tax settings are not active.")
            regs = api.tax.registrations.list({"status": "active", "limit": 100}).to_dict()
            require(regs["has_more"] is False and isinstance(regs["data"], list)
                    and all(reg["livemode"] is True and reg["status"] == "active" for reg in regs["data"])
                    and any(reg["country"] == "US" and reg["country_options"]["us"]["state"] == "NC"
                            for reg in regs["data"]), "Active North Carolina tax registration not verified.")
            prices = {}
            for key, (price_id, tax_code) in self.catalog.prices(keys).items():
                prices[key] = api.prices.retrieve(price_id, {"expand": ["product"]}).to_dict()
                verify_price(prices[key], self.catalog.products[key], price_id, tax_code)
            return prices
        except ProductionHold:
            raise
        except (stripe_sdk.StripeError, OSError, ValueError, TypeError, KeyError, AttributeError):
            hold("Live Stripe catalog or tax verification unavailable.")

    def public_status(self, sid):
        """Read an attached public session from Stripe, never trust return URL fields.

        Return only the state and, for an open unpaid session, the same locked
        payment capability. A successful status read never confirms payment.
        """
        self._enabled()
        require(matches(LIVE_SESSION, sid), "Invalid live Checkout Session.")
        try:
            session = self.client.v1.checkout.sessions.retrieve(sid).to_dict()
            require(session["id"] == sid and session["object"] == "checkout.session"
                    and session["livemode"] is True and session["mode"] == "payment"
                    and session["currency"] == "usd" and session["ui_mode"] == "elements")
            lines, quote, _, shipping, address = signed_order(session, self.secret, self.catalog)
            status, payment = session["status"], session["payment_status"]
            if status == "complete" and payment == "paid":
                return "paid", None
            if status == "expired" and payment == "unpaid":
                return "expired", None
            if status == "complete" and payment == "unpaid":
                return "payment_pending", None
            require(status == "open" and payment == "unpaid")
            totals = session["total_details"]
            tax = totals["amount_tax"]
            client_secret = session["client_secret"]
            require(session["permissions"]["update_shipping_details"] == "server_only"
                    and session["automatic_tax"]["enabled"] is True
                    and session["automatic_tax"]["status"] == "complete"
                    and type(tax) is int and tax >= 0
                    and (address["state"] != "NC" or tax > 0)
                    and session["amount_subtotal"] == quote["total"]
                    and totals["amount_discount"] == 0 and totals["amount_shipping"] == shipping
                    and session["amount_total"] == quote["total"] + shipping + tax
                    and isinstance(client_secret,str) and client_secret.startswith(sid+"_secret_"))
            return "open_unpaid", {"session_id":sid,"client_secret":client_secret,"lines":lines,
                                  "subtotal":quote["total"],"shipping":shipping,"tax":tax,
                                  "total":session["amount_total"]}
        except ProductionHold:
            raise
        except (stripe_sdk.StripeError, OSError, ValueError, TypeError, KeyError, AttributeError):
            hold("Live payment status is unavailable.")

    def mail_details(self, sid):
        """What an order email needs, read from a paid session. Never stored."""
        self._enabled()
        require(matches(LIVE_SESSION, sid), "Invalid live Checkout Session.")
        try:
            session = self.client.v1.checkout.sessions.retrieve(sid).to_dict()
            require(session["id"] == sid and session["livemode"] is True
                    and session["payment_status"] == "paid" and session["metadata"]["sc_live_mode"] == MARKER)
            email = (session.get("customer_details") or {}).get("email") or session.get("customer_email") or ""
            return {"email": email, "lines": unpack(session["metadata"]["sc_live_lines"]),
                    "total": session["amount_total"]}
        except ProductionHold:
            raise
        except (stripe_sdk.StripeError, OSError, ValueError, TypeError, KeyError, AttributeError):
            hold("Live order details are unavailable.")

    def verified_plan(self, sid):
        self._enabled()
        require(matches(LIVE_SESSION, sid), "Sandbox or invalid session.")
        try:
            api = self.client.v1
            session = api.checkout.sessions.retrieve(sid, {"expand": [
                "payment_intent.latest_charge.balance_transaction"]}).to_dict()
            require(session["id"] == sid)
            quote = order_quote(self.catalog, unpack(session["metadata"]["sc_live_lines"]))
            prices = self.verified_catalog(self.catalog.quantities(quote))
            items = api.checkout.sessions.line_items.list(sid, {"limit": 100}).to_dict()
            return verify_paid_plan(session, items, prices, secret=self.secret, catalog=self.catalog)
        except ProductionHold:
            raise
        except (stripe_sdk.StripeError, OSError, ValueError, TypeError, KeyError, AttributeError):
            hold("Live Stripe payment or tax verification unavailable.")

