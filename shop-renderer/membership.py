"""Memberships and drop-ins through Stripe. TEST MODE ONLY: live keys are refused.

Stripe holds every member, card, payment and retry. This service stores nothing:
it opens Stripe Checkout, links to Stripe's member portal, and emails the club
when something needs attention. Off unless MEMBERSHIP_STRIPE_TEST_KEY is set.
"""
from collections import deque
from datetime import datetime, timezone
import json
import logging
import os
import re
import threading
import time
from urllib.parse import parse_qs

import stripe as stripe_sdk

from checkout import CheckoutError
from order_mail import EMAIL, gmail
from owner_review import esc
from storefront import CONTACT, CONTACT_LINK, ORIGIN, SITE, page

JOIN, DONE, MANAGE = "/membership", "/membership/done", "/membership/manage"
WEBHOOK = "/api/membership/webhook"
PATHS = {JOIN, DONE, MANAGE, WEBHOOK}
API_VERSION = "2026-12-16.endive"
MONTHLY, DROP_IN = 6000, 2000
MONTHLY_KEY, DROP_IN_KEY = "steel_crown_monthly_v1", "steel_crown_drop_in_v1"
MARKER = "steel_crown_membership"
SESSION = re.compile(r"cs_test_[A-Za-z0-9]{10,200}")
# Someone who already has one of these must not be signed up and charged twice.
CURRENT = {"active", "trialing", "past_due", "unpaid", "paused"}
# A checkout must finish before the 1st's billing time or Stripe refuses it.
SESSION_SECONDS = 1860
CUTOFF = 2 * 3600
PORTAL_SECONDS = 3600
STARTS_PER_HOUR = 60
EVENTS = ("customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted",
          "invoice.payment_failed", "charge.dispute.created", "charge.refunded", "radar.early_fraud_warning.created")


def dollars(cents):
    return f"${cents / 100:,.2f}"


