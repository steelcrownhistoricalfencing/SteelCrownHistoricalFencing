import io
import json
import unittest
from checkout import CheckoutError
from shipping import ShippingQuotes, HAT_EXTERNAL_ID
from server import application_factory

HAT = {"product":"dad-hat","quantity":2,"color":"Dark Grey"}
JACKET = {"product":"team-jacket","quantity":1,"size":"M","name":"TEST","preview_id":"a"*32}
DEST = {"state_code":"NC","zip":"28202","city":"Charlotte"}


class FakeRenderer:
    def __init__(self):
        self.calls = []
        self.rates = [
            {"id":"STANDARD","name":"Standard","currency":"USD","rate":"8.25","minDeliveryDays":4,"maxDeliveryDays":7},
            {"id":"EXPRESS","name":"Express","currency":"USD","rate":"18.20"},
            {"name":"Invalid","currency":"EUR","rate":"1.00"}]
    def catalog(self):
        return 390, {"M":10879}, {}, {}
    def remote(self, method, path, body=None):
        self.calls.append((method,path,body))
        if path == "/store/products/@" + HAT_EXTERNAL_ID:
            return {"sync_product":{"external_id":HAT_EXTERNAL_ID},"sync_variants":[
                {"synced":True,"variant_id":101,"product":{"product_id":5}},
                {"synced":True,"variant_id":102,"product":{"product_id":5}}]}
        if path == "/products/5":
            return {"variants":[{"id":101,"color":"Black"},{"id":102,"color":"Dark Grey"}]}
        if path == "/shipping/rates":
            return self.rates
        raise AssertionError("Unexpected Printful call")


class ShippingTests(unittest.TestCase):
    def setUp(self):
        self.renderer = FakeRenderer()
        self.shipping = ShippingQuotes(self.renderer)
        self.data = {"items":[JACKET,HAT],"destination":DEST}

    def test_mixed_cart(self):
        result = self.shipping.quote(self.data)
        self.assertTrue(result["estimate_only"])
        self.assertEqual(result["merchandise_total"],10800)
        self.assertEqual([r["amount"] for r in result["rates"]],[825,1820])
        self.assertEqual(result["rates"][0]["estimated_total"],11625)
        self.assertEqual(result["rates"][0]["max_delivery_days"],7)
        self.assertEqual(self.renderer.calls[-1],("POST","/shipping/rates",{
            "recipient":{**DEST,"country_code":"US"},
            "items":[{"variant_id":10879,"quantity":1,"value":"69.00"},
                     {"variant_id":102,"quantity":2,"value":"19.50"}],
            "currency":"USD","locale":"en_US"}))
        self.assertNotIn("TEST",str(self.renderer.calls))

    def test_reject_client_modifications_and_non_us(self):
        for dest in [{**DEST,"country_code":"CA"},{**DEST,"state_code":"ON"},{**DEST,"zip":"123"},{**DEST,"city":"<script>"}]:
            with self.assertRaises(CheckoutError):
                self.shipping.quote({**self.data,"destination":dest})
        with self.assertRaises(CheckoutError):
            self.shipping.quote({**self.data,"items":[{**HAT,"variant_id":1}]})
        self.assertEqual(self.renderer.calls,[])

    def test_no_guessed_variants_or_invalid_rates(self):
        with self.assertRaises(CheckoutError):
            self.shipping.quote({**self.data,"items":[{**JACKET,"size":"XL"}]})
        self.renderer.rates = [{"name":"Invalid","currency":"USD","rate":"-1.25"}]
        with self.assertRaises(CheckoutError):
            self.shipping.quote(self.data)

    def test_rate_limit(self):
        self.shipping.clock = lambda: 100
        for _ in range(12):
            self.shipping.quote(self.data)
        with self.assertRaisesRegex(CheckoutError,"busy"):
            self.shipping.quote(self.data)

    def test_http_endpoint(self):
        app = application_factory(self.renderer, shipping=self.shipping)
        def call(origin):
            raw = json.dumps(self.data).encode()
            status = []
            env = {"REQUEST_METHOD":"POST","PATH_INFO":"/api/shipping/quote",
                   "HTTP_ORIGIN":origin,"CONTENT_TYPE":"application/json",
                   "CONTENT_LENGTH":str(len(raw)),"wsgi.input":io.BytesIO(raw)}
            body = b"".join(app(env, lambda s,h:status.append(s)))
            return status[0],json.loads(body)
        self.assertTrue(call("https://untrusted.example")[0].startswith("403"))
        status, data = call("https://steelcrownhistoricalfencing.com")
        self.assertTrue(status.startswith("200"))
        self.assertTrue(data["estimate_only"])
