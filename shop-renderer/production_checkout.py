"""Private, explicitly released live Checkout Session producer for approved hats.

Stripe Elements is required for server-only shipping detail updates. Do not
expose a checkout route until the Elements frontend, signed webhook, durable
worker, and owner pilot have been verified. No placeholder shipping options.
"""
import hmac
import os
import re
import time
import uuid

import stripe

from checkout import CheckoutError
from cost_review import card_fee_estimate, cents
from production_orders import LIVE_SESSION, approved_items
from production_payment import hat_quote, hold, require, sign_checkout_plan
from production_preflight import ProductionHold
from shipping import METHOD, full_destination

RETURN_URL = "https://steelcrownhistoricalfencing.com/shop/checkout/?session_id={CHECKOUT_SESSION_ID}"

def _shipping_address(address):
    dest = full_destination(address)
    return {"country": "US", "state": dest["state_code"], "postal_code": dest["zip"],
            "city": dest["city"], "line1": dest["address1"], "line2": dest.get("address2", "")}

class ProductionCheckout:
    def __init__(self, reader, provider, shipping, approved, *, env=None, clock=time.time):
        self.reader, self.provider, self.shipping, self.approved = reader, provider, shipping, approved
        self.env = os.environ if env is None else env
        self.clock = clock

    def create(self, lines, recipient_name, recipient_address):
        """Return a client secret only after a locked, taxed shipping quote verifies.

        The caller must enforce origin, rate limits, request size and owner-pilot
        authentication before calling this private method. It must never log
        the returned client secret or address.
        """
        require(self.env.get("SHOP_LIVE_CHECKOUT") == "enabled"
                and self.env.get("SHOP_LIVE_FULFILLMENT") == "enabled",
                "Live checkout is not released.")
        require(isinstance(recipient_name, str) and 1 <= len(recipient_name.strip()) <= 160
                and all(ord(c) >= 32 and ord(c) != 127 for c in recipient_name),
                "Recipient name is invalid.")
        sid = None
        try:
            quote = hat_quote(lines)
            address = _shipping_address(recipient_address)
            self.reader.verified_catalog()
            items = approved_items(quote, self.provider.product(), self.approved)
            rate = self.shipping.full_quote(lines, address)[0]
            amount, method, name = rate["amount"], rate["id"], rate["name"]
            require(type(amount) is int and 0 < amount < 10**7
                    and isinstance(method, str) and METHOD.fullmatch(method) is not None
                    and isinstance(name, str) and 1 <= len(name) <= 120,
                    "Live shipping rate is invalid.")
            result = self.provider.estimate({
                "recipient": {**full_destination(address), "name": "Steel Crown estimate"},
                "shipping": method, "items": items})
            costs = result["costs"]
            total = cents(costs["total"])
            require(costs["currency"] == "USD" and 0 < amount <= total
                    and cents(costs["shipping"]) == amount,
                    "Live Printful costs or shipping changed.")
            subtotal = quote["total"]
            # Include a conservative allowance for card fees + tax computation.
            # The exact captured fee and actual provider cost are independently
            # checked by the production worker before any fulfillment write.
            gross = subtotal + amount
            require(gross - total - card_fee_estimate(gross) - (gross + 99)//100 - 100 > 0,
                    "Projected contribution is insufficient.")
            fields = {"mode": "payment", "ui_mode": "elements",
                      "return_url": RETURN_URL,
                      "allowed_payment_method_types": ["card"],
                      "adaptive_pricing": {"enabled": False},
                      "allow_promotion_codes": False,
                      "automatic_tax": {"enabled": True},
                      "shipping_address_collection": {"allowed_countries": ["US"]},
                      "permissions": {"update_shipping_details": "server_only"},
                      "shipping_options": [{"shipping_rate_data": {
                          "display_name": name[:100], "type": "fixed_amount",
                          "fixed_amount": {"currency": "usd", "amount": amount},
                          "tax_behavior": "exclusive", "tax_code": "txcd_92010001"}}],
                      "expires_at": int(self.clock()) + 3600,
                      "line_items": [{"price": self.reader.hat_price, "quantity": quote["count"]}]}
            api = self.reader.client.v1.checkout.sessions
            nonce = uuid.uuid4().hex
            session = api.create(fields, {"idempotency_key": "sc-live-hat-" + nonce}).to_dict()
            sid = session["id"]
            require(isinstance(sid, str) and LIVE_SESSION.fullmatch(sid) is not None
                    and session["livemode"] is True and session["status"] == "open"
                    and session["payment_status"] == "unpaid"
                    and session["ui_mode"] == "elements"
                    and session["permissions"]["update_shipping_details"] == "server_only"
                    and session["amount_subtotal"] == subtotal,
                    "Live Checkout Session was not created with locked shipping.")
            metadata = sign_checkout_plan(self.reader.secret, sid, self.reader.hat_price,
                                          lines, method, amount, address)
            updated = api.update(sid, {"metadata": metadata, "collected_information": {
                "shipping_details": {"address": address, "name": recipient_name.strip()}}},
                {"idempotency_key": "sc-live-hat-lock-" + nonce}).to_dict()
            # Verify the provider response before exposing the session secret.
            details = updated["collected_information"]["shipping_details"]
            signed = sign_checkout_plan(self.reader.secret, sid, self.reader.hat_price,
                                        lines, method, amount, details["address"])
            require(updated["id"] == sid and updated["livemode"] is True
                    and updated["status"] == "open" and updated["payment_status"] == "unpaid"
                    and updated["permissions"]["update_shipping_details"] == "server_only"
                    and details["name"] == recipient_name.strip()
                    and all(isinstance(updated["metadata"].get(k), str)
                            and hmac.compare_digest(updated["metadata"][k], v)
                            for k, v in signed.items()), "Shipping lock could not be verified.")
            tax = updated["total_details"]["amount_tax"]
            require(updated["automatic_tax"]["enabled"] is True
                    and updated["automatic_tax"]["status"] == "complete"
                    and type(tax) is int and tax >= 0
                    and (address["state"] != "NC" or tax > 0)
                    and updated["amount_subtotal"] == subtotal
                    and updated["total_details"]["amount_discount"] == 0
                    and updated["total_details"]["amount_shipping"] == amount
                    and updated["amount_total"] == gross + tax,
                    "Live tax and shipping totals could not be verified.")
            secret = updated["client_secret"]
            require(isinstance(secret, str) and secret.startswith(sid + "_secret_"),
                    "Live checkout secret was not verified.")
            return {"session_id": sid, "client_secret": secret, "shipping": amount,
                    "subtotal": subtotal, "tax": tax, "total": updated["amount_total"]}
        except ProductionHold:
            raise
        except (stripe.StripeError, CheckoutError, KeyError, TypeError, ValueError, AttributeError, IndexError, OSError):
            hold("Live checkout could not be safely prepared.")
