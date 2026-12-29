"""The whole-cart checkout and order pages. Synthetic data, no network."""
from html import unescape
from io import BytesIO
import json
import re
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock
from urllib.parse import urlencode

from draft_ledger import DraftLedger
from live_catalog import Approved, LiveCatalog
from production_queue import ProductionQueue
from public_shop import CHECKOUT_PATH, HOURLY_MAX, STATUS_PATH, PublicShop, PublicSlots, approval
from storefront import ORIGIN, SITE
from test_production_payment import SECRET, SID, line

NAMED = line("team-jacket", "M", 1, "O’BRIEN")
HAT = line("dad-hat", "Black", 2)
PHOTO = "https://files.cdn.printful.com/back.jpg"


class ShopTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.ledger = DraftLedger(temp.name)
        self.env = {key: "enabled" for key in ("SHOP_LIVE_CHECKOUT", "SHOP_LIVE_PUBLIC_HATS", "SHOP_LIVE_SELL_JACKETS", "SHOP_LIVE_NAMED_JACKETS")}
        self.env["STRIPE_LIVE_PUBLISHABLE_KEY"] = "pk_live_FAKEONLY" + "X" * 24
        reader = NS(secret=SECRET, public_status=Mock(return_value=("expired", None)),
                    mail_details=lambda sid: {"lines": [HAT, NAMED], "total": 13799, "email": "secret@example.invalid"})
        self.queue = ProductionQueue(self.ledger, reader, NS(provider=Mock(store="1", lookup=lambda ref: None)))
        self.runtime = NS(env=self.env, queue=self.queue, enabled=lambda: True, mail=None,
                          catalog=LiveCatalog(self.env, art=object(), hats={"Black": Approved(1, 2, "a" * 64)}))
        self.producer = Mock()
        self.producer.return_value.create.return_value = self.result = dict(session_id=SID, client_secret=SID + "_secret_fake",
                                                                            subtotal=12300, shipping=1338, tax=161, total=13799)
        self.clock = 1700000000
        self.shop = PublicShop(self.runtime, clock=lambda: self.clock, producer=self.producer, photos={"O’BRIEN": PHOTO}.get)
        self.fields = {"name": "Example Buyer", "email": "example@example.invalid", "line1": "123 Example Street", "line2": "",
                       "city": "Charlotte", "state": "NC", "postal_code": "28202"}

    def request(self, path=CHECKOUT_PATH, method="GET", fields=None, origin=ORIGIN, query=""):
        body = urlencode(fields or {}).encode(); seen = {}
        env = {"PATH_INFO": path, "REQUEST_METHOD": method, "CONTENT_LENGTH": str(len(body)), "QUERY_STRING": query,
               "CONTENT_TYPE": "application/x-www-form-urlencoded", "HTTP_ORIGIN": origin, "wsgi.input": BytesIO(body)}
        html = b"".join(self.shop.handle(env, lambda s, h: seen.update(h, status=s[:3]))).decode()
        return seen, html

    def cart(self, *lines, origin=SITE, approve=True):
        """What the website sends when the customer selects Check out."""
        items = [{**x, "approval": approval(SECRET, x["name"]) if x["name"] and approve else "", "photo": "ignored"} for x in lines]
        return self.request(method="POST", fields={"cart": json.dumps(items)}, origin=origin)

    def address(self, html, **changes):
        hidden = {k: unescape(re.search(f'name="{k}" value="([^"]*)"', html)[1]) for k in ("csrf", "cart")}
        return self.request(method="POST", fields={**self.fields, **hidden, **changes})

    def pay(self, *lines):
        _, html = self.cart(*(lines or (HAT, NAMED)))
        return self.address(html)

    def status(self, extra="", state=None):
        if state:
            with self.ledger.transaction() as db:
                db.execute("INSERT OR REPLACE INTO live_payment_queue VALUES (?,?,1,0,0,'')", (SID, state))
        token = self.producer.return_value.create.call_args.kwargs["return_url"].split("token=")[1]
        return self.request(path=STATUS_PATH, query="token=" + token + extra)

    def test_mixed_cart_becomes_one_checkout(self):
        seen, html = self.cart(HAT, NAMED)
        self.assertEqual(seen["status"], "200", html)
        for text in ("Steel Crown Dad Hat", "Quantity 2", "$54.00", "Steel Crown Team Jacket", 'class="name">O’BRIEN<', "can't be returned", PHOTO):
            self.assertIn(text, html)
        self.assertIn("https://files.cdn.printful.com", seen["Content-Security-Policy"])
        self.assertNotIn("script-src", seen["Content-Security-Policy"])
        self.assertEqual(seen["Referrer-Policy"], "same-origin")
        seen, html = self.address(html)
        self.assertEqual(seen["status"], "200", html)
        self.assertIn("Pay $137.99", html)
        self.assertIn("Steel Crown Dad Hat", html); self.assertIn("O’BRIEN", html)
        self.assertNotIn(self.fields["email"], html)
        self.assertEqual((seen["Cache-Control"], seen["Referrer-Policy"]), ("no-store, private", "no-referrer"))
        self.assertIn("script-src", seen["Content-Security-Policy"])
        call = self.producer.return_value.create.call_args
        self.assertEqual(call.args[0], [HAT, NAMED])
        self.assertEqual(call.kwargs["customer_email"], self.fields["email"])
        self.assertTrue(call.kwargs["return_url"].startswith(ORIGIN + STATUS_PATH + "?token="))

    def test_name_needs_its_own_preview_approval(self):
        self.assertEqual(self.cart(NAMED, approve=False)[0]["status"], "409")
        forged = [{**NAMED, "approval": approval(SECRET, "SMITH")}]
        self.assertEqual(self.request(method="POST", fields={"cart": json.dumps(forged)}, origin=SITE)[0]["status"], "409")
        self.assertEqual(self.shop.approve("O’BRIEN"), approval(SECRET, "O’BRIEN"))
        self.assertIsNone(self.shop.approve(""))
        # An approval covers every size of the same name.
        self.assertEqual(self.cart({**NAMED, "variant": "XL"})[0]["status"], "200")

    def test_cart_cannot_change_after_the_address_page(self):
        _, html = self.cart(HAT)
        for change in ({"cart": json.dumps([{**HAT, "quantity": 1}])}, {"cart": json.dumps([NAMED])}, {"csrf": "bad"}):
            self.assertEqual(self.address(html, **change)[0]["status"], "403")
        self.clock += 1801
        self.assertEqual(self.address(html)[0]["status"], "403")
        self.producer.assert_not_called()

    def test_bad_requests(self):
        self.assertEqual(self.cart(HAT, origin="https://evil.example")[0]["status"], "403")
        for cart in ("", "{}", "[]", "[1]", '[{"product":"dad-hat"}]', json.dumps([{**HAT, "quantity": 9}]), json.dumps([{**HAT, "variant": "Pink"}]), "9" * 17000):
            self.assertEqual(self.request(method="POST", fields={"cart": cart}, origin=SITE)[0]["status"], "400", cart[:30])
        _, html = self.cart(HAT)
        for change in ({"name": ""}, {"email": "nope"}, {"state": "XX"}, {"postal_code": "1"}, {"line1": ""}):
            self.assertEqual(self.address(html, **change)[0]["status"], "400")
        fields = {**self.fields, "csrf": "x", "cart": "[]"}
        self.assertEqual(self.request(method="POST", fields=fields, origin=SITE)[0]["status"], "403")
        seen, _ = self.request()
        self.assertEqual((seen["status"], seen["Location"]), ("303", SITE + "/shop/cart/"))
        self.producer.assert_not_called()

    def test_each_switch(self):
        for key, lines in (("SHOP_LIVE_PUBLIC_HATS", (HAT,)), ("SHOP_LIVE_SELL_JACKETS", (NAMED,)), ("SHOP_LIVE_NAMED_JACKETS", (NAMED,))):
            _, html = self.cart(*lines)
            self.env[key] = "disabled"
            self.assertEqual(self.cart(*lines)[0]["status"], "409", key)
            self.assertEqual(self.address(html)[0]["status"], "409", key)  # closed while typing
            self.env[key] = "enabled"
        self.producer.assert_not_called()
        self.assertTrue(self.shop.catalog()["products"]["team-jacket"]["names"])
        self.env["SHOP_LIVE_CHECKOUT"] = "disabled"
        self.assertEqual(self.cart(HAT)[0]["status"], "503")
        self.assertFalse(any(p["on_sale"] for p in self.shop.catalog()["products"].values()))

    def test_stuck_order_pauses_the_store(self):
        self.assertTrue(self.shop.open())
        self.pay()
        self.status(state="review_required")
        self.assertFalse(self.shop.open())
        self.status(state="submitted_verified")
        self.assertTrue(self.shop.open())

    def test_checkout_is_not_reused_and_status_is_private(self):
        _, html = self.cart(HAT)
        self.assertEqual(self.address(html)[0]["status"], "200")
        self.assertEqual(self.address(html)[0]["status"], "409")
        self.producer.return_value.create.assert_called_once()
        seen, html = self.status()
        self.assertIn("without a completed payment", html); self.assertNotIn(SID, html)
        self.assertEqual(self.status("x")[0]["status"], "404")
        self.env["SHOP_LIVE_CHECKOUT"] = "disabled"
        self.assertEqual(self.status()[0]["status"], "200")

    def test_resume_then_paid(self):
        self.pay()
        read = self.queue.reader.public_status
        read.return_value = ("open_unpaid", {**self.result, "lines": [HAT, NAMED]})
        _, html = self.status()
        self.assertIn("Resume secure payment", html); self.assertNotIn(self.result["client_secret"], html)
        self.assertEqual(self.queue.status_counts(), {})
        seen, html = self.status("&resume=1")
        self.assertIn(self.result["client_secret"], html); self.assertIn("O’BRIEN", html)
        self.assertIn("script-src", seen["Content-Security-Policy"])
        read.return_value = ("expired", None)
        self.assertNotIn(self.result["client_secret"], self.status("&resume=1")[1])
        read.return_value = ("paid", None)
        for _ in range(2):
            _, html = self.status("&session_id=forged&redirect_status=succeeded")
            for text in ("Thank you for your order", "$137.99", "Steel Crown Dad Hat", "O’BRIEN", "clear_cart=1"):
                self.assertIn(text, html)
            self.assertNotIn("secret@example.invalid", html); self.assertNotIn(SID, html)
        self.assertEqual(self.queue.status_counts(), {"queued": 1})
        self.producer.return_value.create.assert_called_once()

    def test_unverified_payment_does_not_invite_retry(self):
        self.pay()
        self.queue.reader.public_status.side_effect = OSError("synthetic")
        _, html = self.status("&resume=1")
        self.assertIn("Do not pay again yet", html); self.assertNotIn("Resume secure payment", html)
        self.assertEqual(self.queue.status_counts(), {})

    def test_shipped_orders(self):
        self.pay()
        shipments = []
        self.queue.worker.provider.lookup = lambda ref: dict(external_id=ref, store=1, shipments=shipments)
        html = self.status(state="submitted_verified")[1]
        self.assertNotIn("email it to you", html); self.assertIn("separate packages", html)
        self.runtime.mail = NS(enabled=lambda: True)
        self.assertIn("email it to you", self.status()[1])
        self.assertIn("order again", self.status(state="review_required")[1])
        shipments += [{"tracking_url": None}, {"tracking_url": "javascript:alert(1)"}]
        self.assertNotIn("Track ", self.status(state="submitted_verified")[1])
        shipments.append({"tracking_url": "https://track.example/1"})
        html = self.status()[1]
        self.assertIn("on its way", html); self.assertIn("Track your package", html); self.assertNotIn("javascript:", html)
        shipments.append({"tracking_url": "https://track.example/2"})
        self.assertIn("Track package 2", self.status()[1])

    def test_global_cap_and_replay(self):
        slots = PublicSlots(self.ledger)
        for i in range(HOURLY_MAX):
            self.assertEqual(slots.reserve(f"{i:032x}", self.clock), "reserved")
        self.assertEqual(slots.reserve("a" * 32, self.clock), "limited")
        self.assertEqual(slots.reserve("0" * 32, self.clock), "duplicate")


if __name__ == "__main__":
    unittest.main()
