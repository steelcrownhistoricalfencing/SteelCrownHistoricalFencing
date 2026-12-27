"""Synthetic WSGI and persistent single-pilot reservation tests; no network."""
import tempfile
import unittest
from io import BytesIO
from types import SimpleNamespace as NS
from urllib.parse import urlencode
from unittest.mock import Mock

from draft_ledger import DraftLedger
from live_pilot import LivePilot, PilotSlot, PATH, CAP
from owner_review import OwnerReview, ORIGIN
from production_queue import ProductionQueue
from production_preflight import ProductionHold
from test_owner_review import OWNER, auth
from test_production_payment import SID


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        ledger = DraftLedger(self.temp.name)
        self.queue = ProductionQueue(ledger,Mock(),NS(approved={"Black":object()},provider=Mock()))
        self.env = dict(OWNER,SHOP_LIVE_CHECKOUT="enabled",SHOP_LIVE_OWNER_PILOT="enabled",
                        STRIPE_LIVE_PUBLISHABLE_KEY="pk_live_FAKEONLY" + "X"*24)
        self.runtime = NS(env=self.env,enabled=Mock(return_value=True),start=Mock(return_value=True),queue=self.queue)
        self.producer = Mock()
        self.secret = SID+"_secret_FAKEONLY"
        self.producer.return_value.create.return_value = dict(session_id=SID,client_secret=self.secret,
                                                             subtotal=2700,shipping=509,tax=200,total=3409)
        self.owner = OwnerReview(Mock(),Mock(),env=self.env)
        self.pilot = LivePilot(self.owner,self.runtime,Mock(),self.producer)
        self.fields = {"csrf": self.owner.csrf("chris","live-pilot","create"),"color":"Black",
            "name":"Example & Buyer","email":"example@example.invalid","line1":"123 Example St","line2":"",
            "city":"Charlotte","state":"NC","postal_code":"28202"}

    def request(self, method="GET", header=None, fields=None, origin=ORIGIN, pilot=None, query="utm_source=chatgpt.com"):
        raw = urlencode(fields if fields is not None else self.fields).encode()
        env = {"REQUEST_METHOD":method,"PATH_INFO":PATH,"wsgi.input":BytesIO(raw),
               "CONTENT_LENGTH":str(len(raw)),"CONTENT_TYPE":"application/x-www-form-urlencoded",
               "HTTP_ORIGIN":origin,"QUERY_STRING":query}
        if header is not None: env["HTTP_AUTHORIZATION"] = header
        capture = {}
        def respond(status,headers): capture.update(status=status,headers=dict(headers))
        body = b"".join((pilot or self.pilot).handle(env,respond)).decode()
        return capture,body

    def test_private_disabled(self):
        self.env["SHOP_LIVE_OWNER_PILOT"]="disabled"
        r,b=self.request()
        self.assertTrue(r["status"].startswith("401"))
        r,b=self.request(header=auth())
        self.assertIn("Not released yet",b)
        r,b=self.request("POST",auth())
        self.assertTrue(r["status"].startswith("503"))
        self.runtime.start.assert_not_called()
        self.producer.assert_not_called()

    def test_origin_csrf_and_validation(self):
        r,b=self.request("POST",auth(),origin="https://example.invalid")
        self.assertTrue(r["status"].startswith("403"))
        for field,value,code in (("csrf","wrong","403"),("color","Dark Grey","400"),
                                 ("email","notemail","400"),("postal_code","bad","400")):
            r,b=self.request("POST",auth(),{**self.fields,field:value})
            self.assertTrue(r["status"].startswith(code),r["status"])
        self.producer.assert_not_called()
        self.assertEqual(PilotSlot(self.queue.ledger).status(),"available")

    def test_one_payment_secret_one_attempt_and_status(self):
        r,b=self.request(header=auth())
        self.assertIn("Calculate total",b)
        r,b=self.request("POST",auth())
        self.assertTrue(r["status"].startswith("200"),b)
        self.assertIn(self.secret,b)
        self.assertIn("Pay $34.09",b)
        self.assertIn("stripe.initCheckoutElementsSdk",b)
        self.assertNotIn(self.fields["email"],b)
        self.assertEqual(r["headers"]["Cache-Control"],"no-store, private")
        self.assertIn("frame-ancestors 'none'",r["headers"]["Content-Security-Policy"])
        self.assertIn("https://js.stripe.com",r["headers"]["Content-Security-Policy"])
        args,kwargs=self.producer.return_value.create.call_args
        self.assertEqual(args[0],[{"product":"dad-hat","color":"Black","quantity":1}])
        self.assertEqual(kwargs,{"customer_email":self.fields["email"],"max_total":CAP})
        restarted=LivePilot(self.owner,self.runtime,Mock(),self.producer)
        r,b=self.request(header=auth(),pilot=restarted,query="session_id=forged")
        self.assertIn("waiting for independently verified payment",b)
        self.assertNotIn(self.secret,b)
        r,b=self.request("POST",auth(),pilot=restarted)
        self.assertTrue(r["status"].startswith("409"))
        self.producer.return_value.create.assert_called_once()
        with self.queue.ledger.transaction() as db:
            db.execute("INSERT INTO live_payment_queue VALUES (?, 'submitted_verified',1,0,0,'')",(SID,))
        r,b=self.request(header=auth(),pilot=restarted)
        self.assertIn("Printful order submission verified",b)
        self.assertNotIn(self.secret,self.queue.ledger.path.read_bytes().decode("utf-8",errors="ignore"))

    def test_failed_producer_cannot_be_retried(self):
        self.producer.return_value.create.side_effect=ProductionHold("intentionally private")
        r,b=self.request("POST",auth())
        self.assertTrue(r["status"].startswith("503"))
        self.assertNotIn("intentionally private",b)
        self.assertEqual(PilotSlot(self.queue.ledger).status(),"reserved")
        r,b=self.request("POST",auth())
        self.assertTrue(r["status"].startswith("409"))
        self.producer.return_value.create.assert_called_once()

    def test_slot_claim_atomic(self):
        slots=[PilotSlot(self.queue.ledger),PilotSlot(DraftLedger(self.temp.name))]
        self.assertTrue(slots[0].reserve())
        self.assertFalse(slots[1].reserve())

if __name__ == "__main__":
    unittest.main()
