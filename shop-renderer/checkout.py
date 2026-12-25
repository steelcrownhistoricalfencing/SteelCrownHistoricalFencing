"""Test-only Stripe checkout. No live payments or fulfillment calls exist here."""
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import unicodedata
from collections import deque
import stripe as stripe_sdk

PRICE_VERSION = "v2"
PRICES = {"team-jacket": 6900, "dad-hat": 2700}
PRICE_SCHEDULES = {"v1": {"team-jacket": 6900, "dad-hat": 1950}, PRICE_VERSION: PRICES}


def session_price_version(session):
    # Existing Stripe-created sessions predate the price-version marker.
    # Never use arbitrary prices from the browser, including for old receipts.
    return (session.get("metadata") or {}).get("sc_price_version", "v1")
INTEGRATION_IDENTIFIER = "embedded_web_0001"
# Keep merchandise guest checkout simple. These per-session exclusions leave
# Stripe's dynamic selection enabled and do not change account-wide settings
# (which may later be used for memberships). Link's enrollment prompt is
# separately disabled with wallet_options.
MERCHANDISE_EXCLUSIONS = (
    "amazon_pay", "affirm", "afterpay_clearpay", "klarna", "cashapp",
    "wechat_pay", "crypto", "paypal", "us_bank_account", "zip",
)
PRICE_ENV = {"team-jacket": "STRIPE_TEST_JACKET_PRICE_ID", "dad-hat": "STRIPE_TEST_HAT_PRICE_ID"}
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


def cart_quote(items, price_version=PRICE_VERSION):
    if not isinstance(price_version, str) or price_version not in PRICE_SCHEDULES:
        raise CheckoutError(409, "Unknown checkout price schedule.")
    prices = PRICE_SCHEDULES[price_version]
    if not isinstance(items, list) or not 1 <= len(items) <= 10:
        raise CheckoutError(400, "Add between 1 and 10 cart lines.")
    lines, count, total, seen = [], 0, 0, set()
    for item in items:
        if not isinstance(item, dict):
            raise CheckoutError(400, "Invalid cart item.")
        product, qty = item.get("product"), item.get("quantity")
        if not isinstance(product, str) or product not in prices or type(qty) is not int or not 1 <= qty <= 5:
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
        subtotal = prices[product] * qty
        total += subtotal
        lines.append({"product": product, "quantity": qty, **spec,
                      "unit_amount": prices[product], "subtotal": subtotal})
    if count > 20:
        raise CheckoutError(400, "Limit the test cart to 20 items.")
    return {"lines": lines, "total": total, "currency": "usd", "count": count, "mode": "test_only"}


class StripeTest:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.secret = env.get("STRIPE_TEST_SECRET_KEY", "")
        self.public = env.get("STRIPE_TEST_PUBLISHABLE_KEY", "")
        self.webhook = env.get("STRIPE_TEST_WEBHOOK_SECRET", "")
        self.price_ids = {product: env.get(key, "") for product, key in PRICE_ENV.items()}
        self.client = None
        issues = self.configuration_issues()
        if issues:
            logging.getLogger(__name__).warning("Stripe sandbox configuration invalid: %s", ", ".join(issues))
        else:
            self.client = stripe_sdk.StripeClient(
                self.secret, stripe_version="2026-12-16.endive", max_network_retries=1,
                http_client=stripe_sdk.RequestsClient(timeout=18))

    def configuration_issues(self):
        # Names only: never disclose environment values or even partial credentials.
        issues = []
        for name, value, prefix in (
            ("STRIPE_TEST_SECRET_KEY", self.secret, "rk_test_"),
            ("STRIPE_TEST_PUBLISHABLE_KEY", self.public, "pk_test_"),
            ("STRIPE_TEST_WEBHOOK_SECRET", self.webhook, "whsec_"),
        ):
            if not value.startswith(prefix) or len(value) < 20:
                issues.append(name)
        for product, value in self.price_ids.items():
            if not re.fullmatch(r"price_[A-Za-z0-9]{10,200}", value):
                issues.append(PRICE_ENV[product])
        if len(set(self.price_ids.values())) != len(PRICES):
            issues.append("sandbox Price IDs must be distinct")
        return issues

    def connected(self):
        return not self.configuration_issues()

    def price_id(self, product):
        return self.price_ids[product]

    def review_page(self, after=None):
        """List complete sandbox Checkout Sessions for the private review queue."""
        if not self.connected() or self.client is None:
            raise CheckoutError(503, "Stripe test checkout is awaiting setup.")
        if after is not None and not valid_token(SESSION, after):
            raise CheckoutError(400, "Invalid review page.")
        params = {"status": "complete", "limit": 25}
        if after:
            params["starting_after"] = after
        try:
            result = self.client.v1.checkout.sessions.list(params).to_dict()
        except (stripe_sdk.StripeError, OSError, ValueError):
            raise CheckoutError(502, "Stripe review records are temporarily unavailable.") from None
        if (not isinstance(result, dict) or not isinstance(result.get("data"), list)
                or type(result.get("has_more")) is not bool
                or any(not isinstance(item, dict) or item.get("livemode") is not False
                       or not valid_token(SESSION, item.get("id")) for item in result["data"])):
            raise CheckoutError(502, "Stripe returned unexpected review records.")
        return result["data"], result["has_more"]

    def call(self, method, path, fields=None, key=None):
        if not self.connected() or self.client is None:
            raise CheckoutError(503, "Stripe test checkout is awaiting setup.")
        match = re.fullmatch(r"/v1/checkout/sessions/(cs_test_[A-Za-z0-9]{10,200})", path)
        try:
            options = {"idempotency_key": key} if key else None
            if method == "POST" and path == "/v1/checkout/sessions":
                # Verify the dedicated sandbox Price IDs against server-owned prices.
                for item in fields["line_items"]:
                    product = next((k for k,v in self.price_ids.items() if v == item["price"]), None)
                    price = self.client.v1.prices.retrieve(item["price"]).to_dict()
                    if (product is None or price.get("livemode") is not False or price.get("active") is not True
                            or price.get("currency") != "usd" or price.get("unit_amount") != PRICES[product]
                            or price.get("type") != "one_time"):
                        raise CheckoutError(409, "Sandbox catalog prices need review.")
                result = self.client.v1.checkout.sessions.create(fields, options=options)
            elif method == "GET" and match:
                result = self.client.v1.checkout.sessions.retrieve(match[1])
            elif method == "POST" and match:
                result = self.client.v1.checkout.sessions.update(match[1], fields, options=options)
            else:
                raise CheckoutError(400, "Invalid checkout session.")
            result = result.to_dict()
        except (stripe_sdk.StripeError, OSError, ValueError):
            # Never echo Stripe's raw errors, keys, or customer data.
            raise CheckoutError(502, "Stripe test checkout is temporarily unavailable. Try again.") from None
        if not isinstance(result, dict) or result.get("livemode") is not False:
            raise CheckoutError(502, "Stripe returned an unexpected non-test response.")
        return result


