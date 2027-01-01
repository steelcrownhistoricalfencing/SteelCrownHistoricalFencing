"""Stripe side of memberships.

Test mode by default. Real payments need every condition in `live_problems`.
Stripe is the source of truth. `sync` copies a person's current membership and
payments from Stripe, so a missed or repeated webhook can't leave them wrong.
"""
from datetime import datetime, timezone
import re
import threading

import stripe as stripe_sdk

from checkout import CheckoutError
from storefront import SITE

API_VERSION = "2026-12-16.endive"
MONTHLY, DROP_IN = 6000, 2000
MONTHLY_KEY, DROP_IN_KEY = "steel_crown_monthly_v1", "steel_crown_drop_in_v1"
MARKER = "steel_crown_membership"
BRANDING = {"display_name": "Steel Crown Historical Fencing", "background_color": "#0c0c0e", "button_color": "#a0394a", "border_style": "rounded",
            "icon": {"type": "url", "url": SITE + "/assets/Logo.png"}}
KEY = re.compile(r"(rk|sk)_test_[A-Za-z0-9_]{10,}")
LIVE_KEY = re.compile(r"rk_live_[A-Za-z0-9_]{10,}")
SESSION = re.compile(r"cs_(test|live)_[A-Za-z0-9]{10,200}")
CHECKOUT_SECONDS = 1860
ENDED = {"canceled", "incomplete_expired", "incomplete"}
CURRENT = {"active", "past_due", "paused", "ending"}


def plain(thing):
    return thing.to_dict() if hasattr(thing, "to_dict") else thing


def is_live(env):
    return env.get("MEMBERSHIP_MODE", "test") == "live"


def live_problems(env):
    """What still blocks real payments. Names only, never values."""
    checks = {"MEMBERSHIP_LIVE_APPROVED must be yes": env.get("MEMBERSHIP_LIVE_APPROVED") == "yes",
              "MEMBERSHIP_SALES_TAX must be not_required": env.get("MEMBERSHIP_SALES_TAX") == "not_required",
              "MEMBERSHIP_STRIPE_LIVE_KEY must be a restricted live key": bool(LIVE_KEY.fullmatch(env.get("MEMBERSHIP_STRIPE_LIVE_KEY", ""))),
              "MEMBERSHIP_STRIPE_LIVE_WEBHOOK_SECRET is missing": env.get("MEMBERSHIP_STRIPE_LIVE_WEBHOOK_SECRET", "").startswith("whsec_"),
              "The club's email must be connected": bool(env.get("SHOP_MAIL_USER") and env.get("SHOP_MAIL_PASSWORD")),
              "MEMBERSHIP_BACKUP_PASSPHRASE needs 16 or more characters": len(env.get("MEMBERSHIP_BACKUP_PASSPHRASE", "")) >= 16,
              "The address must use https": env.get("MEMBERSHIP_BASE_URL", "https://").startswith("https://")}
    return [name for name, fine in checks.items() if not fine]


def month_start(now, ahead=0):
    """Midnight on the 1st in Charlotte (1 AM in summer). The same UTC hour all year, because Stripe refuses a billing date later in the day than the start."""
    d = datetime.fromtimestamp(now - 5 * 3600, timezone.utc)
    year, month = divmod(d.year * 12 + d.month - 1 + ahead, 12)
    return int(datetime(year, month + 1, 1, 5, tzinfo=timezone.utc).timestamp())


def stripe_key(env):
    """The key for the current mode, or "" when that mode isn't allowed to run."""
    if is_live(env):
        return "" if live_problems(env) else env["MEMBERSHIP_STRIPE_LIVE_KEY"]
    key = env.get("MEMBERSHIP_STRIPE_TEST_KEY", "")
    return key if env.get("MEMBERSHIP_MODE", "test") == "test" and KEY.fullmatch(key) else ""


def webhook_secret(env):
    return env.get(f"MEMBERSHIP_STRIPE_{'LIVE' if is_live(env) else 'TEST'}_WEBHOOK_SECRET", "")


