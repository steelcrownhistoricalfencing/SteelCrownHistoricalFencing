"""Live-shaped synthetic Checkout contracts only. No provider login or writes."""
from copy import deepcopy
from types import SimpleNamespace as NS
import unittest

from live_catalog import Approved, LiveCatalog, design_signature
from production_checkout import ProductionCheckout
from production_preflight import ProductionHold
from test_production_orders import FakePrintful, ART, HATS
from storefront import ORIGIN
from test_production_payment import ADDRESS, PRICE, SID, SECRET, STRIPE_ENV, Result, line
from production_payment import sign_checkout_plan


RETURN = ORIGIN + "/shop/order?token=" + "a"*32 + "." + "b"*64


class Sessions:
    def __init__(self):
        self.calls = []
        self.change = lambda _s: None
    def create(self, fields, options):
        self.calls.append(("create", deepcopy(fields)))
        assert fields["permissions"] == {"update_shipping_details":"server_only"}
        assert fields["ui_mode"] == "elements"
        assert fields["allowed_payment_method_types"] == ["card"]
        assert fields["wallet_options"] == {"link":{"display":"never"}}
        assert fields["shipping_options"][0]["shipping_rate_data"]["fixed_amount"]["amount"] == 509
        assert fields["automatic_tax"]["enabled"] is True
        return Result({"id":SID,"livemode":True,"status":"open","payment_status":"unpaid",
          "ui_mode":"elements","permissions":{"update_shipping_details":"server_only"},
          "amount_subtotal":2700})
    def expire(self, sid):
        self.calls.append(("expire", sid))
    def update(self, sid, fields, options):
        self.calls.append(("update", deepcopy(fields)))
        assert sid == SID
        session = {"id":SID,"livemode":True,"status":"open","payment_status":"unpaid",
          "permissions":{"update_shipping_details":"server_only"},"metadata":fields["metadata"],
          "collected_information":fields["collected_information"],"client_secret":SID+"_secret_fake",
          "automatic_tax":{"enabled":True,"status":"complete"},"amount_subtotal":2700,
          "total_details":{"amount_tax":200,"amount_discount":0,"amount_shipping":509},
          "amount_total":3409}
        self.change(session)
        return Result(session)


