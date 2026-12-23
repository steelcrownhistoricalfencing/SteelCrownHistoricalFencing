"""Test-only Stripe checkout. No live payments or fulfillment calls exist here."""
import hashlib
import hmac
import json
import os
import re
import threading
import time
import unicodedata
from collections import deque
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import URLError

PRICES = {"team-jacket": 6900, "dad-hat": 1950}
NAMES = {"team-jacket": "Steel Crown Team Jacket", "dad-hat": "Steel Crown Dad Hat"}
SIZES = ("XS", "S", "M", "L", "XL", "2XL", "3XL")
COLORS = ("Black", "Dark Grey")
SESSION = re.compile(r"cs_test_[A-Za-z0-9]{10,200}")
ACCESS = re.compile(r"[0-9a-f]{64}")
ATTEMPT = re.compile(r"[0-9a-f]{32}")
PREVIEW = re.compile(r"[A-Za-z0-9_-]{32}")
MARKER = "steel_crown_test_v1"
ORIGINS = {"https://steelcrownhistoricalfencing.com", "https://www.steelcrownhistoricalfencing.com"}


class CheckoutError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def valid_token(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def normalized_name(value):
    if not isinstance(value, str) or len(value) > 80:
        raise CheckoutError(400, "Invalid jacket lettering.")
    value = " ".join(unicodedata.normalize("NFC", value).upper().split())
    if len(value) > 18 or (value and (not value[0].isalpha() or any(
        not (c.isalpha() or unicodedata.category(c).startswith("M") or c in " .'-’") for c in value
    ))):
        raise CheckoutError(400, "Invalid jacket lettering.")
    return value


def cart_quote(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 10:
        raise CheckoutError(400, "Add between 1 and 10 cart lines.")
    lines, count, total, seen = [], 0, 0, set()
    for item in items:
        if not isinstance(item, dict):
            raise CheckoutError(400, "Invalid cart item.")
        product, qty = item.get("product"), item.get("quantity")
        if not isinstance(product, str) or product not in PRICES or type(qty) is not int or not 1 <= qty <= 5:
            raise CheckoutError(400, "Invalid product or quantity.")
        if product == "team-jacket":
            if set(item) != {"product", "quantity", "size", "name", "preview_id"} or item["size"] not in SIZES:
                raise CheckoutError(400, "Choose a valid jacket size.")
            name = normalized_name(item["name"])
            preview = item["preview_id"]
            if not isinstance(preview, str) or (preview and not valid_token(PREVIEW, preview)) or (name and not preview):
                raise CheckoutError(400, "Generate a personalized jacket preview first.")
            spec = {"size": item["size"], "name": name, "preview_id": preview}
            identity = (product, item["size"], name)
        else:
            if set(item) != {"product", "quantity", "color"} or item["color"] not in COLORS:
                raise CheckoutError(400, "Choose a valid hat color.")
            spec = {"color": item["color"]}
            identity = (product, item["color"])
        if identity in seen:
            raise CheckoutError(400, "Combine duplicate cart lines.")
        seen.add(identity)
        count += qty
        subtotal = PRICES[product] * qty
        total += subtotal
        lines.append({"product": product, "quantity": qty, **spec,
                      "unit_amount": PRICES[product], "subtotal": subtotal})
    if count > 20:
        raise CheckoutError(400, "Limit the test cart to 20 items.")
    return {"lines": lines, "total": total, "currency": "usd", "count": count, "mode": "test_only"}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class StripeTest:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.secret = env.get("STRIPE_TEST_SECRET_KEY", "")
        self.public = env.get("STRIPE_TEST_PUBLISHABLE_KEY", "")
        self.webhook = env.get("STRIPE_TEST_WEBHOOK_SECRET", "")

    def connected(self):
        return (self.secret.startswith(("sk_test_", "rk_test_"))
                and self.public.startswith("pk_test_") and self.webhook.startswith("whsec_")
                and min(len(self.secret), len(self.public), len(self.webhook)) >= 20)

    def call(self, method, path, fields=None, key=None):
        if not self.connected():
            raise CheckoutError(503, "Stripe test checkout is awaiting setup.")
        if path != "/v1/checkout/sessions" and not re.fullmatch(
                r"/v1/checkout/sessions/cs_test_[A-Za-z0-9]{10,200}", path):
            raise CheckoutError(400, "Invalid checkout session.")
        headers = {"Authorization": "Bearer " + self.secret,
                   "Stripe-Version": "2026-12-16.endive", "Accept": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        if fields is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = Request("https://api.stripe.com" + path, headers=headers, method=method,
                      data=urlencode(fields).encode() if fields is not None else None)
        try:
            with build_opener(NoRedirect()).open(req, timeout=20) as response:
                result = json.loads(response.read(1024 * 1024))
        except (URLError, OSError, ValueError):
            # Never echo Stripe's raw errors, headers, secrets or customer data.
            raise CheckoutError(502, "Stripe test checkout is temporarily unavailable. Try again.") from None
        if not isinstance(result, dict) or result.get("livemode") is not False:
            raise CheckoutError(502, "Stripe returned an unexpected non-test response.")
        return result


class Checkout:
    def __init__(self, renderer, stripe=None, clock=time.time):
        self.renderer = renderer
        self.stripe = stripe or StripeTest()
        self.clock = clock
        self.lock = threading.Lock()
        self.requests = deque()
        self.status_requests = deque()

    def config(self):
        connected = self.stripe.connected()
        response = {"mode": "test_only", "connected": connected, "prices": PRICES}
        if connected:
            response["publishable_key"] = self.stripe.public
        return response

    def quote(self, data):
        if not isinstance(data, dict) or set(data) != {"items"}:
            raise CheckoutError(400, "Invalid cart request.")
        return cart_quote(data["items"])

    def limit(self, status=False):
        now = self.clock()
        requests = self.status_requests if status else self.requests
        with self.lock:
            while requests and now - requests[0] >= 300:
                requests.popleft()
            if len(requests) >= (120 if status else 40):
                raise CheckoutError(429, "Test checkout is busy. Try again in a few minutes.")
            requests.append(now)

    def create(self, data, origin):
        if not self.stripe.connected():
            raise CheckoutError(503, "Stripe test checkout is awaiting setup.")
        if origin not in ORIGINS or not isinstance(data, dict) or set(data) != {"items", "access_token", "attempt"}:
            raise CheckoutError(400, "Invalid checkout request.")
        token, attempt = data["access_token"], data["attempt"]
        if not valid_token(ACCESS, token) or not valid_token(ATTEMPT, attempt):
            raise CheckoutError(400, "Invalid checkout attempt.")
        quote = cart_quote(data["items"])
        for line in quote["lines"]:
            if line["product"] == "team-jacket" and line["name"]:
                if not self.renderer.approved_preview(line["size"], line["name"], line["preview_id"]):
                    raise CheckoutError(409, "Your personalized preview has expired. Re-create it and replace that cart item.")
        self.limit()
        fields = {"mode": "payment", "ui_mode": "embedded_page",
                  "return_url": origin + "/shop/checkout/?session_id={CHECKOUT_SESSION_ID}",
                  "payment_method_types[0]": "card",
                  "adaptive_pricing[enabled]": "false",
                  "automatic_tax[enabled]": "false",
                  "metadata[sc_mode]": MARKER,
                  "metadata[sc_access]": digest(token),
                  "metadata[sc_total]": str(quote["total"]),
                  "metadata[sc_attempt]": attempt}
        for i, line in enumerate(quote["lines"]):
            p = f"line_items[{i}]"
            label = line.get("size", line.get("color"))
            # The intended personalization travels with the test session.
            # It is not used to authorize a production print.
            spec = {k: v for k, v in line.items() if k not in {"unit_amount", "subtotal"}}
            fields.update({f"{p}[quantity]": str(line["quantity"]),
                           f"{p}[price_data][currency]": "usd",
                           f"{p}[price_data][unit_amount]": str(line["unit_amount"]),
                           f"{p}[price_data][product_data][name]": NAMES[line["product"]] + " — " + label,
                           f"metadata[sc_line_{i}]": json.dumps(spec, ensure_ascii=False, separators=(",", ":"))})
        session = self.stripe.call("POST", "/v1/checkout/sessions", fields,
                                   "sc-checkout-" + digest(token + attempt))
        sid, secret = session.get("id"), session.get("client_secret")
        if (not valid_token(SESSION, sid) or not isinstance(secret, str)
                or not secret.startswith(sid + "_secret_") or session.get("livemode") is not False
                or session.get("status") != "open" or session.get("amount_total") != quote["total"]):
            raise CheckoutError(409, "Checkout could not be opened. Start a new test attempt.")
        return {"session_id": sid, "client_secret": secret}

    def verified(self, sid):
        if not valid_token(SESSION, sid):
            raise CheckoutError(400, "Invalid test checkout session.")
        session = self.stripe.call("GET", "/v1/checkout/sessions/" + sid)
        if session.get("id") != sid or session.get("livemode") is not False:
            raise CheckoutError(502, "Unexpected checkout session.")
        return session

    def check_amount(self, session):
        metadata = session.get("metadata") or {}
        total = session.get("amount_total")
        return (metadata.get("sc_mode") == MARKER and type(total) is int and total > 0
                and session.get("currency") == "usd" and session.get("amount_subtotal") == total
                and metadata.get("sc_total") == str(total))

    def status(self, data):
        if not isinstance(data, dict) or set(data) != {"session_id", "access_token"} or not valid_token(ACCESS, data["access_token"]):
            raise CheckoutError(400, "Invalid checkout reference.")
        self.limit(status=True)
        session = self.verified(data["session_id"])
        meta = session.get("metadata") or {}
        if not self.check_amount(session) or not hmac.compare_digest(
                str(meta.get("sc_access", "")), digest(data["access_token"])):
            raise CheckoutError(403, "This test checkout is not available in this tab.")
        paid = session.get("payment_status") == "paid" and session.get("status") == "complete"
        return {"mode": "test_only", "status": session.get("status"), "paid": paid,
                "recorded": paid and meta.get("sc_test_recorded") == "1", "total": session["amount_total"]}

    def webhook(self, raw, signature):
        if not self.stripe.connected():
            raise CheckoutError(503, "Stripe test checkout is awaiting setup.")
        try:
            parts = [pair.split("=", 1) for pair in signature.split(",")]
            timestamps = [v for k, v in parts if k == "t"]
            signatures = [v for k, v in parts if k == "v1"]
            if len(timestamps) != 1 or abs(self.clock() - int(timestamps[0])) > 300:
                raise ValueError()
            expected = hmac.new(self.stripe.webhook.encode(), timestamps[0].encode() + b"." + raw,
                                hashlib.sha256).hexdigest()
            if not any(hmac.compare_digest(expected, s) for s in signatures):
                raise ValueError()
            event = json.loads(raw)
        except (ValueError, TypeError, AttributeError):
            raise CheckoutError(400, "Invalid webhook signature or payload.") from None
        if not isinstance(event, dict) or event.get("livemode") is not False:
            raise CheckoutError(400, "Only Stripe test events are accepted.")
        if event.get("type") not in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
            return {"received": True}
        obj = event.get("data", {}).get("object", {})
        if (obj.get("metadata") or {}).get("sc_mode") != MARKER:
            return {"received": True}
        session = self.verified(obj.get("id"))
        if not self.check_amount(session):
            raise CheckoutError(409, "Test checkout amount mismatch.")
        if session.get("status") == "complete" and session.get("payment_status") == "paid":
            if (session.get("metadata") or {}).get("sc_test_recorded") != "1":
                # The only post-payment mutation is an idempotent test record
                # in Stripe. No Printful order, shipment, email or live charge.
                self.stripe.call("POST", "/v1/checkout/sessions/" + session["id"],
                                 {"metadata[sc_test_recorded]": "1"},
                                 "sc-test-record-" + session["id"])
        return {"received": True}
