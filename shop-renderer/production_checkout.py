"""Explicitly released live Checkout Session producer for approved hats.

Stripe Elements is required for server-only shipping detail updates. Do not
expose a checkout route until the Elements frontend, signed webhook, and durable
worker have been verified. No placeholder shipping options.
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
from named_jacket import FLAG as NAMED_FLAG, is_named, unnamed
from standard_jacket import PRICE_ID as JACKET_PRICE, is_jacket, jacket_quote, approved_jacket_items

RETURN_URL = "https://steel-crown-printful-preview.onrender.com/owner/live-pilot"
PUBLIC_RETURN = re.compile(r"https://steel-crown-printful-preview\.onrender\.com/shop/(?:hat-order|jacket-order)\?token=[0-9a-f]{32}\.[0-9a-f]{64}")

def _shipping_address(address):
    dest = full_destination(address)
    return {"country": "US", "state": dest["state_code"], "postal_code": dest["zip"],
            "city": dest["city"], "line1": dest["address1"], "line2": dest.get("address2", "")}

class ProductionCheckout:
    def __init__(self, reader, provider, shipping, approved, *, env=None, clock=time.time, art=None):
        self.art = art
        self.reader, self.provider, self.shipping, self.approved = reader, provider, shipping, approved
        self.env = os.environ if env is None else env
        self.clock = clock

    def create(self, lines, recipient_name, recipient_address, *, customer_email=None, max_total=None, return_url=RETURN_URL):
        """Return a client secret only after a locked, taxed shipping quote verifies.

        The caller must enforce origin, rate limits, request size and either owner authentication or a signed public
        checkout capability before calling this private method. It must never log
        the returned client secret or address.
        """
        require(self.env.get("SHOP_LIVE_CHECKOUT") == "enabled"
                and self.env.get("SHOP_LIVE_FULFILLMENT") == "enabled",
                "Live checkout is not released.")
        require(isinstance(recipient_name, str) and 1 <= len(recipient_name.strip()) <= 160
                and all(ord(c) >= 32 and ord(c) != 127 for c in recipient_name),
                "Recipient name is invalid.")
        require(customer_email is None or (isinstance(customer_email,str)
                and len(customer_email) <= 254 and re.fullmatch(r"[^\s@\x00-\x1f\x7f]+@[^\s@\x00-\x1f\x7f]+\.[^\s@\x00-\x1f\x7f]+",customer_email) is not None),
                "Enter a valid email address.")
        require(max_total is None or (type(max_total) is int and max_total > 0),
                "Invalid pilot limit.")
        require(return_url == RETURN_URL or (isinstance(return_url,str) and PUBLIC_RETURN.fullmatch(return_url) is not None),
                "Invalid checkout return URL.")
        sid, api, released = None, None, False
        try:
            jacket=is_jacket(lines)
            require(not jacket or self.env.get("SHOP_LIVE_PUBLIC_JACKETS")=="enabled",
                    "Standard jacket checkout is not released.")
            quote = jacket_quote(lines) if jacket else hat_quote(lines)
            if jacket:
                require(self.art is not None, "Jacket print files are not available.")
                require(not is_named(quote["lines"]) or self.env.get(NAMED_FLAG)=="enabled",
                        "Personalized jacket checkout is not released.")
                self.art.check(quote["lines"][0]["name"])
            address = _shipping_address(recipient_address)
            if jacket:
                self.reader.verified_catalog(jacket=True)
                # Lettering does not change Printful's price. The worker checks
                # the real personalized item again before creating an order.
                items=approved_jacket_items(unnamed(quote),self.provider.jacket_product())
                rate=self.shipping.rates_for(quote,full_destination(address))[0]
            else:
                self.reader.verified_catalog()
                items=approved_items(quote,self.provider.product(),self.approved)
                rate=self.shipping.full_quote(lines,address)[0]
            price_id=JACKET_PRICE if jacket else self.reader.hat_price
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
            if jacket: amount=cents(costs["shipping"])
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
            require(max_total is None or gross <= max_total, "Pilot spending limit exceeded.")
            fields = {"mode": "payment", "ui_mode": "elements",
                      "integration_identifier": "live_hat_elements_lzqmnxpr",
                      "return_url": return_url,
                      "allowed_payment_method_types": ["card"],
                      # Link also offers bank and Klarna payments. Fulfillment only
                      # accepts card charges, so such an order would be paid but held.
                      "wallet_options": {"link": {"display": "never"}},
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
                      "line_items": [{"price": price_id, "quantity": quote["count"]}]}
            if customer_email is not None:
                fields["customer_email"] = customer_email
                fields["payment_intent_data"] = {"receipt_email": customer_email}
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
            metadata = sign_checkout_plan(self.reader.secret, sid, price_id,
                                          lines, method, amount, address)
            updated = api.update(sid, {"metadata": metadata, "collected_information": {
                "shipping_details": {"address": address, "name": recipient_name.strip()}}},
                {"idempotency_key": "sc-live-hat-lock-" + nonce}).to_dict()
            # Verify the provider response before exposing the session secret.
            details = updated["collected_information"]["shipping_details"]
            signed = sign_checkout_plan(self.reader.secret, sid, price_id,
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
            require(max_total is None or updated["amount_total"] <= max_total,
                    "Pilot spending limit exceeded.")
            secret = updated["client_secret"]
            require(isinstance(secret, str) and secret.startswith(sid + "_secret_"),
                    "Live checkout secret was not verified.")
            released = True
            return {"session_id": sid, "client_secret": secret, "shipping": amount,
                    "subtotal": subtotal, "tax": tax, "total": updated["amount_total"]}
        except ProductionHold:
            raise
        except (stripe.StripeError, CheckoutError, KeyError, TypeError, ValueError, AttributeError, IndexError, OSError):
            hold("Live checkout could not be safely prepared.")
        finally:
            # Never expose a failed or over-limit session to the browser.
            # An ambiguous expiration still leaves the pilot slot locked.
            if not released and api is not None and isinstance(sid,str) and LIVE_SESSION.fullmatch(sid):
                try:
                    api.expire(sid)
                except Exception:
                    pass
