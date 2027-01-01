"""Order emails are sent once, retried safely, and never touch an order."""
import tempfile
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from checkout import digest
from draft_ledger import DraftLedger
from order_mail import RETRY, TRACK_EVERY, TRACK_FOR, OrderMail, gmail
from production_preflight import ProductionHold
from production_queue import ProductionQueue
from live_catalog import LiveCatalog
from public_shop import PublicSlots, status_token
from storefront import CONTACT

SID = "cs_live_" + "A" * 24
REF = "sc-" + digest("live:" + SID)[:24]


class GmailTests(TestCase):
    def test_pasted_app_password_spaces_are_dropped(self):
        with patch("order_mail.smtplib.SMTP_SSL") as smtp:
            gmail("club@example.com", " abcd\u00a0efgh ijkl mnop\n", "message")
        smtp.return_value.__enter__.return_value.login.assert_called_once_with("club@example.com", "abcdefghijklmnop")


class MailTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.now, self.out, self.broken = 1_700_000_000, [], None
        self.env = {"SHOP_MAIL_USER": "shop@example.com", "SHOP_MAIL_PASSWORD": "app password"}
        self.details = {"email": "buyer@example.com", "total": 11330, "lines": [
            {"product": "team-jacket", "variant": "L", "quantity": 1, "name": "O’BRIEN"},
            {"product": "dad-hat", "variant": "Black", "quantity": 2, "name": ""}]}
        self.order = {"external_id": REF, "status": "pending", "shipments": []}
        ledger = DraftLedger(temp.name)
        self.reader = NS(secret=b"k" * 32, mail_details=lambda sid: self.details)
        self.queue = ProductionQueue(ledger, self.reader, None, clock=lambda: self.now)
        slots = PublicSlots(ledger); slots.reserve("a" * 32, self.now); slots.attach("a" * 32, SID)
        self.mail = self.make(ledger)

    def make(self, ledger):
        def send(user, password, message):
            if self.broken:
                raise self.broken
            self.out.append(message)
        return OrderMail(self.env, ledger, self.reader, NS(lookup=lambda ref: self.order), LiveCatalog({}), send=send, clock=lambda: self.now)

    def state(self, state):
        with self.queue.ledger.transaction() as db:
            db.execute("INSERT OR REPLACE INTO live_payment_queue VALUES (?,?,1,0,0,'')", (SID, state))

    def drain(self):
        """Everything due now, as (to, subject, text)."""
        self.out.clear()
        for _ in range(20):
            if not self.mail.run_one():
                return [(m["To"], m["Subject"], m.get_content()) for m in self.out]
        self.fail("mail loop did not settle")

    def test_confirmation_once_with_private_status_link(self):
        self.assertEqual(self.drain(), [])  # nobody has paid
        self.state("submitted_verified")
        customer, owner = self.drain()
        self.assertEqual((customer[0], owner[0]), ("buyer@example.com", CONTACT))
        self.assertIn('1 x Steel Crown Team Jacket, Size L, "O’BRIEN" on the back\n2 x Steel Crown Dad Hat, Black · One size, adjustable\n', customer[2])
        self.assertIn("$113.30", customer[2])
        self.assertIn("/shop/order?token=" + status_token(b"k" * 32, "a" * 32), customer[2])
        self.assertNotIn("buyer@example.com", owner[2])
        self.assertNotIn("token=", owner[2])
        self.assertIn(REF, owner[2])
        self.mail = self.make(self.queue.ledger)  # restart
        self.assertEqual(self.drain(), [])

    def test_stuck_order_alerts_owner_once(self):
        self.state("review_required")
        subjects = [m[1] for m in self.drain()]
        self.assertEqual(subjects[0], "ACTION NEEDED: a paid order is stuck")
        self.assertEqual(len(subjects), 3)
        self.now += 86400
        self.assertEqual(self.drain(), [])

    def test_each_shipment_is_mailed_once(self):
        self.state("submitted_verified"); self.drain()
        self.now += TRACK_EVERY - 1
        self.order["shipments"] = [{"id": 1, "tracking_url": "https://track.example/1"},
                                   {"id": 2, "tracking_url": "javascript:alert(1)"}, {"id": 3, "tracking_url": None}]
        self.assertEqual(self.drain(), [])  # checked at most hourly
        self.now += 1
        (to, subject, text), = self.drain()
        self.assertEqual((to, subject), ("buyer@example.com", "Your Steel Crown order has shipped"))
        self.assertIn("https://track.example/1", text)
        self.order["shipments"].append({"id": 4, "tracking_url": "https://track.example/4"})
        self.order["status"] = "fulfilled"
        self.now += TRACK_EVERY
        self.assertEqual(len(self.drain()), 1)
        self.order["shipments"].append({"id": 5, "tracking_url": "https://track.example/5"})
        self.now += TRACK_EVERY
        self.assertEqual(self.drain(), [])  # finished

    def test_tracking_stops_eventually(self):
        self.state("submitted_verified"); self.drain()
        self.now += TRACK_FOR
        self.order["shipments"] = [{"id": 1, "tracking_url": "https://track.example/1"}]
        self.assertEqual(self.drain(), [])

    def test_failure_is_retried_without_leaking_or_changing_the_order(self):
        self.state("submitted_verified")
        self.broken = OSError("password rejected for buyer@example.com")
        with self.assertLogs("order_mail", "WARNING") as logs:
            self.assertEqual(self.drain(), [])
        self.assertNotIn("buyer", "".join(logs.output)); self.assertNotIn("password", "".join(logs.output))
        self.assertEqual(self.queue.status_counts(), {"submitted_verified": 1})
        self.broken = None
        self.assertEqual(self.drain(), [])
        self.now += RETRY
        self.assertEqual(len(self.drain()), 2)

    def test_off_without_credentials(self):
        self.env.pop("SHOP_MAIL_PASSWORD")
        self.state("submitted_verified")
        self.assertFalse(self.mail.run_one())

    def test_unusable_customer_address_is_skipped(self):
        self.state("submitted_verified")
        self.details["email"] = "a@example.com,b@example.com"
        self.assertEqual([m[0] for m in self.drain()], [CONTACT])
        self.assertRaises(ProductionHold, self.mail_details_unpaid)

    def mail_details_unpaid(self):
        from production_payment import ProductionStripeReader
        reader = object.__new__(ProductionStripeReader)
        reader.env = {"SHOP_LIVE_PAYMENT_VERIFICATION": "enabled"}
        session = {"id": SID, "livemode": True, "payment_status": "unpaid",
                   "metadata": {"sc_live_mode": "steel_crown_live_v2", "sc_live_lines": "[]"}}
        reader.client = NS(v1=NS(checkout=NS(sessions=NS(retrieve=lambda sid: NS(to_dict=lambda: session)))))
        reader.mail_details(SID)
