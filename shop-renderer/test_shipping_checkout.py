import unittest
from unittest.mock import Mock
from checkout import Checkout, CheckoutError
from shipping import ShippingQuotes
from shipping_checkout import update_quote, verify_form
from test_checkout import FakeStripe, Renderer, TOKEN, ATTEMPT, SID, ORIGIN, JACKET, HAT
import test_checkout
from test_shipping import FakeRenderer
from fulfillment import draft_review

ADDRESS = {"country":"US","state":"NC","postal_code":"28202","city":"Charlotte",
           "line1":"100 Example Street","line2":"Unit 1"}


class FormStripe(FakeStripe):
    def call(self, method, path, fields=None, key=None):
        result = super().call(method, path, fields, key)
        if method == "POST" and path == "/v1/checkout/sessions":
            result.update(ui_mode=fields["ui_mode"], shipping_options=[{"shipping_rate":"shr_test_placeholder"}],
                          total_details={"amount_tax":0,"amount_discount":0,"amount_shipping":0})
        elif method == "POST" and fields and "shipping_options" in fields:
            cents = fields["shipping_options"][0]["shipping_rate_data"]["fixed_amount"]["amount"]
            result.update(shipping_options=[{"shipping_rate":"shr_test_quote"}],
                          shipping_cost={"amount_total":cents,"amount_tax":0},
                          amount_total=result["amount_subtotal"]+cents)
            result["total_details"]["amount_shipping"] = cents
        return result


