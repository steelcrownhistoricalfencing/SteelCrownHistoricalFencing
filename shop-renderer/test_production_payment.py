"""Synthetic live-shaped objects only; no network or credential access."""
import copy
import hashlib
import hmac
import json
import time
import unittest

from production_payment import (MARKER, ProductionStripeReader, sign_checkout_plan,
                                verify_event, verify_paid_plan)
from production_preflight import ProductionHold

SID = "cs_live_" + "SESSIONPLACEHOLDER"
PRICE = "price_" + "PRICEPLACEHOLDER"
ACCOUNT = "acct_" + "ACCOUNTPLACEHOLDER"
# Synthetic fixture; not a configured Stripe product category.
TAX = "txcd_" + "12345678"
SECRET = b"x" * 32
WEBHOOK = "whsec_" + "not-a-real-webhook"
ADDRESS = {"country":"US","state":"NC","postal_code":"28012","city":"Belmont",
           "line1":"1 Example Road","line2":None}
LINES = [{"product":"dad-hat","color":"Black","quantity":1},
         {"product":"dad-hat","color":"Dark Grey","quantity":2}]


def fixtures():
    metadata = sign_checkout_plan(SECRET, SID, PRICE, LINES, "STANDARD", 469, ADDRESS)
    session = {"id":SID,"object":"checkout.session","livemode":True,"metadata":metadata,
        "mode":"payment","status":"complete","payment_status":"paid","currency":"usd",
        "amount_subtotal":8100,"amount_total":9169,
        "automatic_tax":{"enabled":True,"status":"complete"},
        "collected_information":{"shipping_details":{"name":"Example Buyer","address":copy.deepcopy(ADDRESS)}},
        "total_details":{"amount_discount":0,"amount_shipping":469,"amount_tax":600},
        "shipping_cost":{"amount_subtotal":469,"amount_tax":33,"amount_total":502}}
    price = {"id":PRICE,"livemode":True,"active":True,"type":"one_time","currency":"usd",
        "unit_amount":2700,"tax_behavior":"exclusive","custom_unit_amount":None,
        "product":{"id":"prod_example","object":"product","livemode":True,
                   "active":True,"tax_code":TAX}}
    items = {"has_more":False,"data":[
        {"quantity":3,"currency":"usd","price":{"id":PRICE,"livemode":True},
         "amount_subtotal":8100,"amount_tax":567,"amount_total":8667,"amount_discount":0}]}
    return session,items,price


class PaymentTests(unittest.TestCase):
    def verify(self,s,i,p):
        return verify_paid_plan(s,i,p,secret=SECRET,expected_price=PRICE,expected_tax_code=TAX)

    def test_valid(self):
        s,i,p=fixtures()
        plan=self.verify(s,i,p)
        self.assertEqual(plan.shipping_cents,469)
        self.assertEqual(plan.lines,LINES)
        self.assertEqual(plan.shipping,"STANDARD")
        self.assertNotIn("Example Road",json.dumps(s["metadata"]))

    def test_public_status_matches_real_signed_session_and_expiry(self):
        from types import SimpleNamespace as NS
        from unittest.mock import Mock
        s,_,_=fixtures()
        s.update(ui_mode="elements", status="open", payment_status="unpaid",
                 client_secret=SID+"_secret_fake", permissions={"update_shipping_details":"server_only"})
        read=Mock(return_value=Result(s))
        reader=object.__new__(ProductionStripeReader)
        reader.env={"SHOP_LIVE_PAYMENT_VERIFICATION":"enabled"}
        reader.hat_price=PRICE;reader.secret=SECRET
        reader.client=NS(v1=NS(checkout=NS(sessions=NS(retrieve=read))))
        state,result=reader.public_status(SID)
        self.assertEqual(state,"open_unpaid")
        self.assertEqual(result["total"],9169)
        s["status"]="expired"
        self.assertEqual(reader.public_status(SID),("expired",None))
        s.update(status="complete",payment_status="paid")
        self.assertEqual(reader.public_status(SID),("paid",None))
        s["payment_status"]="unpaid"
        self.assertEqual(reader.public_status(SID),("payment_pending",None))
        s["metadata"]["sc_live_signature"]="0"*64
        with self.assertRaises(ProductionHold):reader.public_status(SID)
        with self.assertRaises(ProductionHold):reader.public_status(SID,jacket=True)

    def test_changed_data_fails_closed(self):
        alterations=[
            lambda s,i,p: s.update(livemode=False),
            lambda s,i,p: s.update(payment_status="unpaid"),
            lambda s,i,p: s.update(id="cs_live_"+"OTHERSESSION"),
            lambda s,i,p: s["metadata"].update(sc_live_shipping="EXPRESS"),
            lambda s,i,p: s["metadata"].update(sc_live_shipping_cents="1"),
            lambda s,i,p: s["metadata"].update(sc_live_lines=json.dumps(LINES[:1])),
            lambda s,i,p: s["metadata"].update(sc_live_signature="0"*64),
            lambda s,i,p: s["collected_information"]["shipping_details"]["address"].update(line1="2 Example Road"),
            lambda s,i,p: s["automatic_tax"].update(status="failed"),
            lambda s,i,p: s["total_details"].update(amount_tax=0),
            lambda s,i,p: s["shipping_cost"].update(amount_subtotal=0),
            lambda s,i,p: s.update(amount_total=1),
            lambda s,i,p: i.update(has_more=True),
            lambda s,i,p: i["data"][0].update(quantity=2),
            lambda s,i,p: i["data"][0]["price"].update(id="price_otherexample"),
            lambda s,i,p: p.update(unit_amount=1950),
            lambda s,i,p: p.update(tax_behavior="inclusive"),
            lambda s,i,p: p["product"].update(tax_code="txcd_"+"00000000"),
            lambda s,i,p: p.update(active=False),
        ]
        for alter in alterations:
            with self.subTest(alter=alter):
                s,i,p=fixtures(); alter(s,i,p)
                with self.assertRaises(ProductionHold):
                    self.verify(s,i,p)

    def test_jacket_refused(self):
        with self.assertRaises(ProductionHold):
            sign_checkout_plan(SECRET,SID,PRICE,[{"product":"team-jacket","size":"M",
                "quantity":1,"name":"","preview_id":""}],"STANDARD",469,ADDRESS)

    def test_disabled_reader(self):
        with self.assertRaises(ProductionHold):
            ProductionStripeReader(env={})

    def event(self, kind="checkout.session.completed", paid=True, live=True, account=None, stamp=None):
        stamp=int(time.time()) if stamp is None else stamp
        body={"id":"evt_example","object":"event","livemode":live,"created":stamp,"type":kind,
              "data":{"object":{"id":SID,"object":"checkout.session","livemode":live,
               "payment_status":"paid" if paid else "unpaid","metadata":{"sc_live_mode":MARKER}}}}
        if account is not None: body["account"]=account
        raw=json.dumps(body).encode()
        sig=hmac.new(WEBHOOK.encode(),str(stamp).encode()+b"."+raw,hashlib.sha256).hexdigest()
        return raw,f"t={stamp},v1={sig}"

    def test_webhook_rejects_forged_stale_sandbox_foreign(self):
        for kwargs in ({"live":False},{"account":"acct_foreignexample"},{"stamp":int(time.time())-600}):
            with self.assertRaises(ProductionHold):
                verify_event(*self.event(**kwargs),WEBHOOK,ACCOUNT)
        raw,sig=self.event()
        with self.assertRaises(ProductionHold):
            verify_event(raw+b" ",sig,WEBHOOK,ACCOUNT)

    def test_webhook_paid_only(self):
        for kind in ("checkout.session.completed","checkout.session.async_payment_succeeded"):
            self.assertEqual(verify_event(*self.event(kind=kind),WEBHOOK,ACCOUNT),SID)
        self.assertIsNone(verify_event(*self.event(paid=False),WEBHOOK,ACCOUNT))
        self.assertIsNone(verify_event(*self.event(kind="checkout.session.async_payment_failed"),WEBHOOK,ACCOUNT))

