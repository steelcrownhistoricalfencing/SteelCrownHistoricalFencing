"""Live-shaped synthetic Checkout contracts only. No provider login or writes."""
from copy import deepcopy
from types import SimpleNamespace as NS
import unittest

from production_checkout import ProductionCheckout
from production_orders import ApprovedHat, design_signature
from production_preflight import ProductionHold
from test_production_orders import FakePrintful, ART, HATS
from test_production_payment import ADDRESS, PRICE, SID, SECRET, Result
from production_payment import sign_checkout_plan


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
        self.reader = NS(secret=SECRET,hat_price=PRICE,verified_catalog=self.catalog,
           client=NS(v1=NS(checkout=NS(sessions=self.sessions))))
        self.remote = FakePrintful()
        self.approved = {"Black":ApprovedHat(12345,6789,design_signature(ART))}
        self.rate = {"id":"STANDARD","name":"Standard Shipping","amount":509}
        self.shipping = NS(full_quote=lambda lines,address:[self.rate])
        self.env = {"SHOP_LIVE_CHECKOUT":"enabled","SHOP_LIVE_FULFILLMENT":"enabled"}
    def catalog(self):
        self.verified += 1
    def create(self, lines=None):
        return ProductionCheckout(self.reader,self.remote,self.shipping,self.approved,env=self.env).create(
            HATS if lines is None else lines,"Example Buyer",ADDRESS)
    def test_session_is_signed_and_locked(self):
        result = self.create()
        self.assertEqual(result["total"],3409)
        self.assertEqual(self.verified,1)
        self.assertEqual([x[0] for x in self.sessions.calls],["create","update"])
        self.assertEqual(self.sessions.calls[1][1]["metadata"],
            sign_checkout_plan(SECRET,SID,PRICE,HATS,"STANDARD",509,ADDRESS))
        self.assertEqual((self.remote.creates,self.remote.confirms),(0,0))
    def test_release_and_approval_required(self):
        for key in self.env:
            with self.subTest(key=key):
                self.env[key]="disabled"
                with self.assertRaises(ProductionHold): self.create()
                self.env[key]="enabled"
        self.approved={}
        with self.assertRaises(ProductionHold): self.create()
        self.assertEqual(self.sessions.calls,[])
    def test_margin_shipping_and_stock_block_before_session(self):
        for costs in ({"currency":"USD","total":"32.00","shipping":"5.09"},
                      {"currency":"USD","total":"27.00","shipping":"6.00"}):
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
    def test_pilot_cap_and_email(self):
        producer=ProductionCheckout(self.reader,self.remote,self.shipping,self.approved,env=self.env)
        with self.assertRaises(ProductionHold):
            producer.create(HATS,"Example Buyer",ADDRESS,customer_email="buyer@example.invalid",max_total=3300)
        self.assertEqual(self.sessions.calls[-1],("expire",SID))
        self.assertEqual(self.sessions.calls[0][1]["customer_email"],"buyer@example.invalid")
        self.assertEqual(producer.create(HATS,"Example Buyer",ADDRESS,max_total=6000)["total"],3409)
    def test_jacket_rejected_before_any_stripe_call(self):
        with self.assertRaises(ProductionHold):
            self.create([{"product":"team-jacket","quantity":1,"size":"M","name":"","preview_id":""}])
        self.assertEqual(self.verified,0)
        self.assertEqual(self.sessions.calls,[])


if __name__ == "__main__":
    unittest.main()
