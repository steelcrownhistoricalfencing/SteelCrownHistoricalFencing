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

from checkout import CheckoutError, PRICES, cart_quote
from production_orders import VerifiedPlan, LIVE_SESSION
from production_preflight import ProductionHold
from shipping import full_destination, METHOD
from standard_jacket import PRICE_ID as JACKET_PRICE, TAX_CODE as JACKET_TAX, jacket_quote, is_jacket

MARKER = "steel_crown_live_hat_v1"
JACKET_MARKER = "steel_crown_live_jacket_v1"
PRICE_ID = re.compile(r"price_[A-Za-z0-9]{10,200}")
ACCOUNT_ID = re.compile(r"acct_[A-Za-z0-9]{10,200}")
TAX_CODE = re.compile(r"txcd_[0-9]{8}")
SIG = re.compile(r"[a-f0-9]{64}")
MAX_WEBHOOK = 256 * 1024


def hold(message="Live payment needs review."):
    raise ProductionHold(message)


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def require(condition, reason="Live payment needs review."):
    if condition is not True:
        hold(reason)


def hat_quote(lines):
    try:
        quote = cart_quote(lines)
    except CheckoutError:
        hold("Invalid live cart.")
    require(all(line["product"] == "dad-hat" for line in quote["lines"]),
            "Only approved standard hats are eligible.")
    return quote


def _signed_fields(secret, sid, price_id, lines, method, shipping_cents, address):
    """No address or other PII in Stripe metadata; bind it cryptographically."""
    require(isinstance(secret, bytes) and len(secret) >= 32
            and matches(LIVE_SESSION, sid) and matches(PRICE_ID, price_id)
            and matches(METHOD, method) and type(shipping_cents) is int
            and 0 < shipping_cents < 10**7)
    jacket = is_jacket(lines)
    require((price_id==JACKET_PRICE)==jacket, "Live product price does not match the order.")
    quote = jacket_quote(lines) if jacket else hat_quote(lines)
    canonical_lines = [{k:v for k,v in line.items() if k not in ("unit_amount","subtotal")} for line in quote["lines"]] if jacket else sorted([
        {"product": "dad-hat", "color": line["color"], "quantity": line["quantity"]}
        for line in quote["lines"]], key=lambda x: x["color"])
    try:
        dest = {key: value.casefold() for key, value in full_destination(address).items()}
    except CheckoutError:
        hold("Invalid live shipping destination.")
    fields = {"sc_live_mode": JACKET_MARKER if jacket else MARKER, "sc_live_price": price_id,
              "sc_live_lines": json.dumps(canonical_lines, separators=(",", ":")),
              "sc_live_shipping": method, "sc_live_shipping_cents": str(shipping_cents)}
    payload = json.dumps([sid, fields, dest], sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode()
    fields["sc_live_signature"] = hmac.new(secret, b"stripe-live-plan-v1:" + payload,
                                           hashlib.sha256).hexdigest()
    return fields


def sign_checkout_plan(secret, sid, price_id, lines, shipping_method, shipping_cents, address):
    """For a server-owned, freshly cost-verified quote only; never sign raw client values."""
    return _signed_fields(secret, sid, price_id, lines, shipping_method, shipping_cents, address)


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
        if (session.get("metadata") or {}).get("sc_live_mode") not in {MARKER,JACKET_MARKER}:
            # Ignore payment links, membership payments and other live flows.
            return None
        return session["id"]
    except (stripe_sdk.StripeError, ValueError, TypeError, KeyError, AttributeError):
        hold("Invalid live webhook.")


def verify_paid_plan(session, line_items, price, *, secret, expected_price, expected_tax_code, jacket=False):
    """Check a Stripe-retrieved signed order, current product/price, and exact line items.

    The production contribution gate independently checks capture, refund and
    dispute flags, actual fees, and Printful costs immediately before writes.
    """
    try:
        require(matches(PRICE_ID, expected_price) and matches(TAX_CODE, expected_tax_code)
                and expected_tax_code != "txcd_00000000")
        sid, meta = session["id"], session["metadata"]
        require(matches(LIVE_SESSION, sid) and session["livemode"] is True
                and session["mode"] == "payment" and session["status"] == "complete"
                and session["payment_status"] == "paid" and session["currency"] == "usd"
                and meta["sc_live_mode"] == (JACKET_MARKER if jacket else MARKER) and meta["sc_live_price"] == expected_price)
        lines = json.loads(meta["sc_live_lines"])
        quote = jacket_quote(lines) if jacket else hat_quote(lines)
        unit=PRICES["team-jacket" if jacket else "dad-hat"]
        shipping = int(meta["sc_live_shipping_cents"])
        address = session["collected_information"]["shipping_details"]["address"]
        signed = _signed_fields(secret, sid, expected_price, lines, meta["sc_live_shipping"], shipping, address)
        require(matches(SIG, meta["sc_live_signature"])
                and all(isinstance(meta.get(key), str) and hmac.compare_digest(meta[key], val)
                        for key, val in signed.items()), "Live shipping or order signature changed.")
        require(price["id"] == expected_price and price["livemode"] is True
                and price["active"] is True and price["type"] == "one_time"
                and price["currency"] == "usd" and price["unit_amount"] == unit
                and price["tax_behavior"] == "exclusive" and price.get("custom_unit_amount") is None)
        product = price["product"]
        require(product["object"] == "product" and product["livemode"] is True
                and product["active"] is True and product["tax_code"] == expected_tax_code)
        require(line_items["has_more"] is False and isinstance(line_items["data"], list)
                and 0 < len(line_items["data"]) <= len(quote["lines"]))
        actual_count = 0
        item_tax = 0
        for line in line_items["data"]:
            qty = line["quantity"]
            require(type(qty) is int and qty > 0 and line["currency"] == "usd"
                    and line["price"]["id"] == expected_price and line["price"]["livemode"] is True
                    and line["amount_subtotal"] == qty * unit
                    and line["amount_discount"] == 0 and type(line["amount_tax"]) is int
                    and line["amount_tax"] >= 0 and line["amount_total"] ==
                    line["amount_subtotal"] + line["amount_tax"])
            actual_count += qty
            item_tax += line["amount_tax"]
        require(actual_count == quote["count"], "Live quantities changed.")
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
        return VerifiedPlan(session, lines, meta["sc_live_shipping"], shipping)
    except ProductionHold:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, CheckoutError):
        hold("Live payment or signed order data is incomplete.")