class Result:
    def __init__(self,data): self.data=data
    def to_dict(self): return copy.deepcopy(self.data)


class ReaderTests(unittest.TestCase):
    def fixture(self):
        from types import SimpleNamespace as NS
        s,i,p=fixtures()
        env={"SHOP_LIVE_PAYMENT_VERIFICATION":"enabled","STRIPE_LIVE_SECRET_KEY":"rk_live_"+"x"*30,
            "STRIPE_LIVE_ACCOUNT_ID":ACCOUNT,"STRIPE_LIVE_HAT_PRICE_ID":PRICE,
            "STRIPE_LIVE_HAT_TAX_CODE":TAX,"STRIPE_LIVE_WEBHOOK_SECRET":WEBHOOK,
            "SHOP_LIVE_PLAN_SECRET":SECRET.hex()}
        # Synthetic account data; adapter has no live network capability in tests.
        account={"id":ACCOUNT,"charges_enabled":True,"payouts_enabled":True}
        settings={"livemode":True,"status":"active"}
        regs={"has_more":False,"data":[{"livemode":True,"status":"active","country":"US",
                                       "country_options":{"us":{"state":"NC"}}}]}
        c=NS(v1=NS(
            accounts=NS(retrieve_current=lambda:Result(account)),
            tax=NS(settings=NS(retrieve=lambda:Result(settings)),
                registrations=NS(list=lambda params:Result(regs))),
            prices=NS(retrieve=lambda price,params:Result(p)),
            checkout=NS(sessions=NS(retrieve=lambda sid,params:Result(s),
                line_items=NS(list=lambda sid,params:Result(i))))))
        return env,c,account,settings,regs

    def test_reader_executes_only_read_path(self):
        env,c,_,_,_=self.fixture()
        reader=ProductionStripeReader(env,client=c)
        self.assertEqual(reader.verified_plan(SID).shipping_cents,469)
        env["SHOP_LIVE_PAYMENT_VERIFICATION"]="disabled"
        with self.assertRaises(ProductionHold): reader.verified_plan(SID)

    def test_mismatch_or_unverified_registration_halts(self):
        for change in ("account","payouts","tax","registration","sandbox_registration","paginated"):
            with self.subTest(change=change):
                env,c,account,settings,regs=self.fixture()
                if change=="account": account["id"]="acct_wrongaccount"
                if change=="payouts": account["payouts_enabled"]=False
                if change=="tax": settings["status"]="pending"
                if change=="registration": regs["data"]=[]
                if change=="sandbox_registration": regs["data"][0]["livemode"]=False
                if change=="paginated": regs["has_more"]=True
                with self.assertRaises(ProductionHold): ProductionStripeReader(env,client=c).verified_plan(SID)

    def test_mixed_test_and_live_credentials_rejected(self):
        for field,val in (("STRIPE_LIVE_SECRET_KEY","rk_test_"+"x"*30),
                          ("STRIPE_TEST_HAT_PRICE_ID",PRICE),
                          ("STRIPE_TEST_WEBHOOK_SECRET",WEBHOOK),
                          ("STRIPE_LIVE_SECRET_KEY","sk_live_"+"x"*30)):
            env,c,_,_,_=self.fixture(); env[field]=val
            with self.assertRaises(ProductionHold): ProductionStripeReader(env,client=c)

