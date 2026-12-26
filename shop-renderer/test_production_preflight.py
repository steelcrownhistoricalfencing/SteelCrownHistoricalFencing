"""Offline tests for actual fee and taxes in a future live fulfillment gate."""
import unittest
from production_preflight import verify_production_contribution, ProductionHold


def example():
    return {"id":"cs_live_syntheticnotarealorder","livemode":True,"status":"complete",
            "payment_status":"paid","mode":"payment","currency":"usd",
            "amount_total":3434,"amount_subtotal":2700,
            "automatic_tax":{"enabled":True,"status":"complete"},
            "total_details":{"amount_tax":225,"amount_shipping":509,"amount_discount":0},
            "payment_intent":{"id":"pi_synthetic","livemode":True,"object":"payment_intent",
              "status":"succeeded","currency":"usd","amount":3434,"amount_received":3434,
              "latest_charge":{"id":"ch_synthetic","object":"charge","livemode":True,
                  "payment_intent":"pi_synthetic","status":"succeeded","currency":"usd",
                  "paid":True,"captured":True,"disputed":False,"refunded":False,
                  "amount_refunded":0,"amount":3434,"amount_captured":3434,
                  "payment_method_details":{"type":"card"},
                  "balance_transaction":{"id":"txn_synthetic","object":"balance_transaction",
                       "type":"charge","currency":"usd","source":"ch_synthetic","status":"pending",
                       "amount":3434,"fee":130,"net":3304}}}}


class ProductionPreflightTests(unittest.TestCase):
    def check(self,session=None,costs=None,**kwargs):
        args={"expected_merchandise":2700,"expected_shipping":509,"registration_verified":True}
        return verify_production_contribution(session if session is not None else example(),
                     costs if costs is not None else {"currency":"USD","total":"27.00","shipping":"5.09"},
                     **{**args,**kwargs})

    def test_actual_net_excludes_customer_tax_and_provider_costs(self):
        result=self.check()
        self.assertEqual(result.actual_payment_fee,130)
        self.assertEqual(result.customer_tax,225)
        self.assertEqual(result.remaining,379)

    def test_missing_registration_tax_or_live_mode(self):
        for updates in ({"livemode":False},{"automatic_tax":{"enabled":False,"status":None}},
                        {"automatic_tax":{"enabled":True,"status":"requires_location_inputs"}},
                        {"payment_status":"unpaid"}):
            with self.subTest(updates=updates),self.assertRaises(ProductionHold):
                self.check({**example(),**updates})
        with self.assertRaises(ProductionHold):
            self.check(registration_verified=False)

    def test_charge_disputed_refunded_uncaptured_or_wrong_payment(self):
        for field,value in (("disputed",True),("amount_refunded",1),("refunded",True),
                            ("captured",False),("payment_intent","pi_other"),("livemode",False)):
            s=example()
            s["payment_intent"]["latest_charge"][field]=value
            with self.subTest(field=field),self.assertRaises(ProductionHold):
                self.check(s)

    def test_fee_missing_or_inconsistent_never_uses_estimate(self):
        for value in (None, "txn_unexpanded",{"net":3304}):
            s=example()
            s["payment_intent"]["latest_charge"]["balance_transaction"]=value
            with self.assertRaises(ProductionHold):self.check(s)
        s=example()
        s["payment_intent"]["latest_charge"]["balance_transaction"]["fee"]=131
        with self.assertRaises(ProductionHold):self.check(s)

    def test_tax_and_fee_can_make_apparently_profitable_order_unprofitable(self):
        for cost in ("30.79","31.00","32.00"):
            with self.assertRaises(ProductionHold):
                self.check(costs={"currency":"USD","total":cost,"shipping":"5.09"})

    def test_changed_shipping_or_price_and_invalid_floor(self):
        with self.assertRaises(ProductionHold):
            self.check(costs={"currency":"USD","total":"27.00","shipping":"5.10"})
        with self.assertRaises(ProductionHold):self.check(expected_merchandise=2699)
        for floor in (0,-1,True,380):
            with self.assertRaises(ProductionHold):self.check(min_contribution=floor)


if __name__=="__main__":
    unittest.main()