class ProducerTests(unittest.TestCase):
    def setUp(self):
        self.sessions = Sessions()
        self.verified = 0
        self.reader = NS(secret=SECRET,verified_catalog=self.prices,
           client=NS(v1=NS(checkout=NS(sessions=self.sessions))))
        self.remote = FakePrintful()
        self.env = {"SHOP_LIVE_CHECKOUT":"enabled","SHOP_LIVE_FULFILLMENT":"enabled","SHOP_LIVE_PUBLIC_HATS":"enabled",**STRIPE_ENV}
        self.catalog = LiveCatalog(self.env,hats={"Black":Approved(12345,6789,design_signature(ART))})
    def prices(self, keys):
        self.verified += 1
        return {key:{"id":price} for key,(price,_) in self.catalog.prices(keys).items()}
    def create(self, lines=None, email="buyer@example.invalid"):
        return ProductionCheckout(self.reader,self.remote,self.catalog,env=self.env).create(
            HATS if lines is None else lines,"Example Buyer",ADDRESS,customer_email=email,return_url=RETURN)
    def test_session_is_signed_and_locked(self):
        result = self.create()
        self.assertEqual(result["total"],3409)
        self.assertEqual(self.verified,1)
        self.assertEqual([x[0] for x in self.sessions.calls],["create","update"])
        self.assertEqual(self.sessions.calls[1][1]["metadata"],
            sign_checkout_plan(SECRET,SID,self.catalog,HATS,"STANDARD",509,ADDRESS))
        self.assertEqual(self.sessions.calls[0][1]["line_items"],[{"price":PRICE,"quantity":1}])
        self.assertEqual((self.remote.creates,self.remote.confirms),(0,0))
    def test_release_and_approval_required(self):
        for key in ("SHOP_LIVE_CHECKOUT","SHOP_LIVE_FULFILLMENT","SHOP_LIVE_PUBLIC_HATS"):
            with self.subTest(key=key):
                self.env[key]="disabled"
                with self.assertRaises(ProductionHold): self.create()
                self.env[key]="enabled"
        self.catalog.hats={}
        with self.assertRaises(ProductionHold): self.create()
        self.assertEqual(self.sessions.calls,[])
    def test_margin_shipping_and_stock_block_before_session(self):
        for costs in ({"currency":"USD","total":"32.00","shipping":"5.09"},
                      {"currency":"CAD","total":"27.00","shipping":"5.09"},
                      {"currency":"USD","total":"27.00","shipping":"0.00"}):
            self.remote.estimate_cost=costs
            with self.assertRaises(ProductionHold): self.create()
        self.remote.catalog["sync_variants"][0]["availability_status"]="out_of_stock"
        with self.assertRaises(ProductionHold): self.create()
        self.assertEqual(self.sessions.calls,[])
    def test_tampering_blocks_client_secret(self):
        changes = [
            lambda s:s["permissions"].update(update_shipping_details="client_only"),
            lambda s:s["collected_information"]["shipping_details"]["address"].update(line1="Wrong road"),
            lambda s:s["automatic_tax"].update(status="requires_location_inputs"),
            lambda s:s["metadata"].update(sc_live_signature="0"*64),
            lambda s:s["total_details"].update(amount_shipping=0),
            lambda s:s.update(amount_total=1),
            lambda s:s.update(livemode=False),
        ]
        for change in changes:
            with self.subTest(change=change):
                self.sessions.change=change
                with self.assertRaises(ProductionHold): self.create()
    def test_mixed_cart_with_accented_name(self):
        """Uses the real saved-product checks and one Stripe line per product."""
        from test_standard_jacket import catalog as jackets
        self.env.update(SHOP_LIVE_SELL_JACKETS="enabled",SHOP_LIVE_NAMED_JACKETS="enabled")
        self.catalog.art=NS(check=lambda name:None)
        hat=self.remote.catalog
        self.remote.product=lambda path:hat if "@" in path else jackets()
        self.remote.estimate_cost={"currency":"USD","total":"150.00","shipping":"5.09"}
        lines=HATS+[line("team-jacket","M",1,"O’BRIEN-PEÑA"),line("team-jacket","L",1)]
        create=self.sessions.create
        def session(fields,options):
            made=create(fields,options);made.data["amount_subtotal"]=16500;return made
        self.sessions.create=session
        self.sessions.change=lambda s:s.update(amount_subtotal=16500,amount_total=16500+509+200)
        self.assertEqual(self.create(lines)["total"],17209)
        sent=self.sessions.calls[0][1]["line_items"]
        self.assertEqual([x["quantity"] for x in sent],[1,2])
        self.assertIn("O’BRIEN-PEÑA",self.sessions.calls[1][1]["metadata"]["sc_live_lines"])
    def test_receipt_email_and_address_required(self):
        self.create()
        self.assertEqual(self.sessions.calls[0][1]["customer_email"],"buyer@example.invalid")
        for email in (None,"","not an email"):
            with self.assertRaises(ProductionHold): self.create(email=email)
        with self.assertRaises(ProductionHold):
            ProductionCheckout(self.reader,self.remote,self.catalog,env=self.env).create(
                HATS,"Example Buyer",ADDRESS,customer_email="a@b.co",return_url="https://evil.example/")
    def test_product_not_on_sale_is_rejected_before_any_stripe_call(self):
        for lines in ([line("team-jacket","M")],HATS+[line("team-jacket","M",1,"SMITH")]):
            with self.assertRaises(ProductionHold): self.create(lines)
        self.assertEqual(self.verified,0)
        self.assertEqual(self.sessions.calls,[])


if __name__ == "__main__":
    unittest.main()