class Billing:
    def __init__(self, env, store, *, client=None):
        self.env, self.store, self._client = env, store, client
        self._prices = self._portal = None
        self.paying, self.starting, self.live = threading.Lock(), threading.Lock(), is_live(env)
        # Test and real records must never share a database.
        mode = "live" if self.live else "test"
        if (store.setting("mode") or store.setting("mode", mode)) != mode:
            raise RuntimeError("This membership database belongs to the other payment mode.")

    def enabled(self):
        return self._client is not None or bool(stripe_key(self.env))

    @property
    def stripe(self):
        if self._client is None:
            if not self.enabled():
                raise CheckoutError(503, "Memberships aren't available yet.")
            self._client = stripe_sdk.StripeClient(stripe_key(self.env), stripe_version=API_VERSION, max_network_retries=2)
        return self._client.v1

    # Setup ---------------------------------------------------------------
    def prices(self):
        """Price IDs, only if Stripe's amounts match what our pages promise."""
        if self._prices is None:
            found = {p["lookup_key"]: p for p in map(plain, self.stripe.prices.list({"lookup_keys": [MONTHLY_KEY, DROP_IN_KEY], "active": True}).data)}
            for key, amount, every in ((MONTHLY_KEY, MONTHLY, ("month", 1)), (DROP_IN_KEY, DROP_IN, None)):
                price = found.get(key) or {}
                recurring = price.get("recurring")
                if (price.get("livemode") is not self.live or price["unit_amount"] != amount or price["currency"] != "usd"
                        or (recurring and (recurring["interval"], recurring["interval_count"])) != every):
                    raise CheckoutError(503, "Memberships aren't set up yet.")
            self._prices = {key: price["id"] for key, price in found.items()}
        return self._prices

    def portal(self):
        if self._portal is None:
            found = [plain(c) for c in self.stripe.billing_portal.configurations.list({"active": True, "limit": 100}).data]
            self._portal = next((c["id"] for c in found if (c.get("metadata") or {}).get(MARKER) == "v2"), None)
            if self._portal is None:
                raise CheckoutError(503, "Memberships aren't set up yet.")
        return self._portal

    def set_up(self):
        """Create whatever is missing in Stripe. Safe to repeat."""
        have = {plain(p)["lookup_key"] for p in self.stripe.prices.list({"lookup_keys": [MONTHLY_KEY, DROP_IN_KEY], "active": True}).data}
        for key, name, amount, extra in ((MONTHLY_KEY, "Steel Crown Monthly Membership", MONTHLY, {"recurring": {"interval": "month"}}),
                                         (DROP_IN_KEY, "Steel Crown Drop-In Class", DROP_IN, {})):
            if key not in have:
                self.stripe.prices.create({"currency": "usd", "unit_amount": amount, "lookup_key": key, "product_data": {"name": name}, **extra})
        try:
            self.portal()
        except CheckoutError:
            # Our own pages handle everything else. Stripe's page only changes the card.
            self._portal = plain(self.stripe.billing_portal.configurations.create({
                "business_profile": {"headline": "Steel Crown membership"}, "metadata": {MARKER: "v2"},
                "features": {"payment_method_update": {"enabled": True}}}))["id"]
        self.prices()

    # Paying --------------------------------------------------------------
    def checkout(self, link, name, base):
        """A Stripe payment page for one personal link. Only one can be open per person and kind."""
        with self.paying:
            link = self.store.link(link["id"])
            if link["state"] != "open":
                raise CheckoutError(409, "This link was already used or replaced. Use the newest one we sent you.")
            return self._checkout(link, name, base)

    def close_pages(self, links):
        """Close unpaid payment pages, so an old one can't be paid later."""
        for link in links:
            if link["checkout"]:
                old = plain(self.stripe.checkout.sessions.retrieve(link["checkout"]))
                if old["status"] == "complete":
                    raise CheckoutError(409, "This has already been paid. Please don't pay again.")
                if old["status"] == "open":
                    self.stripe.checkout.sessions.expire(old["id"])

    def _checkout(self, link, name, base):
        person = self.store.person_by("email", link["email"])
        if link["kind"] == "join" and person:
            self.sync(person["id"])
            if self.store.person(person["id"])["status"] in CURRENT:
                raise CheckoutError(409, "You already have a membership. Sign in to your account to see it.")
        self.close_pages(self.store.rows("SELECT * FROM links WHERE kind=? AND email=? AND state!='used' AND checkout IS NOT NULL", link["kind"], link["email"]))
        customer = (person or {}).get("customer") or link["customer"]
        if not customer:
            customer = plain(self.stripe.customers.create({"email": link["email"], "name": name, "metadata": {MARKER: "v1"}},
                                                          {"idempotency_key": "customer-" + link["id"]}))["id"]
        self.store.run("UPDATE links SET customer=?, name=? WHERE id=?", customer, name, link["id"])
        now = self.store.now()
        fields = {"customer": customer, "client_reference_id": link["id"], "metadata": {MARKER: link["kind"]}, "branding_settings": BRANDING,
                  "success_url": base + "/done?session={CHECKOUT_SESSION_ID}",
                  "cancel_url": f"{base}/{link['kind']}/{self.store.link_token(link)}", "expires_at": now + CHECKOUT_SECONDS}
        if link["kind"] == "join" and link["on_first"]:
            # $60 for this month now. `_start_on_first` then sets up the 1st of each month, because Stripe's page can't do both.
            start, following = month_start(now), month_start(now, 1)
            what = f"Steel Crown membership, {datetime.fromtimestamp(start, timezone.utc):%B %Y}"
            fields["metadata"].update(month=str(start), next=str(following))
            fields.update(mode="payment", line_items=[{"price_data": {"currency": "usd", "unit_amount": MONTHLY, "product_data": {"name": what}}, "quantity": 1}],
                          allowed_payment_method_types=["card", "link"], integration_identifier="steel_crown_first_kzvtqhwn",
                          custom_text={"submit": {"message": f"Then $60 on the 1st of each month, starting {datetime.fromtimestamp(following, timezone.utc):%B} 1, until you cancel. We'll save this card for that."}},
                          payment_intent_data={"description": what, "metadata": {MARKER: "monthly"}, "setup_future_usage": "off_session", "receipt_email": link["email"]})
        elif link["kind"] == "join":
            data = {"description": "Steel Crown membership", "metadata": {MARKER: "monthly"}}
            # Paid today and on this day every month, unless an admin chose a later first payment.
            if link["first_payment"] and link["first_payment"] > now + 2 * CHECKOUT_SECONDS:
                data.update(billing_cycle_anchor=link["first_payment"], proration_behavior="none")
            fields.update(mode="subscription", line_items=[{"price": self.prices()[MONTHLY_KEY], "quantity": 1}], subscription_data=data,
                          allowed_payment_method_types=["card", "link", "us_bank_account"], integration_identifier="steel_crown_membership_qhvztkrw")
        else:
            fields.update(mode="payment", line_items=[{"price": self.prices()[DROP_IN_KEY], "quantity": 1}],
                          allowed_payment_method_types=["card", "link"], integration_identifier="steel_crown_drop_in_mwbxplcd",
                          payment_intent_data={"description": "Steel Crown drop-in class", "metadata": {MARKER: "drop_in"}, "receipt_email": link["email"]})
        session = plain(self.stripe.checkout.sessions.create(fields))
        if session["livemode"] is not self.live:
            raise CheckoutError(503, "Stripe returned an unexpected payment page.")
        self.store.run("UPDATE links SET checkout=? WHERE id=?", session["id"], link["id"])
        return session["url"]

    def finish(self, sid):
        """Record a finished payment page. Returns (person, link), or (None, link) while unpaid. Safe to repeat."""
        if not SESSION.fullmatch(sid):
            raise CheckoutError(404, "We couldn't find that payment.")
        link = self.store.row("SELECT * FROM links WHERE checkout=?", sid)
        if link is None:
            raise CheckoutError(404, "We couldn't find that payment.")
        session = plain(self.stripe.checkout.sessions.retrieve(sid))
        if session["livemode"] is not self.live or session.get("customer") != link["customer"]:
            raise CheckoutError(404, "We couldn't find that payment.")
        if session["status"] != "complete":
            return None, link
        if link["on_first"]:
            self._start_on_first(session, link)
        with self.store.lock:
            person = self.store.person_by("customer", link["customer"]) or self.store.person_by("email", link["email"])
            if person is None:
                person = self.store.add_person(link["name"], link["email"], link["customer"])
            elif not person["customer"]:
                self.store.update(person["id"], customer=link["customer"])
            self.store.run("UPDATE links SET state='used', person=? WHERE id=?", person["id"], link["id"])
        self.sync(person["id"])
        return self.store.person(person["id"]), link

    def _start_on_first(self, session, link):
        """This month is paid, so start the membership from the 1st with the next $60 on the next 1st. Never starts a second one."""
        with self.starting:
            if self.store.link(link["id"])["state"] == "used":
                return
            sid, customer = session["id"], session["customer"]
            subs = [plain(s) for s in self.stripe.subscriptions.list({"customer": customer, "status": "all", "limit": 100}).data]
            if any((s.get("metadata") or {}).get("checkout") == sid for s in subs):
                return
            charge = next((c for c in map(plain, self.stripe.charges.list({"customer": customer, "limit": 100}).data)
                           if c["status"] == "succeeded" and c.get("payment_intent") == session["payment_intent"]), None)
            if charge is None:
                raise CheckoutError(503, "Your payment is still being confirmed. Wait a minute, then reload this page. Please don't pay again.")
            fields = {"customer": customer, "items": [{"price": self.prices()[MONTHLY_KEY]}], "default_payment_method": charge["payment_method"], "off_session": True,
                      "description": "Steel Crown membership", "metadata": {MARKER: "monthly", "checkout": sid}}
            following = int(session["metadata"]["next"])
            on_time = following > self.store.now() + 60
            if on_time:  # Otherwise the next month has already begun, so it's charged now.
                fields.update(backdate_start_date=int(session["metadata"]["month"]), billing_cycle_anchor=following, proration_behavior="none")
            self.stripe.subscriptions.create(fields, {"idempotency_key": f"first-{sid}-{on_time}"})

    # Copying Stripe's records ----------------------------------------------
    def sync(self, pid):
        person = self.store.person(pid)
        if not person or not person["customer"]:
            return
        subs = [plain(s) for s in self.stripe.subscriptions.list({"customer": person["customer"], "status": "all", "limit": 100,
                                                                   "expand": ["data.default_payment_method", "data.latest_invoice"]}).data]
        subs = sorted((s for s in subs if MARKER in (s.get("metadata") or {})), key=lambda s: (s["status"] not in ENDED, s["created"]), reverse=True)
        charges = [plain(c) for c in self.stripe.charges.list({"customer": person["customer"], "limit": 100}).data]
        self.store.save_payments(pid, [{
            "id": c["id"], "kind": "drop_in" if (c.get("metadata") or {}).get(MARKER) == "drop_in" else "membership", "amount": c["amount"],
            "refunded": c["amount_refunded"], "status": {"succeeded": "paid", "pending": "pending"}.get(c["status"], "failed"), "at": c["created"],
            "receipt": c.get("receipt_url") or ""} for c in charges])
        details = next((c.get("payment_method_details") for c in charges if c["status"] != "failed"), None)
        changes = {"subscription": None, "status": "drop_in" if any(c["status"] == "succeeded" for c in charges) else "none",
                   "period_end": None, "resumes": None, "retry": None, "card": self.card(details) or person["card"]}
        if subs:
            sub = subs[0]
            end = sub.get("cancel_at") or sub["items"]["data"][0]["current_period_end"]
            pause = sub.get("pause_collection")
            status = ("ended" if sub["status"] in ENDED else "ending" if sub.get("cancel_at_period_end") or sub.get("cancel_at")
                      else "past_due" if sub["status"] in {"past_due", "unpaid"} else "paused" if pause else "active")
            if not (sub["status"] in {"incomplete", "incomplete_expired"} and changes["status"] == "drop_in"):
                changes.update(subscription=sub["id"], status=status, period_end=end, resumes=(pause or {}).get("resumes_at"),
                               retry=(sub.get("latest_invoice") or {}).get("next_payment_attempt") if status == "past_due" else None,
                               card=self.card(sub.get("default_payment_method")) or changes["card"],
                               member_since=min([s.get("start_date") or s["created"] for s in subs] + [person["member_since"] or sub["created"]]))
        self.store.update(pid, **changes)

    @staticmethod
    def card(method):
        method = method or {}
        kind = method.get("type")
        if kind == "card":
            card = method["card"]
            return f"{str(card.get('brand') or 'Card').title()} ending {card.get('last4')}"
        if kind == "us_bank_account":
            return f"Bank account ending {method[kind].get('last4')}"
        return {"link": "Link"}.get(kind, "")

    def _subscription(self, person, *allowed):
        self.sync(person["id"])
        person = self.store.person(person["id"])
        if person["status"] not in allowed or not person["subscription"]:
            raise CheckoutError(409, "That can't be changed right now. Reload the page to see the latest.")
        return person["subscription"]

    def change(self, person, allowed, fields):
        self.stripe.subscriptions.update(self._subscription(person, *allowed), fields)
        self.sync(person["id"])

    def cancel(self, person):
        """Ends when the paid month does. An unpaid month isn't owed: it ends now and is never charged."""
        self.sync(person["id"])
        person = self.store.person(person["id"])
        if person["status"] == "past_due":
            self.waive(person)
            self.end_now(self.store.person(person["id"]))
        else:
            self.change(person, ("active", "paused"), {"cancel_at_period_end": True, "pause_collection": ""})

    def undo_cancel(self, person):
        self.change(person, ("ending",), {"cancel_at_period_end": False})

    def pause(self, person, until):
        self.change(person, ("active",), {"pause_collection": {"behavior": "void", "resumes_at": until}})

    def resume(self, person):
        self.change(person, ("paused",), {"pause_collection": ""})

    def end_now(self, person):
        if person["status"] in CURRENT:
            self.stripe.subscriptions.cancel(self._subscription(person, *CURRENT), {"prorate": False})
            self.sync(person["id"])

    def _open_invoice(self, person):
        sub = self._subscription(person, "past_due")
        found = [plain(i) for i in self.stripe.invoices.list({"subscription": sub, "status": "open", "limit": 1}).data]
        if not found:
            raise CheckoutError(409, "There's nothing to pay right now.")
        return found[0]["id"]

    def pay_now(self, person):
        invoice = self._open_invoice(person)
        try:
            self.stripe.invoices.pay(invoice)
        except stripe_sdk.CardError:
            raise CheckoutError(409, "The card was declined again. Try changing your card first.") from None
        finally:
            self.sync(person["id"])

    def waive(self, person):
        self.stripe.invoices.void_invoice(self._open_invoice(person))
        self.sync(person["id"])

    def card_page(self, person, base):
        if not person["customer"] or person["status"] not in CURRENT:
            raise CheckoutError(409, "There's no saved card to change.")
        return plain(self.stripe.billing_portal.sessions.create({
            "customer": person["customer"], "configuration": self.portal(), "return_url": base + "/account?notice=card",
            "flow_data": {"type": "payment_method_update", "after_completion": {"type": "redirect", "redirect": {"return_url": base + "/account?notice=card"}}}}))["url"]

    def refund(self, person, payment):
        found = next((p for p in self.store.payments(person["id"]) if p["id"] == payment), None)
        if not found or found["status"] != "paid" or found["refunded"] or payment.startswith("spond_"):
            raise CheckoutError(409, "That payment can't be refunded.")
        self.stripe.refunds.create({"charge": payment}, {"idempotency_key": "refund-" + payment})
        self.sync(person["id"])

    def change_email(self, person, email):
        if person["customer"]:
            self.stripe.customers.update(person["customer"], {"email": email})

    def verify_event(self, raw, signature):
        stripe_sdk.WebhookSignature.verify_header(raw.decode(), signature, webhook_secret(self.env) or "unset", 300)