def next_first(now):
    """The next 1st of the month at 12:00 UTC: 7 or 8 AM in Charlotte.

    Midday UTC keeps the charge on the 1st locally in both winter and summer.
    """
    day = datetime.fromtimestamp(now, timezone.utc)
    first = day.replace(day=1, hour=12, minute=0, second=0, microsecond=0)
    if first.timestamp() <= now:
        first = first.replace(year=first.year + first.month // 12, month=first.month % 12 + 1)
    return int(first.timestamp())


def first_payment(now):
    """(billing date, estimated cents due today). The last day of a month is free."""
    anchor = next_first(now)
    left = anchor - now
    if left < 86400:
        return anchor, 0
    end = datetime.fromtimestamp(anchor, timezone.utc)
    start = end.replace(year=end.year - (end.month == 1), month=(end.month - 2) % 12 + 1)
    return anchor, min(MONTHLY, round(MONTHLY * left / (anchor - start.timestamp())))


def show_date(timestamp):
    day = datetime.fromtimestamp(timestamp, timezone.utc)
    return f"{day:%B} {day.day}"


class Membership:
    def __init__(self, env=None, *, client=None, send=gmail, clock=time.time):
        self.env = os.environ if env is None else env
        self._client, self.send, self.clock = client, send, clock
        self.lock = threading.Lock()
        self.starts, self.handled = deque(), deque(maxlen=500)
        self._prices = self._portal = None

    def enabled(self):
        return bool(re.fullmatch(r"(rk|sk)_test_[A-Za-z0-9_]{10,}", self.env.get("MEMBERSHIP_STRIPE_TEST_KEY", "")))

    @property
    def base(self):
        return self.env.get("MEMBERSHIP_BASE_URL", ORIGIN).rstrip("/")

    @property
    def stripe(self):
        if not self.enabled():
            raise CheckoutError(503, "Memberships aren't available yet.")
        if self._client is None:
            self._client = stripe_sdk.StripeClient(self.env["MEMBERSHIP_STRIPE_TEST_KEY"],
                                                   stripe_version=API_VERSION, max_network_retries=2)
        return self._client.v1

    # Setup -------------------------------------------------------------
    def prices(self):
        """Price IDs, only if Stripe's amounts match what our page promises."""
        if self._prices is None:
            found = {p.lookup_key: p for p in self.stripe.prices.list(
                {"lookup_keys": [MONTHLY_KEY, DROP_IN_KEY], "active": True}).data}
            for key, amount, interval in ((MONTHLY_KEY, MONTHLY, "month"), (DROP_IN_KEY, DROP_IN, None)):
                price = found.get(key)
                recurring = price and price.recurring
                if (price is None or price.livemode or price.unit_amount != amount or price.currency != "usd"
                        or (recurring.interval if recurring else None) != interval
                        or (recurring and recurring.interval_count != 1)):
                    raise CheckoutError(503, "Memberships aren't set up yet.")
            self._prices = {key: price.id for key, price in found.items()}
        return self._prices

    def portal(self):
        """Our member portal settings in Stripe: update card, see invoices, cancel at month end."""
        if self._portal is None:
            self._portal = next((c for c in self.stripe.billing_portal.configurations.list({"active": True, "limit": 100}).data
                                 if MARKER in (c.metadata or {})), None)
            if self._portal is None:
                raise CheckoutError(503, "Memberships aren't set up yet.")
        return self._portal

    def set_up(self):
        """Create whatever is missing in the Stripe test account. Safe to repeat."""
        existing = {p.lookup_key for p in self.stripe.prices.list({"lookup_keys": [MONTHLY_KEY, DROP_IN_KEY], "active": True}).data}
        for key, name, amount, extra in (
                (MONTHLY_KEY, "Steel Crown Monthly Membership", MONTHLY, {"recurring": {"interval": "month"}}),
                (DROP_IN_KEY, "Steel Crown Drop-In Class", DROP_IN, {})):
            if key not in existing:
                self.stripe.prices.create({"currency": "usd", "unit_amount": amount, "lookup_key": key,
                                           "product_data": {"name": name}, **extra})
        try:
            self.portal()
        except CheckoutError:
            self._portal = self.stripe.billing_portal.configurations.create({
                "business_profile": {"headline": "Steel Crown membership"},
                "login_page": {"enabled": True}, "metadata": {MARKER: "v1"},
                "features": {"payment_method_update": {"enabled": True}, "invoice_history": {"enabled": True},
                             "customer_update": {"enabled": True, "allowed_updates": ["email"]},
                             "subscription_cancel": {"enabled": True, "mode": "at_period_end"}}})
        self.prices()

    # Checkout ----------------------------------------------------------
    def _limit(self):
        now = self.clock()
        with self.lock:
            while self.starts and now - self.starts[0] > 3600:
                self.starts.popleft()
            if len(self.starts) >= STARTS_PER_HOUR:
                raise CheckoutError(429, "Lots of people are signing up right now. Please try again later.")
            self.starts.append(now)

    def _current_member(self, email):
        for customer in self.stripe.customers.list({"email": email, "limit": 100}).data:
            for sub in self.stripe.subscriptions.list({"customer": customer.id, "status": "all", "limit": 100}).data:
                if sub.status in CURRENT and MARKER in (sub.metadata or {}):
                    return True
        return False

    def _session(self, fields):
        session = self.stripe.checkout.sessions.create({
            "success_url": self.base + DONE + "?session={CHECKOUT_SESSION_ID}", "cancel_url": self.base + JOIN,
            "expires_at": int(self.clock()) + SESSION_SECONDS, **fields})
        if session.livemode or not str(session.url).startswith("https://checkout.stripe.com/"):
            raise CheckoutError(503, "Stripe returned an unexpected checkout.")
        return session.url

    def join(self, name, email):
        name, email = " ".join(name.split()), email.strip().lower()
        if not 1 <= len(name) <= 100 or not name.isprintable():
            raise CheckoutError(400, "Enter the member's name.")
        if len(email) > 254 or not EMAIL.fullmatch(email):
            raise CheckoutError(400, "Enter a valid email address.")
        now = int(self.clock())
        anchor, due = first_payment(now)
        if anchor - now < CUTOFF:
            raise CheckoutError(503, "This month's payments are about to run. Please join after 8 AM today.")
        if self._current_member(email):
            raise CheckoutError(409, "That email already has a membership. Use “Manage my membership” to change your card or cancel. "
                                     "If you're signing up someone else, use their own email.")
        return self._session({
            "mode": "subscription", "customer_email": email,
            "integration_identifier": "steel_crown_membership_qhvztkrw",
            "line_items": [{"price": self.prices()[MONTHLY_KEY], "quantity": 1}],
            "metadata": {MARKER: "monthly"},
            "subscription_data": {"billing_cycle_anchor": anchor,
                                  "proration_behavior": "create_prorations" if due else "none",
                                  "description": f"Membership: {name}",
                                  "metadata": {MARKER: "monthly", "member_name": name}},
            "custom_text": {"submit": {"message": f"Renews at {dollars(MONTHLY)} on the 1st of every month, starting {show_date(anchor)}, until you cancel."}}})

    def drop_in(self):
        # Bank payments take days to clear, so they don't suit paying at the door.
        return self._session({
            "mode": "payment", "integration_identifier": "steel_crown_drop_in_mwbxplcd",
            "line_items": [{"price": self.prices()[DROP_IN_KEY], "quantity": 1}],
            "excluded_payment_method_types": ["us_bank_account"],
            "metadata": {MARKER: "drop_in"}, "payment_intent_data": {"description": "Drop-in class", "metadata": {MARKER: "drop_in"}},
            "custom_fields": [{"key": "fencer", "label": {"type": "custom", "custom": "Who is fencing?"}, "type": "text",
                               "text": {"maximum_length": 100}}]})

    def _finished(self, sid):
        if not SESSION.fullmatch(sid):
            raise CheckoutError(404, "We couldn't find that payment.")
        try:
            session = self.stripe.checkout.sessions.retrieve(sid)
        except stripe_sdk.InvalidRequestError:
            raise CheckoutError(404, "We couldn't find that payment.") from None
        if MARKER not in (session.metadata or {}):
            raise CheckoutError(404, "We couldn't find that payment.")
        return session

    def manage(self, sid):
        """A signed-in portal link, only right after joining. Later visits use Stripe's emailed login."""
        session = self._finished(sid)
        if (session.mode != "subscription" or session.status != "complete" or not session.customer
                or self.clock() - session.created > PORTAL_SECONDS):
            raise CheckoutError(403, "Please sign in from the membership page.")
        return self.stripe.billing_portal.sessions.create({"customer": session.customer, "configuration": self.portal().id,
                                                           "return_url": self.base + JOIN}).url

    # Pages -------------------------------------------------------------
    def join_page(self):
        anchor, due = first_payment(int(self.clock()))
        today = f"about {dollars(due)} today for the rest of this month" if due else "nothing today"
        login = self.portal().login_page.url
        return self.page("Train with us", (
            '<section class="card"><h2>First class</h2><p>Free. No payment needed, just reach out before you come.</p></section>'
            f'<form class="card" method="post" action="{JOIN}"><h2>Monthly membership · {dollars(MONTHLY)}</h2>'
            f'<p>You pay {today}, then {dollars(MONTHLY)} automatically on the 1st of each month, starting {show_date(anchor)}. '
            "Cancel anytime and keep training through the month you paid for.</p>"
            '<input type="hidden" name="plan" value="monthly">'
            '<div class="field"><label for="name">Member\'s name</label><input id="name" name="name" autocomplete="name" maxlength="100" required></div>'
            '<div class="field"><label for="email">Email</label><input id="email" name="email" type="email" autocomplete="email" maxlength="254" required></div>'
            '<button class="button">Join</button><p class="small">Hurt or away? Email us and we\'ll pause your membership.</p></form>'
            f'<form class="card" id="drop-in" method="post" action="{JOIN}"><h2>Drop-in class · {dollars(DROP_IN)}</h2>'
            '<p>Pay for one class. Nothing renews.</p><input type="hidden" name="plan" value="drop-in"><button class="button">Pay for a drop-in</button></form>'
            '<section class="card"><h2>Already a member?</h2><p>Change your card, see past payments or cancel. Stripe will email you a sign-in link.</p>'
            f'<p><a href="{esc(login)}">Manage my membership</a></p></section>'))

    def done_page(self, sid):
        session = self._finished(sid)
        if session.status != "complete":
            return self.page("Payment not finished", f'<div class="card"><p>You haven\'t been charged.</p><p><a class="button" href="{JOIN}">Try again</a></p></div>')
        pending = session.payment_status == "unpaid"
        note = "<p>Your bank payment is still processing, which can take a few days. Please don't pay again.</p>" if pending else ""
        if session.mode == "payment":
            return self.page("Payment processing" if pending else "You're paid for today",
                             f'<div class="card">{note or f"<p>Drop-in class: {dollars(session.amount_total)}. Show this page when you arrive.</p>"}</div>')
        return self.page("Welcome to Steel Crown", (
            f'<div class="card"><p>Your membership is set up. {dollars(MONTHLY)} is charged automatically on the 1st of each month.</p>{note}'
            "<p>Keep signing up for classes in Spond.</p>"
            f'<form method="post" action="{MANAGE}"><input type="hidden" name="session" value="{esc(sid)}"><button class="button">Manage my membership</button></form></div>'))

    @staticmethod
    def page(title, body):
        banner = '<p class="card"><strong>Test version.</strong> No real money moves. Use Stripe\'s test card 4242 4242 4242 4242.</p>'
        return page(title, banner + body, home=SITE + "/", links=f'<a href="{SITE}/">Back to the website</a>')

    # Club alerts -------------------------------------------------------
    def webhook(self, raw, signature):
        secret = self.env.get("MEMBERSHIP_STRIPE_TEST_WEBHOOK_SECRET", "")
        if not secret:
            return 503, {"error": "Membership webhook is not configured."}
        try:
            stripe_sdk.WebhookSignature.verify_header(raw.decode(), signature, secret, 300)
            event = json.loads(raw)
            if event["livemode"] is not False:
                raise ValueError
            kind, thing, event_id = event["type"], event["data"]["object"], event["id"]
            before = event["data"].get("previous_attributes") or {}
        except (stripe_sdk.SignatureVerificationError, ValueError, KeyError, TypeError):
            return 400, {"error": "Invalid webhook."}
        with self.lock:
            if event_id in self.handled:
                return 200, {"received": True}
        try:
            alert = self.alert(kind, thing, before)
            if alert:
                self.notify(*alert)
        except Exception as error:
            # Stripe delivers it again later. Never log member details.
            logging.getLogger(__name__).warning("Membership alert will be retried (%s).", type(error).__name__)
            return 503, {"error": "Try again later."}
        with self.lock:
            self.handled.append(event_id)
        return 200, {"received": True}

    def _member(self, sub):
        return MARKER in (sub.get("metadata") or {}) and (sub["metadata"].get("member_name") or "A member")

    def alert(self, kind, thing, before):
        """(subject, text) when the club should hear about an event, else None."""
        if kind.startswith("customer.subscription."):
            who = self._member(thing)
            if not who:
                return None
            if kind.endswith("created"):
                return f"New member: {who}", f"{who} signed up for the monthly membership. Add them in Spond."
            if kind.endswith("deleted"):
                return f"Membership ended: {who}", f"{who}'s membership has ended, and they won't be charged again. Remove them in Spond if they've stopped training."
            if (before.get("cancel_at_period_end") is False or before.get("cancel_at", 0) is None) and (thing.get("cancel_at_period_end") or thing.get("cancel_at")):
                return f"Membership canceled: {who}", f"{who} canceled. They've paid through the end of the month and can train until then."
            return None
        if kind == "invoice.payment_failed":
            details = ((thing.get("parent") or {}).get("subscription_details") or {})
            who = self._member(details)
            if not who or thing.get("billing_reason") == "subscription_create":
                return None  # Someone whose first card was declined simply tries again.
            again = "Stripe will try again by itself." if thing.get("next_payment_attempt") else "Stripe won't try again by itself."
            return (f"Payment failed: {who}", f"{who}'s {dollars(thing.get('amount_due', 0))} membership payment didn't go through. {again} "
                    "Nobody is cut off automatically: they can train through the end of the month, then talk to them.")
        money = {"charge.dispute.created": ("Payment disputed", "Someone asked their bank to reverse a payment. Respond in Stripe before its deadline."),
                 "radar.early_fraud_warning.created": ("Possible stolen card", "A bank reported a payment as possibly fraudulent. Check it in Stripe and consider refunding it."),
                 "charge.refunded": ("Payment refunded", "A payment was refunded. Refunding doesn't cancel a membership, so cancel it in Stripe too if you meant to.")}
        return money.get(kind)

    def notify(self, subject, text):
        user, password = self.env.get("SHOP_MAIL_USER", ""), self.env.get("SHOP_MAIL_PASSWORD", "")
        if not (EMAIL.fullmatch(user) and password):
            return  # Stripe's dashboard still shows everything.
        from email.message import EmailMessage
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = user, CONTACT, "[TEST] " + " ".join(subject.split())
        message.set_content(text + "\n\nSee it in Stripe: https://dashboard.stripe.com/test/subscriptions\n")
        self.send(user, password, message)

    # Requests ----------------------------------------------------------
    def handle(self, environ, start_response):
        def respond(code, body="", extra=(), content="text/html; charset=utf-8"):
            data = body.encode()
            phrases = {200: "OK", 303: "See Other", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
                       405: "Method Not Allowed", 409: "Conflict", 429: "Too Many Requests", 503: "Service Unavailable"}
            start_response(f"{code} {phrases[code]}", [("Content-Type", content), ("Content-Length", str(len(data))),
                ("Cache-Control", "no-store, private"), ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                ("Referrer-Policy", "same-origin"), ("X-Robots-Tag", "noindex, nofollow"),
                # Browsers also apply form-action to where a form redirects.
                ("Content-Security-Policy", f"default-src 'none'; img-src {SITE}; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; "
                                            "form-action 'self' https://checkout.stripe.com https://billing.stripe.com"), *extra])
            return [data]
        def sorry(code, text):
            return respond(code, self.page("That didn't work", f'<div class="card"><p>{esc(text)}</p><p><a class="button" href="{JOIN}">Back to memberships</a></p>'
                                                              f"<p>Need help? Email {CONTACT_LINK}.</p></div>"))
        method, path = environ.get("REQUEST_METHOD"), environ.get("PATH_INFO")
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
            if path == WEBHOOK:
                if method != "POST" or not 0 < length <= 256 * 1024:
                    return respond(400, '{"error":"Invalid webhook."}', content="application/json")
                code, data = self.webhook(environ["wsgi.input"].read(length), environ.get("HTTP_STRIPE_SIGNATURE", ""))
                return respond(code, json.dumps(data), content="application/json")
            if method == "GET" and path == JOIN:
                return respond(200, self.join_page())
            if method == "GET" and path == DONE:
                query = parse_qs(environ.get("QUERY_STRING", "")[:1024], max_num_fields=4)
                return respond(200, self.done_page(query.get("session", [""])[0]))
            if method != "POST" or path == DONE:
                return sorry(405, "Please start from the membership page.")
            if environ.get("HTTP_ORIGIN") != self.base:
                raise CheckoutError(403, "Please start from the membership page.")
            if not 0 < length <= 4096:
                raise CheckoutError(400, "Please fill in the form again.")
            fields = {k: v[0] for k, v in parse_qs(environ["wsgi.input"].read(length).decode(), max_num_fields=4).items()}
            self._limit()
            if path == MANAGE:
                url = self.manage(fields.get("session", ""))
            elif fields.get("plan") == "monthly":
                url = self.join(fields.get("name", ""), fields.get("email", ""))
            elif fields.get("plan") == "drop-in":
                url = self.drop_in()
            else:
                raise CheckoutError(400, "Please choose a plan.")
            return respond(303, extra=[("Location", url)])
        except CheckoutError as e:
            return sorry(e.code, e.message)
        except ValueError:
            return sorry(400, "Please fill in the form again.")
        except Exception as error:
            logging.getLogger(__name__).warning("Membership request failed (%s).", type(error).__name__)
            return sorry(503, "We couldn't reach Stripe. You haven't been charged. Please try again in a minute.")
