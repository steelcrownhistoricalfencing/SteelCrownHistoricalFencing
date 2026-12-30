"""Membership checkout, pages and alerts. Synthetic data, no network."""
from datetime import datetime, timezone
import hashlib
import hmac
from io import BytesIO
import json
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock
from urllib.parse import urlencode

import membership as m

SID = "cs_test_" + "a" * 24
BASE = "http://localhost:8766"
WHSEC = "whsec_fake"


def at(*parts):
    return int(datetime(*parts, tzinfo=timezone.utc).timestamp())


class MembershipTests(unittest.TestCase):
    def setUp(self):
        self.now = at(2027, 1, 16, 12)
        self.env = {"MEMBERSHIP_STRIPE_TEST_KEY": "rk_test_FAKEONLY123", "MEMBERSHIP_BASE_URL": BASE,
                    "MEMBERSHIP_STRIPE_TEST_WEBHOOK_SECRET": WHSEC, "SHOP_MAIL_USER": "club@example.invalid", "SHOP_MAIL_PASSWORD": "x"}
        self.v1, self.send = Mock(), Mock()
        self.v1.prices.list.return_value = NS(data=[
            NS(id="price_m", lookup_key=m.MONTHLY_KEY, livemode=False, unit_amount=6000, currency="usd", recurring=NS(interval="month", interval_count=1)),
            NS(id="price_d", lookup_key=m.DROP_IN_KEY, livemode=False, unit_amount=2000, currency="usd", recurring=None)])
        self.v1.billing_portal.configurations.list.return_value = NS(data=[
            NS(id="bpc_1", metadata={m.MARKER: "v1"}, login_page=NS(url="https://billing.stripe.com/p/login/test_x"))])
        self.v1.customers.list.return_value = NS(data=[])
        self.v1.checkout.sessions.create.return_value = NS(livemode=False, url="https://checkout.stripe.com/c/pay/x")
        self.app = m.Membership(self.env, client=NS(v1=self.v1), send=self.send, clock=lambda: self.now)

    def request(self, path=m.JOIN, fields=None, origin=BASE, query="", raw=None, signature=""):
        body = raw if raw is not None else urlencode(fields or {}).encode(); seen = {}
        html = b"".join(self.app.handle({"PATH_INFO": path, "REQUEST_METHOD": "POST" if body else "GET", "CONTENT_LENGTH": str(len(body)),
            "QUERY_STRING": query, "HTTP_ORIGIN": origin, "HTTP_STRIPE_SIGNATURE": signature, "wsgi.input": BytesIO(body)},
            lambda s, h: seen.update(h, status=int(s[:3])))).decode()
        return seen, html

    def join(self, **changes):
        return self.request(fields={"plan": "monthly", "name": "Example Fencer", "email": "Fencer@Example.invalid", **changes})

    def event(self, kind, thing, before=None, event_id="evt_1", livemode=False):
        raw = json.dumps({"id": event_id, "type": kind, "livemode": livemode, "data": {"object": thing, "previous_attributes": before}}).encode()
        stamp = int(time.time())
        sig = hmac.new(WHSEC.encode(), f"{stamp}.".encode() + raw, hashlib.sha256).hexdigest()
        return self.request(m.WEBHOOK, raw=raw, signature=f"t={stamp},v1={sig}")[0]["status"]

    def test_everyone_is_billed_on_the_first(self):
        for now, first in ((at(2027, 1, 16), at(2027, 2, 1, 12)), (at(2027, 12, 31, 23), at(2028, 1, 1, 12)),
                           (at(2027, 1, 1, 11), at(2027, 1, 1, 12)), (at(2027, 1, 1, 12), at(2027, 2, 1, 12))):
            self.assertEqual(m.next_first(now), first)
        self.assertEqual(m.first_payment(at(2027, 1, 1, 12))[1], 6000)
        self.assertEqual(m.first_payment(at(2027, 1, 17))[1], 3000)
        self.assertEqual(m.first_payment(at(2027, 1, 31, 13))[1], 0)

    def test_join_opens_a_prorated_subscription(self):
        seen, _ = self.join()
        self.assertEqual((seen["status"], seen["Location"]), (303, "https://checkout.stripe.com/c/pay/x"))
        self.assertIn("https://checkout.stripe.com", seen["Content-Security-Policy"])
        call = self.v1.checkout.sessions.create.call_args.args[0]
        self.assertEqual((call["mode"], call["customer_email"]), ("subscription", "fencer@example.invalid"))
        self.assertEqual(call["line_items"], [{"price": "price_m", "quantity": 1}])
        self.assertEqual(call["subscription_data"]["billing_cycle_anchor"], at(2027, 2, 1, 12))
        self.assertEqual(call["subscription_data"]["proration_behavior"], "create_prorations")
        self.assertNotIn("payment_method_types", call)

    def test_month_end(self):
        self.now = at(2027, 1, 31, 20)
        self.assertIn("nothing today", self.request()[1])
        self.join()
        self.assertEqual(self.v1.checkout.sessions.create.call_args.args[0]["subscription_data"]["proration_behavior"], "none")
        self.now = at(2027, 2, 1, 11)
        self.assertEqual(self.join()[0]["status"], 503)

    def test_member_cannot_join_twice(self):
        self.v1.customers.list.return_value = NS(data=[NS(id="cus_1")])
        for status, code in (("active", 409), ("past_due", 409), ("canceled", 303)):
            self.v1.subscriptions.list.return_value = NS(data=[NS(status=status, metadata={m.MARKER: "monthly"})])
            self.assertEqual(self.join()[0]["status"], code, status)
        self.assertEqual(self.v1.customers.list.call_args.args[0]["email"], "fencer@example.invalid")

    def test_drop_in_is_one_payment(self):
        self.assertEqual(self.request(fields={"plan": "drop-in"})[0]["status"], 303)
        call = self.v1.checkout.sessions.create.call_args.args[0]
        self.assertEqual((call["mode"], call["line_items"][0]["price"]), ("payment", "price_d"))
        self.assertNotIn("subscription_data", call)

    def test_bad_requests(self):
        for changes in ({"name": ""}, {"email": "nope"}, {"plan": "free"}, {"name": "x" * 101}):
            self.assertEqual(self.join(**changes)[0]["status"], 400, changes)
        self.assertEqual(self.request(fields={"plan": "drop-in"}, origin="https://evil.example")[0]["status"], 403)
        self.v1.checkout.sessions.create.assert_not_called()
        self.app.starts.extend([self.now] * m.STARTS_PER_HOUR)
        self.assertEqual(self.join()[0]["status"], 429)

    def test_wrong_price_or_live_key_stops_signups(self):
        self.v1.prices.list.return_value.data[0].unit_amount = 5000
        self.assertEqual(self.join()[0]["status"], 503)
        for key in ("", "sk_live_FAKEONLY123", "rk_live_FAKEONLY123"):
            self.assertFalse(m.Membership({"MEMBERSHIP_STRIPE_TEST_KEY": key}).enabled())

    def test_setup_creates_only_what_is_missing(self):
        self.app.set_up()
        self.v1.prices.create.assert_not_called(); self.v1.billing_portal.configurations.create.assert_not_called()

    def test_done_and_manage(self):
        session = NS(metadata={m.MARKER: "monthly"}, mode="subscription", status="complete", payment_status="paid", customer="cus_1",
                     created=self.now, amount_total=3000)
        self.v1.checkout.sessions.retrieve.return_value = session
        self.v1.billing_portal.sessions.create.return_value = NS(url="https://billing.stripe.com/p/session/x")
        self.assertIn("Welcome", self.request(m.DONE, query="session=" + SID)[1])
        self.assertEqual(self.request(m.MANAGE, fields={"session": SID})[0]["Location"], "https://billing.stripe.com/p/session/x")
        self.now += m.PORTAL_SECONDS + 1
        self.assertEqual(self.request(m.MANAGE, fields={"session": SID})[0]["status"], 403)
        session.payment_status = "unpaid"
        self.assertIn("still processing", self.request(m.DONE, query="session=" + SID)[1])
        session.status = "open"
        self.assertIn("haven't been charged", self.request(m.DONE, query="session=" + SID)[1])
        session.metadata = {}
        self.assertEqual(self.request(m.DONE, query="session=" + SID)[0]["status"], 404)
        self.assertEqual(self.request(m.DONE, query="session=<script>")[0]["status"], 404)

    def test_alerts(self):
        sub = {"metadata": {m.MARKER: "monthly", "member_name": "Example Fencer"}, "cancel_at_period_end": True}
        failed = {"parent": {"subscription_details": sub}, "amount_due": 6000, "billing_reason": "subscription_cycle", "next_payment_attempt": 1}
        cases = [("customer.subscription.created", sub, None, "New member"), ("customer.subscription.updated", sub, {"cancel_at_period_end": False}, "canceled"),
                 ("customer.subscription.updated", sub, {"items": {}}, None), ("customer.subscription.deleted", sub, None, "ended"),
                 ("invoice.payment_failed", failed, None, "Payment failed"), ("invoice.payment_failed", {**failed, "billing_reason": "subscription_create"}, None, None),
                 ("charge.dispute.created", {}, None, "disputed"), ("customer.subscription.created", {"metadata": {}}, None, None)]
        for i, (kind, thing, before, subject) in enumerate(cases):
            self.send.reset_mock()
            self.assertEqual(self.event(kind, thing, before, f"evt_{i}"), 200)
            if subject is None:
                self.send.assert_not_called()
            else:
                self.assertIn(subject, self.send.call_args.args[2]["Subject"])

    def test_webhook_retries_duplicates_and_forgeries(self):
        self.send.side_effect = OSError
        self.assertEqual(self.event("charge.dispute.created", {}), 503)
        self.send.side_effect = None
        self.assertEqual([self.event("charge.dispute.created", {}) for _ in range(2)], [200, 200])
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.event("charge.dispute.created", {}, event_id="evt_2", livemode=True), 400)
        self.assertEqual(self.request(m.WEBHOOK, raw=b"{}", signature="t=1,v1=bad")[0]["status"], 400)

    def test_server_ignores_membership_until_configured(self):
        from server import application_factory
        for app, status in ((m.Membership({}), "404"), (self.app, "200")):
            seen = []
            application_factory(membership=app)({"REQUEST_METHOD": "GET", "PATH_INFO": m.JOIN, "wsgi.input": BytesIO()}, lambda s, h: seen.append(s[:3]))
            self.assertEqual(seen, [status])


if __name__ == "__main__":
    unittest.main()