class ShippingFormTests(unittest.TestCase):
    def setUp(self):
        self.stripe = FormStripe()
        self.checkout = Checkout(Renderer(), self.stripe, shipping_form=True)
        self.renderer = FakeRenderer()
        self.shipping = ShippingQuotes(self.renderer)
        self.request = {"items":[JACKET,HAT],"access_token":TOKEN,"attempt":ATTEMPT}
        self.update = {"session_id":SID,"access_token":TOKEN,"shipping_details":{"address":ADDRESS}}
        self.checkout.create(self.request, ORIGIN, shipping_form=True)
    def quote(self):
        return update_quote(self.checkout,self.shipping,self.update)
    def paid(self, address=ADDRESS):
        self.stripe.session.update(status="complete", payment_status="paid",
            collected_information={"shipping_details":{"name":"Test Recipient","address":address}})
    def event(self):
        helper=test_checkout.CheckoutTests()
        helper.stripe=self.stripe
        return helper.event()
    def test_gated_and_legacy_checkout(self):
        config = self.checkout.config()
        self.assertTrue(config["shipping_form"])
        self.checkout.shipping_form = False
        self.assertNotIn("shipping_form",self.checkout.config())
        with self.assertRaises(CheckoutError):
            self.checkout.create(self.request, ORIGIN, shipping_form=True)
        self.checkout.create(self.request,ORIGIN)
        self.assertEqual(self.stripe.calls[-1][2]["ui_mode"],"embedded_page")
    def test_previous_price_shipping_and_paid_receipt(self):
        session=self.stripe.session
        del session["metadata"]["sc_price_version"]
        session["metadata"]["sc_total"]="10800"
        session.update(amount_total=10800,amount_subtotal=10800)
        self.assertEqual(self.quote()["total"],11625)
        self.assertEqual(self.renderer.calls[-1][2]["items"][1]["value"],"19.50")
        self.paid()
        self.assertTrue(verify_form(session,self.stripe.webhook,paid=True))
        session["metadata"]["sc_price_version"]="v2"
        self.assertFalse(verify_form(session,self.stripe.webhook,paid=True))
    def test_full_address_exact_rate_and_signed_webhook(self):
        self.assertEqual(self.stripe.calls[0][2]["shipping_address_collection"],{"allowed_countries":["US"]})
        fields = self.stripe.calls[0][2]
        self.assertEqual(fields["wallet_options"], {"link": {"display":"never"}})
        self.assertIn("crypto", fields["excluded_payment_method_types"])
        self.assertNotIn("payment_method_types", fields)
        self.assertNotIn("card", fields["excluded_payment_method_types"])
        result=self.quote()
        self.assertEqual(result,{"shipping_amount":825,"total":13125,"method":"Standard","mode":"test_only"})
        self.assertEqual(self.renderer.calls[-1][2]["recipient"],
                         {"country_code":"US","state_code":"NC","zip":"28202","city":"Charlotte",
                          "address1":"100 Example Street","address2":"Unit 1"})
        fields=self.stripe.calls[-1][2]
        self.assertNotIn("collected_information",fields)
        self.assertNotIn(ADDRESS["line1"],str(fields))
        self.paid()
        self.assertTrue(verify_form(self.stripe.session,self.stripe.webhook,paid=True))
        self.checkout.webhook(*self.event())
        self.checkout.webhook(*self.event())
        self.assertEqual(self.stripe.session["metadata"]["sc_fulfillment"],"sandbox_review_only")
        self.assertEqual(sum(1 for c in self.stripe.calls if c[0]=="POST" and c[2].get("metadata",{}).get("sc_test_recorded")),1)
    def test_full_checkout_reconciles_shipping_to_order_cost_with_exact_items(self):
        self.shipping.cost_shipping = True
        original = self.renderer.remote
        calls = []
        def remote(method,path,body=None):
            calls.append((method,path,body))
            if path == "/orders/estimate-costs":
                return {"costs":{"currency":"USD","shipping":8.650000000000001,"total":65.50}}
            result = original(method,path,body)
            if path.startswith("/store/products/"):
                for i,v in enumerate(result["sync_variants"]):
                    v["id"] = 888+i
            return result
        self.renderer.remote = remote
        self.renderer.review_template = lambda: (112524645,{"M":10879})
        result = self.quote()
        self.assertEqual(result["shipping_amount"],865)
        self.assertEqual(result["total"],13165)
        method,path,body = calls[-1]
        self.assertEqual((method,path),("POST","/orders/estimate-costs"))
        self.assertEqual(body["shipping"],"STANDARD")
        self.assertEqual(body["items"],[{"product_template_id":112524645,"variant_id":10879,"quantity":1},
                                       {"sync_variant_id":889,"quantity":2}])
        self.assertEqual(set(body["recipient"]),{"country_code","state_code","zip","city","address1","address2","name"})
        self.assertNotIn("email",body["recipient"])
        self.paid()
        self.assertTrue(verify_form(self.stripe.session,self.stripe.webhook,paid=True))
        self.assertEqual(draft_review(self.stripe.session,self.stripe.webhook,self.renderer)["state"],
                         "blocked_jacket_production_art")

    def test_checkout_blocks_unprofitable_cost_and_card_fee(self):
        self.shipping.cost_shipping = True
        original = self.renderer.remote
        self.renderer.review_template = lambda: (112524645,{"M":10879})
        costs = {"currency":"USD","shipping":8.25,"total":130.00}
        def remote(method,path,body=None):
            if path == "/orders/estimate-costs":
                return {"costs": costs}
            result = original(method,path,body)
            if path.startswith("/store/products/"):
                for i,v in enumerate(result["sync_variants"]):
                    v["id"] = 888+i
            return result
        self.renderer.remote = remote
        # $131.25 collected, $130 cost, ~$4.11 card fee.
        with self.assertRaisesRegex(CheckoutError,"temporarily unavailable"):
            self.quote()
        self.assertNotIn("sc_shipping_hash",self.stripe.session["metadata"])
        self.assertEqual(self.stripe.session["total_details"]["amount_shipping"],0)
        self.paid()
        self.assertFalse(verify_form(self.stripe.session,self.stripe.webhook,paid=True))
        self.stripe.session.update(status="open",payment_status="unpaid")
        costs["total"] = 126.00
        self.assertEqual(self.quote()["total"],13125)
    def test_shipping_form_requires_cost_estimate_even_without_dedicated_token(self):
        from unittest.mock import patch
        with patch.dict("os.environ", {"STRIPE_TEST_SHIPPING_FORM":"1","PRINTFUL_ESTIMATE_TOKEN":""}):
            self.assertTrue(ShippingQuotes(self.renderer).cost_shipping)
    def test_missing_cost_or_wrong_currency_blocks_reconciled_checkout(self):
        self.shipping.cost_shipping = True
        original = self.renderer.remote
        self.renderer.review_template = lambda: (112524645,{"M":10879})
        def remote(method,path,body=None):
            if path == "/orders/estimate-costs":
                return {"costs":{"currency":"EUR","shipping":4.69,"total":50}}
            result=original(method,path,body)
            if path.startswith("/store/products/"):
                for i,v in enumerate(result["sync_variants"]):
                    v["id"] = 888+i
            return result
        self.renderer.remote=remote
        with self.assertRaisesRegex(CheckoutError,"verify the final shipping"):
            self.quote()
        self.assertNotIn("sc_shipping_hash",self.stripe.session["metadata"])
        self.assertEqual(self.stripe.session["total_details"]["amount_shipping"],0)

    def test_placeholder_payment_never_records(self):
        self.paid()
        self.assertFalse(verify_form(self.stripe.session,self.stripe.webhook,paid=True))
        with self.assertRaises(CheckoutError): self.checkout.webhook(*self.event())
        self.assertNotIn("sc_test_recorded",self.stripe.session["metadata"])
    def test_changed_address_or_amount_never_records(self):
        self.quote()
        self.paid({**ADDRESS,"line1":"200 Other Street"})
        with self.assertRaises(CheckoutError): self.checkout.webhook(*self.event())
        self.paid()
        self.stripe.session["total_details"]["amount_tax"]=10
        with self.assertRaises(CheckoutError): self.checkout.webhook(*self.event())
        self.stripe.session["total_details"]["amount_tax"]=0
        self.stripe.session["amount_total"]+=1
        with self.assertRaises(CheckoutError): self.checkout.webhook(*self.event())
    def test_changed_address_requires_fresh_quote(self):
        self.quote()
        self.update["shipping_details"]={"address":{**ADDRESS,"postal_code":"28203"}}
        self.renderer.rates=[{"id":"STANDARD","name":"Standard","currency":"USD","rate":"9.50"}]
        self.assertEqual(self.quote()["total"],13250)
        self.paid()
        self.assertFalse(verify_form(self.stripe.session,self.stripe.webhook,paid=True))
        self.paid(self.update["shipping_details"]["address"])
        self.assertTrue(verify_form(self.stripe.session,self.stripe.webhook,paid=True))
    def test_unauthorized_and_bad_addresses_never_call_printful(self):
        for request in [{**self.update,"access_token":"f"*64},
                        {**self.update,"shipping_details":{"address":{**ADDRESS,"country":"CA"}}},
                        {**self.update,"shipping_details":{"address":{**ADDRESS,"line1":""}}}]:
            with self.assertRaises(CheckoutError):update_quote(self.checkout,self.shipping,request)
        self.assertEqual(self.renderer.calls,[])
    def test_no_valid_rate_no_fallback(self):
        self.renderer.rates=[]
        with self.assertRaises(CheckoutError):self.quote()
        self.assertNotIn("sc_shipping_hash",self.stripe.session["metadata"])
    def test_non_us_after_paid_blocks(self):
        self.quote()
        self.paid({**ADDRESS,"country":"CA"})
        with self.assertRaises(CheckoutError):self.checkout.webhook(*self.event())

    def test_review_blocks_entire_mixed_cart(self):
        self.quote()
        self.paid()
        result=draft_review(self.stripe.session,self.stripe.webhook,self.renderer)
        self.assertEqual(result["state"],"blocked_jacket_production_art")
        self.assertIsNone(result["payload"])
        self.assertTrue(result["sandbox_only"])
        self.assertFalse(any("/orders" in call[1] for call in self.renderer.calls))
    def test_hat_payload_uses_synced_variant_not_catalog_id(self):
        self.quote()
        self.paid()
        session=self.stripe.session
        # Construct a valid hat-only fixture from server-owned metadata.
        del session["metadata"]["sc_line_0"]
        session["metadata"]["sc_total"]="5400"
        session["amount_subtotal"]=5400
        session["amount_total"]=6225
        renderer=Mock()
        renderer.remote.return_value={"sync_product":{"external_id":"6b2967b4a1dbf2"},
            "sync_variants":[{"id":888,"variant_id":102,"synced":True,"external_id":"6b2967b4a1dca7"}]}
        result=draft_review(session,self.stripe.webhook,renderer)
        self.assertEqual(result["payload"]["items"],[{"sync_variant_id":888,"quantity":2}])
        self.assertEqual(result["payload"]["shipping"],"STANDARD")
        self.assertEqual(result["payload"]["recipient"]["address1"],ADDRESS["line1"])
        renderer.remote.assert_called_once_with("GET","/store/products/@6b2967b4a1dbf2")
        self.assertEqual(result,draft_review(session,self.stripe.webhook,renderer))
        session["payment_status"]="unpaid"
        with self.assertRaises(CheckoutError):draft_review(session,self.stripe.webhook,renderer)

if __name__=="__main__":unittest.main()