class ProductionStripeReader:
    """Live-only read adapter; no method creates a session or performs a write."""

    def __init__(self, env=None, client=None):
        self.env = os.environ if env is None else env
        key = self.env.get("STRIPE_LIVE_SECRET_KEY", "")
        self.account = self.env.get("STRIPE_LIVE_ACCOUNT_ID", "")
        self.hat_price = self.env.get("STRIPE_LIVE_HAT_PRICE_ID", "")
        self.hat_tax = self.env.get("STRIPE_LIVE_HAT_TAX_CODE", "")
        self.webhook = self.env.get("STRIPE_LIVE_WEBHOOK_SECRET", "")
        secret = self.env.get("SHOP_LIVE_PLAN_SECRET", "")
        require(self.env.get("SHOP_LIVE_PAYMENT_VERIFICATION") == "enabled"
                and isinstance(key, str) and key.startswith("rk_live_") and len(key) >= 24
                and matches(ACCOUNT_ID, self.account) and matches(PRICE_ID, self.hat_price)
                and self.hat_price != self.env.get("STRIPE_TEST_HAT_PRICE_ID")
                and matches(TAX_CODE, self.hat_tax) and self.hat_tax != "txcd_00000000"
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

    def verified_catalog(self, jacket=False):
        """Verify the release account, registration and exact live catalog before checkout."""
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
            price_id,tax,unit=(JACKET_PRICE,JACKET_TAX,PRICES["team-jacket"]) if jacket else (self.hat_price,self.hat_tax,PRICES["dad-hat"])
            price = api.prices.retrieve(price_id, {"expand": ["product"]}).to_dict()
            require(price["id"] == price_id and price["livemode"] is True
                    and price["active"] is True and price["type"] == "one_time"
                    and price["currency"] == "usd" and price["unit_amount"] == unit
                    and price["tax_behavior"] == "exclusive" and price.get("custom_unit_amount") is None)
            product = price["product"]
            require(product["object"] == "product" and product["livemode"] is True
                    and product["active"] is True and product["tax_code"] == tax)
            return price
        except ProductionHold:
            raise
        except (stripe_sdk.StripeError, OSError, ValueError, TypeError, KeyError, AttributeError):
            hold("Live Stripe catalog or tax verification unavailable.")

    def public_status(self, sid, *, jacket=False):
        """Read an attached public session from Stripe, never trust return URL fields.

        Return only the state and, for an open unpaid session, the same locked
        payment capability. A successful status read never confirms payment.
        """
        self._enabled()
        require(matches(LIVE_SESSION, sid), "Invalid live Checkout Session.")
        try:
            session = self.client.v1.checkout.sessions.retrieve(sid).to_dict()
            meta = session["metadata"]
            price_id = JACKET_PRICE if jacket else self.hat_price
            require(session["id"] == sid and session["object"] == "checkout.session"
                    and session["livemode"] is True and session["mode"] == "payment"
                    and session["currency"] == "usd" and session["ui_mode"] == "elements"
                    and meta["sc_live_mode"] == (JACKET_MARKER if jacket else MARKER)
                    and meta["sc_live_price"] == price_id)
            lines = json.loads(meta["sc_live_lines"])
            quote = jacket_quote(lines) if jacket else hat_quote(lines)
            shipping = int(meta["sc_live_shipping_cents"])
            address = session["collected_information"]["shipping_details"]["address"]
            signed = _signed_fields(self.secret, sid, price_id, lines,
                                    meta["sc_live_shipping"], shipping, address)
            require(all(isinstance(meta.get(k),str) and hmac.compare_digest(meta[k], v)
                        for k,v in signed.items()), "Live order signature changed.")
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
            mode = session["metadata"]["sc_live_mode"]
            require(session["id"] == sid and session["livemode"] is True
                    and session["payment_status"] == "paid" and mode in {MARKER, JACKET_MARKER})
            email = (session.get("customer_details") or {}).get("email") or session.get("customer_email") or ""
            return {"email": email, "lines": json.loads(session["metadata"]["sc_live_lines"]),
                    "total": session["amount_total"], "jacket": mode == JACKET_MARKER}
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
            jacket=session.get("metadata",{}).get("sc_live_mode")==JACKET_MARKER
            require(not jacket or self.env.get("SHOP_LIVE_PUBLIC_JACKETS")=="enabled",
                    "Standard jacket fulfillment is not released.")
            price=self.verified_catalog(jacket=True) if jacket else self.verified_catalog()
            items = api.checkout.sessions.line_items.list(sid, {"limit": 100}).to_dict()
            return verify_paid_plan(session, items, price, secret=self.secret,
                                    expected_price=JACKET_PRICE if jacket else self.hat_price, expected_tax_code=JACKET_TAX if jacket else self.hat_tax, jacket=jacket)
        except ProductionHold:
            raise
        except (stripe_sdk.StripeError, OSError, ValueError, TypeError, KeyError, AttributeError):
            hold("Live Stripe payment or tax verification unavailable.")

