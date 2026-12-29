"""Public checkout for the whole cart, and customers' order pages.

The website posts the cart here. Every price, name and product is checked against
live_catalog.py. An expiring keyed form token and a durable single-use claim
prevent a repeated form post from creating extra sessions. No card data, email or
delivery address is stored locally.
"""
import hashlib
import hmac
import json
import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit

from checkout import CheckoutError, digest, normalized_name
from checkout_page import payment_page
from named_jacket import VERSION
from owner_review import esc
from production_checkout import ProductionCheckout
from production_orders import LIVE_SESSION
from shipping import STATES, full_destination
from storefront import CONTACT_LINK, ORIGIN, POLICIES, SHOP, SITE, items_card, page

CHECKOUT_PATH = "/shop/checkout"
STATUS_PATH = "/shop/order"
CATALOG_PATH = "/api/shop"
SITE_ORIGINS = {SITE, SITE.replace("https://", "https://www."), ORIGIN}
FORM_RE = re.compile(r"([0-9a-f]{32})\.([0-9]{1,12})\.([0-9a-f]{64})")
STATUS_RE = re.compile(r"([0-9a-f]{32})\.([0-9a-f]{64})")
FORM_SECONDS = 1800
HOURLY_MAX = 12
DAILY_MAX = 36
FIELDS = {"csrf", "cart", "name", "email", "line1", "line2", "city", "state", "postal_code"}


def signature(secret, text):
    return hmac.new(secret, text.encode(), hashlib.sha256).hexdigest()