class Checkout:
    def __init__(self, renderer, stripe=None, clock=time.time, shipping_form=None):
        self.renderer = renderer
        self.stripe = stripe or StripeTest()
        self.clock = clock
        self.lock = threading.Lock()
        self.requests = deque()
        self.status_requests = deque()
        self.shipping_lock = threading.Lock()
        # Bound by the WSGI factory to the sandbox-only review worker.
        self.automatic_review = None
        self.shipping_form = (os.environ.get("STRIPE_TEST_SHIPPING_FORM") == "1"
                              if shipping_form is None else shipping_form)

    def config(self):
        connected = self.stripe.connected()
        response = {"mode": "test_only", "connected": connected, "prices": PRICES}
        if connected:
            response["publishable_key"] = self.stripe.public
            if self.shipping_form:
                response["shipping_form"] = True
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

    def create(self, data, origin, shipping_form=False):
        if shipping_form and not self.shipping_form:
            raise CheckoutError(503, "Shipping checkout testing is not enabled.")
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
                  "integration_identifier": INTEGRATION_IDENTIFIER,
                  "return_url": origin + "/shop/checkout/?session_id={CHECKOUT_SESSION_ID}",
                  # Keep dynamic payment methods; exclude the less relevant
                  # or asynchronous methods for this merchandise sandbox.
                  "excluded_payment_method_types": list(MERCHANDISE_EXCLUSIONS),
                  "wallet_options": {"link": {"display": "never"}},
                  "adaptive_pricing": {"enabled": False},
                  "automatic_tax": {"enabled": False},
                  "metadata": {"sc_mode": MARKER, "sc_access": digest(token),
                               "sc_total": str(quote["total"]), "sc_attempt": attempt,
                               "sc_price_version": PRICE_VERSION},
                  "line_items": []}
        if shipping_form:
            from shipping_checkout import form_fields, FORM_MARKER
            fields.update(form_fields())
            fields["metadata"]["sc_shipping_mode"] = FORM_MARKER
        for i, line in enumerate(quote["lines"]):
            # The exact size and name/color are carried in server-validated
            # metadata, never in the browser-supplied price or production orders.
            spec = {k: v for k, v in line.items() if k not in {"unit_amount", "subtotal"}}
            fields["line_items"].append({"price": self.stripe.price_id(line["product"]),
                                         "quantity": line["quantity"]})
            fields["metadata"][f"sc_line_{i}"] = json.dumps(spec, ensure_ascii=False, separators=(",", ":"))
        session = self.stripe.call("POST", "/v1/checkout/sessions", fields,
                                   ("sc-form-" if shipping_form else "sc-checkout-") + digest(token + attempt))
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
        from shipping_checkout import is_form, verify_form
        if is_form(session):
            paid = session.get("status") == "complete" and session.get("payment_status") == "paid"
            return verify_form(session, self.stripe.webhook, paid)
        metadata = session.get("metadata") or {}
        total = session.get("amount_total")
        if not (metadata.get("sc_mode") == MARKER and type(total) is int and total > 0
                and session.get("currency") == "usd" and session.get("amount_subtotal") == total
                and metadata.get("sc_total") == str(total)):
            return False
        try:
            lines = [json.loads(metadata[key]) for key in sorted(metadata)
                     if re.fullmatch(r"sc_line_[0-9]", key)]
            return cart_quote(lines, session_price_version(session))["total"] == total
        except (ValueError, TypeError, CheckoutError):
            return False

    def record_verified_paid(self, session):
        """Record only a provider-retrieved, verified paid test session.

        Shared by signed webhook and possession-authorized checkout return.
        The metadata write is deterministic and cannot charge or fulfill.
        """
        if (not valid_token(SESSION, session.get("id")) or session.get("livemode") is not False
                or session.get("status") != "complete" or session.get("payment_status") != "paid"
                or not self.check_amount(session)):
            raise CheckoutError(409, "Test checkout payment could not be verified.")
        meta = session["metadata"]
        if meta.get("sc_test_recorded") == "1":
            return session
        lines = [json.loads(meta[key]) for key in sorted(meta)
                 if re.fullmatch(r"sc_line_[0-9]", key)]
        artwork = ("jacket_production_art_required" if any(
            line["product"] == "team-jacket" and line.get("name") for line in lines)
            else "jacket_template_review_required" if any(
                line["product"] == "team-jacket" for line in lines)
            else "hat_synced_art_review_required")
        fields = {"sc_test_recorded": "1",
                  "sc_draft_ref": "sc-" + digest(session["id"])[:24],
                  "sc_fulfillment": "sandbox_review_only", "sc_artwork": artwork}
        updated = self.stripe.call("POST", "/v1/checkout/sessions/" + session["id"],
                                   {"metadata": fields}, "sc-test-record-" + session["id"])
        if (updated.get("id") != session["id"] or updated.get("livemode") is not False
                or updated.get("status") != "complete" or updated.get("payment_status") != "paid"
                or not self.check_amount(updated)
                or any((updated.get("metadata") or {}).get(k) != v for k,v in fields.items())):
            raise CheckoutError(409, "Test checkout record could not be verified.")
        return updated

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
        from shipping_checkout import is_form
        if paid and is_form(session):
            # Stripe may deliver webhooks late (e.g. while the free server
            # wakes). A customer return with its original access token can
            # recover the same verified sandbox record via trusted Stripe API.
            # Never trust a payment status or address sent by the browser.
            missing = meta.get("sc_test_recorded") != "1"
            if missing:
                session = self.record_verified_paid(session)
                meta = session["metadata"]
            if self.automatic_review is not None and (missing or meta.get("sc_review_state", "queued") == "queued"):
                try:
                    self.automatic_review(session["id"])
                except CheckoutError:
                    # Payment is already durably recorded. Provider retry or
                    # owner intervention must not show a payment failure.
                    logging.getLogger(__name__).warning("Sandbox review recovery needs a retry")
        return {"mode": "test_only", "status": session.get("status"), "paid": paid,
                "recorded": paid and meta.get("sc_test_recorded") == "1", "total": session["amount_total"]}

    def webhook(self, raw, signature):
        if not self.stripe.connected():
            raise CheckoutError(503, "Stripe test checkout is awaiting setup.")
        try:
            # Use Stripe's official helper on the untouched request body.
            event = stripe_sdk.Webhook.construct_event(raw, signature, self.stripe.webhook,
                                                        tolerance=300).to_dict()
        except (stripe_sdk.SignatureVerificationError, ValueError, TypeError, AttributeError):
            raise CheckoutError(400, "Invalid webhook signature or payload.") from None
        if not isinstance(event, dict) or event.get("livemode") is not False:
            raise CheckoutError(400, "Only Stripe test events are accepted.")
        if event.get("type") not in {"checkout.session.completed", "checkout.session.async_payment_succeeded",
                                  "checkout.session.async_payment_failed", "checkout.session.expired"}:
            return {"received": True}
        obj = event.get("data", {}).get("object", {})
        if (obj.get("metadata") or {}).get("sc_mode") != MARKER:
            return {"received": True}
        session = self.verified(obj.get("id"))
        if not self.check_amount(session):
            raise CheckoutError(409, "Test checkout amount mismatch.")
        if session.get("status") == "complete" and session.get("payment_status") == "paid":
            session = self.record_verified_paid(session)
            from shipping_checkout import is_form
            if (self.automatic_review is not None and is_form(session)
                    and event.get("type") in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}):
                # The marker is durable before we attempt the simulation. A
                # webhook retry can resume after an interrupted processing run.
                self.automatic_review(session["id"])
        return {"received": True}
