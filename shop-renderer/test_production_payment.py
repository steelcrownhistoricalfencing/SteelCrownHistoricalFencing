"""Synthetic live-shaped objects only; no network or credential access."""
import copy
import hashlib
import hmac
import json
import time
import unittest

from live_catalog import Approved, LiveCatalog
from production_payment import (MARKER, ProductionStripeReader, sign_checkout_plan,
                                verify_event, verify_paid_plan)
from production_preflight import ProductionHold
from standard_jacket import PRICE_ID as JACKET_PRICE, TAX_CODE as JACKET_TAX

SID = "cs_live_" + "SESSIONPLACEHOLDER"
PRICE = "price_" + "PRICEPLACEHOLDER"
ACCOUNT = "acct_" + "ACCOUNTPLACEHOLDER"
# Synthetic fixture; not a configured Stripe product category.
TAX = "txcd_" + "12345678"
SECRET = b"x" * 32
WEBHOOK = "whsec_" + "not-a-real-webhook"
ADDRESS = {"country":"US","state":"NC","postal_code":"28012","city":"Belmont",
           "line1":"1 Example Road","line2":None}
STRIPE_ENV = {"STRIPE_LIVE_HAT_PRICE_ID":PRICE,"STRIPE_LIVE_HAT_TAX_CODE":TAX}


def line(product, variant, quantity=1, name=""):
    return {"product":product,"variant":variant,"name":name,"quantity":quantity}


# One cart with both products, two hat colors and a named jacket.
LINES = [line("dad-hat","Black"), line("team-jacket","M",1,"O’BRIEN"), line("dad-hat","Dark Grey",2)]


def hats(**env):
    return LiveCatalog({**STRIPE_ENV, **env}, hats={"Black":Approved(1,2,"a"*64),"Dark Grey":Approved(3,4,"b"*64)})


def stripe_price(price_id, tax_code, cents):
    return {"id":price_id,"livemode":True,"active":True,"type":"one_time","currency":"usd",
        "unit_amount":cents,"tax_behavior":"exclusive","custom_unit_amount":None,
        "product":{"id":"prod_example","object":"product","livemode":True,"active":True,"tax_code":tax_code}}


def fixtures():
    metadata = sign_checkout_plan(SECRET, SID, hats(), LINES, "STANDARD", 1338, ADDRESS)
    session = {"id":SID,"object":"checkout.session","livemode":True,"metadata":metadata,
        "mode":"payment","status":"complete","payment_status":"paid","currency":"usd",
        "amount_subtotal":15000,"amount_total":17488,
        "automatic_tax":{"enabled":True,"status":"complete"},
        "collected_information":{"shipping_details":{"name":"Example Buyer","address":copy.deepcopy(ADDRESS)}},
        "total_details":{"amount_discount":0,"amount_shipping":1338,"amount_tax":1150},
        "shipping_cost":{"amount_subtotal":1338,"amount_tax":100,"amount_total":1438}}
    prices = {"dad-hat":stripe_price(PRICE,TAX,2700),"team-jacket":stripe_price(JACKET_PRICE,JACKET_TAX,6900)}
    items = {"has_more":False,"data":[
        {"quantity":3,"currency":"usd","price":{"id":PRICE,"livemode":True},
         "amount_subtotal":8100,"amount_tax":567,"amount_total":8667,"amount_discount":0},
        {"quantity":1,"currency":"usd","price":{"id":JACKET_PRICE,"livemode":True},
         "amount_subtotal":6900,"amount_tax":483,"amount_total":7383,"amount_discount":0}]}
    return session,items,prices