class PublicSlots:
    def __init__(self, ledger):
        self.ledger = ledger
        with ledger.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS public_hat_checkouts(
                nonce TEXT PRIMARY KEY, created_at INTEGER NOT NULL, session_id TEXT UNIQUE)""")

    def reserve(self, nonce, now):
        with self.ledger.transaction() as db:
            if db.execute("SELECT 1 FROM public_hat_checkouts WHERE nonce=?", (nonce,)).fetchone():
                return "duplicate"
            hour, day = db.execute("""SELECT
                COUNT(CASE WHEN created_at>=? THEN 1 END),COUNT(*)
                FROM public_hat_checkouts WHERE created_at>=?""", (now-3600, now-86400)).fetchone()
            if hour >= HOURLY_MAX or day >= DAILY_MAX:
                return "limited"
            db.execute("INSERT INTO public_hat_checkouts VALUES (?,?,NULL)", (nonce, now))
            return "reserved"

    def attach(self, nonce, sid):
        if not isinstance(sid, str) or not LIVE_SESSION.fullmatch(sid):
            raise ValueError("Invalid session")
        with self.ledger.transaction() as db:
            if db.execute("""UPDATE public_hat_checkouts SET session_id=?
                        WHERE nonce=? AND session_id IS NULL""", (sid, nonce)).rowcount != 1:
                raise ValueError("Invalid checkout reservation")

    def nonce(self, sid):
        with self.ledger.transaction() as db:
            row = db.execute("SELECT nonce FROM public_hat_checkouts WHERE session_id=?", (sid,)).fetchone()
        return row[0] if row else None

    def status(self, nonce):
        with self.ledger.transaction() as db:
            row = db.execute("SELECT session_id FROM public_hat_checkouts WHERE nonce=?", (nonce,)).fetchone()
            if row is None:
                return None, None
            if row[0] is None:
                return "reserved", None
            queued = db.execute("SELECT state FROM live_payment_queue WHERE session_id=?", (row[0],)).fetchone()
            return (queued[0] if queued else "awaiting_payment"), row[0]


def status_token(secret, nonce):
    return nonce + "." + signature(secret, "public-status:" + nonce)


def approval(secret, name):
    """Proof that a preview of this name was shown. Changing the artwork voids it."""
    return signature(secret, f"approved-name:{VERSION}:{name}")


def order_form(token, cart, cards):
    def field(name, label, autocomplete, maxlen=160, kind="text", required=True, extra=""):
        return (f'<div class="field"><label for="{name}">{label}{"" if required else " <span class=optional>(optional)</span>"}</label>'
                f'<input id="{name}" name="{name}" type="{kind}" autocomplete="{autocomplete}" maxlength="{maxlen}" {extra} {"required" if required else ""}></div>')
    states = "".join(f"<option>{s}</option>" for s in sorted(STATES))
    named = any(card["name"] for card in cards)
    note = ("<p><strong>Check the spelling.</strong> Names are printed exactly as shown, and named items can't be returned.</p>" if named else "")
    return page("Where should we send it?",
        items_card(cards, footer=note + f'<p><a href="{SHOP}cart/">Change your cart</a></p>')
        + f'<form class="card" method="post" action="{CHECKOUT_PATH}">'
        f'<input type="hidden" name="csrf" value="{esc(token)}"><input type="hidden" name="cart" value="{esc(cart)}">'
        + field("name", "Full name", "shipping name")
        + field("email", "Email", "email", 254, "email")
        + field("line1", "Street address", "shipping address-line1")
        + field("line2", "Apartment or suite", "shipping address-line2", required=False)
        + field("city", "City", "shipping address-level2", 80)
        + f'<div class="row"><div class="field"><label for="state">State</label><select required id="state" name="state" autocomplete="shipping address-level1"><option value="">Choose</option>{states}</select></div>'
        + field("postal_code", "ZIP code", "shipping postal-code", 10, extra='inputmode="numeric" pattern="[0-9]{5}(-[0-9]{4})?" title="Five digits, like 28202"')
        + '</div><button class="button">Continue to payment</button>'
        "<p class=\"small\">We ship within the United States. You'll see shipping, sales tax and the final total before you pay. "
        f'Your card details go straight to Stripe. <a href="{POLICIES}">Shipping, returns and privacy</a></p></form>', step=0)


class PublicShop:
    def __init__(self, runtime, *, clock=time.time, producer=ProductionCheckout, photos=None):
        self.runtime, self.clock, self.producer = runtime, clock, producer
        self.photos = photos or (lambda name: None)

    def open(self):
        """Everything needed to take an order, whichever products are on sale."""
        env = self.runtime.env
        if not (env.get("SHOP_LIVE_CHECKOUT") == "enabled" and self.runtime.enabled()
                and re.fullmatch(r"pk_live_[A-Za-z0-9_]{16,}", env.get("STRIPE_LIVE_PUBLISHABLE_KEY", ""))):
            return False
        try:
            queue = self.runtime.queue
            # Pause new purchases when an existing paid order needs reconciliation.
            counts = queue.status_counts() if queue is not None else {"review_required": 1}
            return not (counts.get("review_required", 0) or counts.get("reconcile_required", 0))
        except Exception:
            return False

    def catalog(self):
        return {"products": self.runtime.catalog.public(self.open())}

    def approve(self, name):
        queue = self.runtime.queue
        return approval(queue.reader.secret, name) if queue is not None and name else None

    def _cards(self, lines):
        cards = [self.runtime.catalog.card(line) for line in lines]
        for card in cards:
            card["photo"] = (self.photos(card["name"]) if card["names"] else None) or card["photo"]
        return cards

    def _received_cart(self, raw, secret):
        """The website's cart as checked order lines. Names need a preview's approval."""
        try:
            items = json.loads(raw)
            lines = [{k: item[k] for k in ("product", "variant", "name", "quantity")} for item in items]
            for line in lines:
                line["name"] = normalized_name(line["name"])
        except (ValueError, TypeError, KeyError):
            raise CheckoutError(400, "Your cart couldn't be read. Please add your items again.") from None
        quote = self.runtime.catalog.quote(lines)
        self.runtime.catalog.require_on_sale(quote)
        for item, line in zip(items, lines):
            given = item.get("approval")
            if line["name"] and not (isinstance(given, str) and hmac.compare_digest(given.encode(), approval(secret, line["name"]).encode())):
                raise CheckoutError(409, f"Please preview “{line['name']}” again on the jacket page before you order.")
        return lines

    def _form_token(self, secret, cart):
        nonce, now = secrets.token_hex(16), int(self.clock())
        return f"{nonce}.{now}.{signature(secret, f'public-form:{nonce}:{now}:{cart}')}"

    def _check_token(self, secret, token, cart):
        m = FORM_RE.fullmatch(token)
        if m is None:
            raise CheckoutError(403, "Please open checkout again from your cart.")
        nonce, ts, sig = m.groups()
        if (not 0 <= int(self.clock())-int(ts) <= FORM_SECONDS
                or not hmac.compare_digest(sig, signature(secret, f"public-form:{nonce}:{ts}:{cart}"))):
            raise CheckoutError(403, "This page expired. Please check out again from your cart. You haven't been charged.")
        return nonce

    def _payment(self, result, cards, nonce, status_path):
        note = '<p class="small">Please keep this page open until your payment finishes.</p>'
        return payment_page(result, self.runtime.env["STRIPE_LIVE_PUBLISHABLE_KEY"], nonce, return_path=status_path,
            frame=lambda form: page("Review and pay", items_card(cards) + form + note, step=1))

    def _status_page(self, queue, token, *, resume=False, nonce=None):
        """(page, whether it is a payment page, cards shown)"""
        m = STATUS_RE.fullmatch(token)
        if not m or not hmac.compare_digest(token, status_token(queue.reader.secret, m[1])):
            raise CheckoutError(404, "We couldn't find that order.")
        state, sid = PublicSlots(queue.ledger).status(m[1])
        if state is None:
            raise CheckoutError(404, "We couldn't find that order.")
        result = None
        status_path = STATUS_PATH + "?token=" + token
        if state == "awaiting_payment" and sid:
            try:
                stripe_state, result = queue.reconcile_public_status(sid)
                state = PublicSlots(queue.ledger).status(m[1])[0] if stripe_state == "paid" else stripe_state
            except Exception:
                state = "status_unavailable"
        can_resume = state == "open_unpaid" and result is not None and self.open()
        if resume and can_resume:
            cards = self._cards(result["lines"])
            return self._payment(result, cards, nonce, status_path), True, cards
        refresh = f'<p><a class="button" href="{esc(status_path)}">Check again</a></p>'
        help_line = f"<p>Questions? Email {CONTACT_LINK}.</p>"
        unpaid = {"reserved": ("Checkout wasn't completed", "Please email us before starting another order."),
                  "awaiting_payment": ("We're checking your payment", "This can take a moment. Please don't pay again yet."),
                  "open_unpaid": ("Your order isn't paid yet", "You haven't been charged."),
                  "expired": ("This checkout expired", "It expired without a completed payment, so you haven't been charged. You can start again from your cart."),
                  "payment_pending": ("Your payment is processing", "Your bank is still working on it. Do not pay again."),
                  "status_unavailable": ("We couldn't check your payment", "We could not reach Stripe. Do not pay again yet. Check again in a minute.")}
        if state in unpaid:
            title, text = unpaid[state]
            action = (f'<p><a class="button" href="{esc(status_path)}&amp;resume=1">Resume secure payment</a></p>' if can_resume
                      else refresh if state in {"awaiting_payment", "payment_pending", "status_unavailable"} else "")
            return page(title, f'<div class="card"><p>{text}</p>{action}{help_line}</div>', step=1), False, []
        # From here the customer has paid.
        cards, total, tracking = [], "", []
        try:
            details = queue.reader.mail_details(sid)
            cards = self._cards(details["lines"])
            total = f'<div class="paid"><span>Total paid, with shipping and tax</span><strong>${details["total"]/100:,.2f}</strong></div>'
        except Exception:
            pass  # The order is safe; only the summary is missing.
        shipping_text = "Your order page will show a tracking link as soon as it ships."
        if state == "submitted_verified":
            try:
                ref = "sc-"+digest("live:"+sid)[:24]
                order = queue.worker.provider.lookup(ref)
                if order and order.get("external_id") == ref and str(order.get("store")) == queue.worker.provider.store:
                    for shipment in order.get("shipments", [])[:10]:
                        url = shipment.get("tracking_url") or ""
                        parsed = urlsplit(url)
                        if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
                            tracking.append(url)
            except Exception:
                shipping_text = "Tracking isn't available right now. Please check again later."
        if self.runtime.mail is not None and self.runtime.mail.enabled():
            shipping_text += " We'll email it to you too."
        if len(cards) > 1:
            shipping_text += " Different items may arrive in separate packages."
        if tracking:
            title, text = "Your order is on its way", "It can take a day before the carrier shows any updates."
        elif state == "submitted_verified":
            title, text = "Thank you for your order", "It's paid and has gone to production. Orders usually arrive in 1 to 2 weeks, or a little longer in Alaska and Hawaii. " + shipping_text
        elif state in {"queued", "processing"}:
            title, text = "Thank you for your order", "Your payment went through, and we're sending your order to production now. You don't need to do anything else. " + shipping_text
        else:
            title, text = "Thank you for your order", "Your payment went through, but we need to check something before it's made. Please don't order again. Email us if you haven't heard from us within two days."
        links = "".join(f'<p><a class="button" href="{esc(url)}" rel="noreferrer noopener">Track {"package " + str(i) if len(tracking) > 1 else "your package"}</a></p>'
                        for i, url in enumerate(tracking, 1))
        return page(title, f'<div class="card"><p>{esc(text)}</p>{links}<p>Save this page to check on your order at any time.</p></div>'
                    + (items_card(cards, footer=total) if cards else "")
                    + f'<p><a class="button" href="{SHOP}?clear_cart=1">Keep shopping</a></p>', step=2), False, cards

    def handle(self, environ, start_response):
        nonce, payment, form_page, cards = secrets.token_urlsafe(24), False, False, []
        def respond(code, body, extra=()):
            data = body.encode()
            photos = " ".join(sorted({f"https://{urlsplit(card['photo']).hostname}" for card in cards} | {SITE}))
            csp = f"default-src 'none'; img-src {'data: https://*.stripe.com https://*.link.com ' if payment else ''}{photos}; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
            if payment:
                csp += (f"; script-src 'nonce-{nonce}' https://js.stripe.com https://*.stripe.com;"
                        " frame-src https://js.stripe.com https://*.stripe.com https://*.link.com;"
                        " connect-src https://*.stripe.com https://*.link.com https://*.stripe.network;"
                        " font-src https://*.stripe.com https://*.link.com")
            phrases = {200: "OK", 303: "See Other", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 409: "Conflict", 429: "Too Many Requests", 503: "Service Unavailable"}
            start_response(f"{code} {phrases.get(code, 'Error')}", [("Content-Type", "text/html; charset=utf-8"),
                ("Content-Length", str(len(data))), ("Cache-Control", "no-store, private"), ("X-Content-Type-Options", "nosniff"),
                ("Referrer-Policy", "same-origin" if form_page else "no-referrer"), ("X-Robots-Tag", "noindex, nofollow"), ("X-Frame-Options", "DENY"),
                ("Content-Security-Policy", csp), *extra])
            return [data]
        back = f'<p><a class="button" href="{SHOP}cart/">Back to your cart</a></p>'
        try:
            method, path = environ.get("REQUEST_METHOD"), environ.get("PATH_INFO")
            queue = self.runtime.queue
            # Order pages stay available when new checkout is paused.
            if path == STATUS_PATH and method == "GET" and queue is not None:
                # Stripe may append redirect parameters; they are never used
                # to establish payment, a session ID, or a customer identity.
                query = parse_qs(environ.get("QUERY_STRING", "")[:4096], max_num_fields=12)
                if len(query.get("token", [])) != 1:
                    raise CheckoutError(404, "We couldn't find that order.")
                body, payment, cards = self._status_page(queue, query["token"][0], resume=query.get("resume") == ["1"], nonce=nonce)
                return respond(200, body)
            if path == CHECKOUT_PATH and method == "GET":
                return respond(303, "", [("Location", SHOP + "cart/")])
            if path != CHECKOUT_PATH or not self.open():
                raise CheckoutError(503, "The store isn't taking orders right now. Please check back soon.")
            secret = queue.reader.secret
            if method != "POST" or environ.get("HTTP_ORIGIN") not in SITE_ORIGINS:
                raise CheckoutError(403, "Please open checkout from your cart.")
            length = int(environ.get("CONTENT_LENGTH") or 0)
            if not 0 < length <= 16384 or environ.get("CONTENT_TYPE", "").split(";")[0] != "application/x-www-form-urlencoded":
                raise CheckoutError(400, "Your cart couldn't be read. Please try again.")
            fields = parse_qs(environ["wsgi.input"].read(length).decode(), max_num_fields=len(FIELDS),
                              strict_parsing=True, keep_blank_values=True)
            if any(len(v) != 1 for v in fields.values()):
                raise CheckoutError(400, "Your cart couldn't be read. Please try again.")
            f = {k: v[0].strip() for k, v in fields.items()}
            if set(f) == {"cart"}:
                lines = self._received_cart(f["cart"], secret)
                cart = json.dumps(lines, ensure_ascii=False, separators=(",", ":"))
                form_page, cards = True, self._cards(lines)
                return respond(200, order_form(self._form_token(secret, cart), cart, cards))
            if set(f) != FIELDS or environ.get("HTTP_ORIGIN") != ORIGIN:
                raise CheckoutError(403, "Please open checkout from your cart.")
            form_nonce = self._check_token(secret, f["csrf"], f["cart"])
            lines = json.loads(f["cart"])
            self.runtime.catalog.require_on_sale(self.runtime.catalog.quote(lines))
            if not 1 <= len(f["name"]) <= 160 or any(ord(c) < 32 or ord(c) == 127 for c in f["name"]):
                raise CheckoutError(400, "Enter the name for delivery. Go back to fix it.")
            if not 1 <= len(f["email"]) <= 254 or not re.fullmatch(r"[^\s@\x00-\x1f\x7f]+@[^\s@\x00-\x1f\x7f]+\.[^\s@\x00-\x1f\x7f]+", f["email"]):
                raise CheckoutError(400, "Enter a valid email address. Go back to fix it.")
            address = {"country": "US", **{k: f[k] for k in ("line1", "line2", "city", "state", "postal_code")}}
            full_destination(address)
            slots = PublicSlots(queue.ledger)
            result = slots.reserve(form_nonce, int(self.clock()))
            if result == "limited":
                raise CheckoutError(429, "The store is very busy. Please try again later. You haven't been charged.")
            if result != "reserved":
                raise CheckoutError(409, "This checkout was already opened. If you haven't paid, check out again from your cart.")
            status_path = STATUS_PATH + "?token=" + status_token(secret, form_nonce)
            producer = self.producer(queue.reader, queue.worker.provider, self.runtime.catalog, env=self.runtime.env)
            result = producer.create(lines, f["name"], address, customer_email=f["email"], return_url=ORIGIN+status_path)
            slots.attach(form_nonce, result["session_id"])
            cards = self._cards(lines)
            body = self._payment(result, cards, nonce, status_path)
            payment = True
            return respond(200, body)
        except CheckoutError as e:
            return respond(e.code, page("That didn't work", f'<div class="card"><p>{esc(e.message)}</p>{back}</div>'))
        except Exception:
            return respond(503, page("Checkout isn't available", f"<div class=\"card\"><p>We couldn't prepare your checkout. You haven't been charged. Please try again in a few minutes.</p>{back}</div>"))
