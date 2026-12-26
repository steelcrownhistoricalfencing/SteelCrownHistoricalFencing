import io
import unittest
from unittest.mock import patch
from production_runtime import ProductionRuntime, approved_manifest
from production_preflight import ProductionHold
from server import application_factory

class RuntimeTests(unittest.TestCase):
    def test_no_release_default(self):
        runtime=ProductionRuntime(env={})
        with patch("production_runtime.ProductionStripeReader") as reader:
            self.assertFalse(runtime.start())
            self.assertEqual(runtime.webhook(b"{}", "bad")[0],503)
            reader.assert_not_called()
    def test_invalid_manifest(self):
        for raw in ("{}", '{"Blue": {}}', '{"Black":{"sync_id":true,"catalog_id":1,"design_hash":"bad"}}'):
            with self.assertRaises(ProductionHold):
                approved_manifest({"SHOP_LIVE_APPROVED_HATS":raw})
    def test_route_rejects_disabled_webhook(self):
        runtime=ProductionRuntime(env={})
        app=application_factory(production=runtime)
        def call(raw):
            statuses=[]
            env={"REQUEST_METHOD":"POST","PATH_INFO":"/api/production/stripe/webhook",
                 "CONTENT_LENGTH":str(len(raw)),"CONTENT_TYPE":"application/json","wsgi.input":io.BytesIO(raw)}
            app(env,lambda status,headers:statuses.append(status))
            return statuses[0]
        self.assertTrue(call(b"").startswith("400"))
        self.assertTrue(call(b"{}").startswith("503"))