class PaymentTests(unittest.TestCase):
    def verify(self,s,i,p):
        return verify_paid_plan(s,i,p,secret=SECRET,catalog=hats())

    def test_valid(self):
        s,i,p=fixtures()
        plan=self.verify(s,i,p)
        self.assertEqual(plan.shipping_cents,1338)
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
        reader.catalog=hats();reader.secret=SECRET
        reader.client=NS(v1=NS(checkout=NS(sessions=NS(retrieve=read))))
        state,result=reader.public_status(SID)
        self.assertEqual(state,"open_unpaid")
        self.assertEqual((result["total"],result["lines"]),(17488,LINES))
        s["status"]="expired"
        self.assertEqual(reader.public_status(SID),("expired",None))
        s.update(status="complete",payment_status="paid")
        self.assertEqual(reader.public_status(SID),("paid",None))
        s["payment_status"]="unpaid"
        self.assertEqual(reader.public_status(SID),("payment_pending",None))
        s["metadata"]["sc_live_signature"]="0"*64
        with self.assertRaises(ProductionHold):reader.public_status(SID)

    def test_changed_data_fails_closed(self):
        alterations=[
            lambda s,i,p: s.update(livemode=False),
            lambda s,i,p: s.update(payment_status="unpaid"),
            lambda s,i,p: s.update(id="cs_live_"+"OTHERSESSION"),
            lambda s,i,p: s["metadata"].update(sc_live_shipping="EXPRESS"),
            lambda s,i,p: s["metadata"].update(sc_live_shipping_cents="1"),
            lambda s,i,p: s["metadata"].update(sc_live_lines=s["metadata"]["sc_live_lines"].replace("BRIEN","BRYAN")),
            lambda s,i,p: s["metadata"].update(sc_live_signature="0"*64),
            lambda s,i,p: s["collected_information"]["shipping_details"]["address"].update(line1="2 Example Road"),
            lambda s,i,p: s["automatic_tax"].update(status="failed"),
            lambda s,i,p: s["total_details"].update(amount_tax=0),
            lambda s,i,p: s["shipping_cost"].update(amount_subtotal=0),
            lambda s,i,p: s.update(amount_total=1),
            lambda s,i,p: i.update(has_more=True),
            lambda s,i,p: i["data"][0].update(quantity=2),
            lambda s,i,p: i["data"][0]["price"].update(id="price_otherexample"),
            lambda s,i,p: i["data"].pop(),
            lambda s,i,p: i["data"].append(copy.deepcopy(i["data"][1])),
            lambda s,i,p: i["data"][0]["price"].update(id=JACKET_PRICE),
            lambda s,i,p: p.pop("team-jacket"),
            lambda s,i,p: p["team-jacket"].update(unit_amount=2700),
            lambda s,i,p: p["dad-hat"].update(unit_amount=1950),
            lambda s,i,p: p["dad-hat"].update(tax_behavior="inclusive"),
            lambda s,i,p: p["dad-hat"]["product"].update(tax_code="txcd_"+"00000000"),
            lambda s,i,p: p["dad-hat"].update(active=False),
        ]
        for alter in alterations:
            with self.subTest(alter=alter):
                s,i,p=fixtures(); alter(s,i,p)
                with self.assertRaises(ProductionHold):
                    self.verify(s,i,p)

    def test_every_price_and_name_is_signed(self):
        s,i,p=fixtures()
        changed=LiveCatalog({**STRIPE_ENV,"STRIPE_LIVE_HAT_PRICE_ID":"price_"+"ANOTHERPRICE"},hats=hats().hats)
        with self.assertRaises(ProductionHold):verify_paid_plan(s,i,p,secret=SECRET,catalog=changed)
        with self.assertRaises(ProductionHold):verify_paid_plan(s,i,p,secret=b"y"*32,catalog=hats())
        for bad in ([],[line("team-jacket","9XL")],[line("dad-hat","Black",6)],[line("dad-hat","Black",1,"SMITH")],[LINES[0],LINES[0]]):
            with self.assertRaises(ProductionHold):sign_checkout_plan(SECRET,SID,hats(),bad,"STANDARD",469,ADDRESS)

    def test_disabled_reader(self):
        with self.assertRaises(ProductionHold):
            ProductionStripeReader(env={},catalog=hats())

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
            prices=NS(retrieve=lambda price,params:Result(next(x for x in p.values() if x["id"]==price))),
            checkout=NS(sessions=NS(retrieve=lambda sid,params:Result(s),
                line_items=NS(list=lambda sid,params:Result(i))))))
        return env,c,account,settings,regs

    def test_reader_executes_only_read_path(self):
        env,c,_,_,_=self.fixture()
        reader=ProductionStripeReader(env,client=c,catalog=LiveCatalog(env,hats=hats().hats))
        self.assertEqual(reader.verified_plan(SID).shipping_cents,1338)
        self.assertEqual(reader.verified_catalog(),{})
        self.assertEqual(set(reader.verified_catalog(["dad-hat"])),{"dad-hat"})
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
                with self.assertRaises(ProductionHold): ProductionStripeReader(env,client=c,catalog=LiveCatalog(env,hats=hats().hats)).verified_plan(SID)

    def test_mixed_test_and_live_credentials_rejected(self):
        for field,val in (("STRIPE_LIVE_SECRET_KEY","rk_test_"+"x"*30),
                          ("STRIPE_TEST_HAT_PRICE_ID",PRICE),
                          ("STRIPE_TEST_WEBHOOK_SECRET",WEBHOOK),
                          ("STRIPE_LIVE_SECRET_KEY","sk_live_"+"x"*30)):
            env,c,_,_,_=self.fixture(); env[field]=val
            with self.assertRaises(ProductionHold): ProductionStripeReader(env,client=c,catalog=LiveCatalog(env,hats=hats().hats))

