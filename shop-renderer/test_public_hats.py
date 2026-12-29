"""Public checkout release, replay, rate cap and private status tests."""
from io import BytesIO
import re
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock
from urllib.parse import urlencode

from draft_ledger import DraftLedger
from production_queue import ProductionQueue
from public_hats import PublicHats, PublicSlots, HOURLY_MAX, CHECKOUT_PATH, STATUS_PATH
from storefront import ORIGIN
from test_production_payment import SID, SECRET

PUBLIC_SID="cs_live_publicsyntheticnotreal"

class PublicTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.ledger=DraftLedger(self.temp.name)
        self.queue=ProductionQueue(self.ledger,NS(secret=SECRET,public_status=Mock(return_value=("expired",None))),NS(approved={"Black":object()},provider=Mock()))
        self.env=dict(SHOP_LIVE_PUBLIC_HATS="enabled",SHOP_LIVE_CHECKOUT="enabled",
                      STRIPE_LIVE_PUBLISHABLE_KEY="pk_live_FAKEONLY"+"X"*24)
        self.runtime=NS(env=self.env,queue=self.queue,enabled=lambda:True)
        self.producer=Mock()
        self.producer.return_value.create.return_value=dict(session_id=PUBLIC_SID,client_secret=PUBLIC_SID+"_secret_fake",
                                                           subtotal=2700,shipping=509,tax=265,total=3474)
        self.clock=1700000000
        self.public=PublicHats(self.runtime,Mock(),clock=lambda:self.clock,producer=self.producer)
        self.fields={"color":"Black","quantity":"1","name":"Example Buyer","email":"example@example.invalid","line1":"123 Example Street","line2":"",
                     "city":"Charlotte","state":"NC","postal_code":"28202"}

    def request(self,path=CHECKOUT_PATH,method="GET",fields=None,origin=ORIGIN,query=""):
        body=urlencode(fields or {}).encode();capture={}
        env={"PATH_INFO":path,"REQUEST_METHOD":method,"CONTENT_LENGTH":str(len(body)),
             "CONTENT_TYPE":"application/x-www-form-urlencoded","HTTP_ORIGIN":origin,"wsgi.input":BytesIO(body),
             "QUERY_STRING":query}
        def respond(status,headers):capture.update(status=status,headers=dict(headers))
        html=b"".join(self.public.handle(env,respond)).decode()
        return capture,html

    def token(self):
        r,b=self.request()
        self.assertTrue(r["status"].startswith("200"),b)
        self.assertEqual(r["headers"]["Referrer-Policy"],"same-origin")
        return re.search(r'name="csrf" value="([^"]+)"',b)[1]

    def test_gate_requires_switch_and_healthy_queue(self):
        self.assertTrue(self.public.ready())
        with self.ledger.transaction() as db:
            db.execute("INSERT INTO live_payment_queue VALUES (?, 'review_required',1,0,0,'')",(SID,))
        self.assertFalse(self.public.ready())
        with self.ledger.transaction() as db:
            db.execute("UPDATE live_payment_queue SET state='submitted_verified'")
        self.assertTrue(self.public.ready())
        self.env["SHOP_LIVE_PUBLIC_HATS"]="disabled"
        self.assertFalse(self.public.ready())
        r,b=self.request()
        self.assertTrue(r["status"].startswith("503"))
        self.producer.assert_not_called()

    def test_origin_expiration_and_color(self):
        token=self.token()
        for fields,origin,code in [
            ({**self.fields,"csrf":token},"https://example.invalid","403"),
            ({**self.fields,"csrf":token,"color":"Dark Grey"},ORIGIN,"400"),
            ({**self.fields,"csrf":token+"x"},ORIGIN,"403")]:
            r,b=self.request(method="POST",fields=fields,origin=origin)
            self.assertTrue(r["status"].startswith(code),b)
        self.clock+=901
        r,b=self.request(method="POST",fields={**self.fields,"csrf":token})
        self.assertTrue(r["status"].startswith("403"))
        self.producer.assert_not_called()

    def test_real_slot_not_reused_and_status_private(self):
        token=self.token();fields={**self.fields,"csrf":token}
        r,b=self.request(method="POST",fields=fields)
        self.assertTrue(r["status"].startswith("200"),b)
        self.assertIn("Pay $34.74",b)
        self.assertIn("data-client-secret=",b)
        self.assertNotIn(self.fields["email"],b)
        self.assertEqual(r["headers"]["Cache-Control"],"no-store, private")
        kwargs=self.producer.return_value.create.call_args.kwargs
        self.assertEqual(kwargs["customer_email"],self.fields["email"])
        self.assertTrue(kwargs["return_url"].startswith(ORIGIN+STATUS_PATH+"?token="))
        status_token=kwargs["return_url"].split("token=")[1]
        r,b=self.request(method="POST",fields=fields)
        self.assertTrue(r["status"].startswith("409"))
        self.producer.return_value.create.assert_called_once()
        r,b=self.request(path=STATUS_PATH,query="token="+status_token)
        self.assertIn("without a completed payment",b)
        self.assertNotIn(PUBLIC_SID,b)
        r,b=self.request(path=STATUS_PATH,query="token="+status_token[:-1]+"x")
        self.assertTrue(r["status"].startswith("404"))
        self.env["SHOP_LIVE_PUBLIC_HATS"]="disabled"
        r,b=self.request(path=STATUS_PATH,query="token="+status_token)
        self.assertTrue(r["status"].startswith("200"))

    def test_status_reconciliation_and_resume_same_session(self):
        token=self.token()
        _,b=self.request(method="POST",fields={**self.fields,"csrf":token})
        reference=self.producer.return_value.create.call_args.kwargs["return_url"].split("token=")[1]
        query="token="+reference
        fake={**self.producer.return_value.create.return_value,"lines":[{"product":"dad-hat","color":"Black","quantity":1}]}
        self.queue.reader.mail_details=lambda sid:dict(lines=fake["lines"],total=3474,email="secret@example.invalid",jacket=False)
        self.queue.reader.public_status.return_value=("open_unpaid",fake)
        r,b=self.request(path=STATUS_PATH,query=query)
        self.assertIn("Resume secure payment",b)
        self.assertNotIn(fake["client_secret"],b)
        self.assertEqual(self.queue.status_counts(),{})
        r,b=self.request(path=STATUS_PATH,query=query+"&resume=1")
        self.assertIn(fake["client_secret"],b)
        self.assertIn("script-src",r["headers"]["Content-Security-Policy"])
        self.producer.return_value.create.assert_called_once()
        self.queue.reader.public_status.return_value=("expired",None)
        r,b=self.request(path=STATUS_PATH,query=query+"&resume=1")
        self.assertIn("without a completed payment",b)
        self.assertNotIn(fake["client_secret"],b)
        self.queue.reader.public_status.return_value=("paid",None)
        for _ in range(2):
            r,b=self.request(path=STATUS_PATH,query=query+"&session_id=forged&redirect_status=succeeded&payment_intent=forged")
            self.assertIn("Thank you for your order",b)
            self.assertIn("$34.74",b)
            self.assertIn("clear_live_cart=1",b)
            self.assertNotIn("secret@example.invalid",b)
            self.assertNotIn(PUBLIC_SID,b)
        self.assertEqual(self.queue.status_counts(),{"queued":1})
        self.assertEqual(self.queue.reader.public_status.call_count,4)
        self.producer.return_value.create.assert_called_once()

    def test_status_unavailable_does_not_invite_retry(self):
        token=self.token()
        self.request(method="POST",fields={**self.fields,"csrf":token})
        query="token="+self.producer.return_value.create.call_args.kwargs["return_url"].split("token=")[1]
        self.queue.reader.public_status.side_effect=OSError("synthetic")
        r,b=self.request(path=STATUS_PATH,query=query+"&resume=1")
        self.assertIn("Do not pay again yet",b)
        self.assertNotIn("Resume secure payment",b)
        self.assertEqual(self.queue.status_counts(),{})

    def test_paid_order_pages(self):
        self.request(method="POST",fields={**self.fields,"csrf":self.token()})
        query="token="+self.producer.return_value.create.call_args.kwargs["return_url"].split("token=")[1]
        provider=self.queue.worker.provider;provider.store="1"
        shipments=[]
        provider.lookup=lambda ref:dict(external_id=ref,store=1,shipments=shipments)
        def show(state):
            with self.ledger.transaction() as db:
                db.execute("INSERT OR REPLACE INTO live_payment_queue VALUES (?,?,1,0,0,'')",(PUBLIC_SID,state))
            return self.request(path=STATUS_PATH,query=query)[1]
        self.assertNotIn("email it to you",show("submitted_verified"))
        self.runtime.mail=NS(enabled=lambda:True)
        self.assertIn("email it to you",show("submitted_verified"))
        self.assertIn("order again",show("review_required"))
        shipments+=[{"tracking_url":None},{"tracking_url":"javascript:alert(1)"}]
        self.assertNotIn("Track your package",show("submitted_verified"))
        shipments.append({"tracking_url":"https://track.example/1"})
        b=show("submitted_verified")
        self.assertIn("on its way",b);self.assertIn('href="https://track.example/1"',b);self.assertNotIn("javascript:",b)

    def test_cart_quantity_signed_and_validated(self):
        r,b=self.request(query="quantity=3")
        self.assertIn("Steel Crown Dad Hat",b);self.assertIn("Quantity 3",b);self.assertIn("$81.00",b)
        token=re.search(r'name="csrf" value="([^"]+)"',b)[1]
        r,b=self.request(method="POST",fields={**self.fields,"csrf":token,"quantity":"2"})
        self.assertTrue(r["status"].startswith("403"))
        r,b=self.request(method="POST",fields={**self.fields,"csrf":token,"quantity":"3"})
        self.assertTrue(r["status"].startswith("200"),b)
        self.assertEqual(self.producer.return_value.create.call_args.args[0],[{"product":"dad-hat","color":"Black","quantity":3}])
        self.assertEqual(r["headers"]["Referrer-Policy"],"no-referrer")
        r,b=self.request(query="quantity=9")
        self.assertTrue(r["status"].startswith("400"))

    def test_global_cap_and_replay(self):
        slots=PublicSlots(self.ledger)
        for i in range(HOURLY_MAX):self.assertEqual(slots.reserve(f"{i:032x}",self.clock),"reserved")
        self.assertEqual(slots.reserve("a"*32,self.clock),"limited")
        self.assertEqual(slots.reserve("0"*32,self.clock),"duplicate")

if __name__=="__main__":unittest.main()

