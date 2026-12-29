"""Owner-only read-only readiness; synthetic inputs, no provider calls."""
import unittest
from io import BytesIO
from unittest.mock import Mock

from owner_review import OwnerReview, LIVE_READINESS_PATH
from server import application_factory
from test_owner_review import OWNER, auth

class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.env = dict(OWNER, STRIPE_LIVE_SECRET_KEY="rk_live_fake_" + "A"*32,
                       STRIPE_LIVE_PUBLISHABLE_KEY="pk_live_fake_" + "B"*32,
                       SHOP_LIVE_PLAN_SECRET="e"*64)
        self.checkout = Mock()
        self.renderer = Mock()
        self.review = OwnerReview(self.checkout, self.renderer, env=self.env)
        self.app = application_factory(renderer=self.renderer, checkout=self.checkout,
                                       owner=self.review, shipping=Mock(), production=Mock())
    def request(self, method="GET", header=None):
        capture = {}
        environ = {"REQUEST_METHOD":method, "PATH_INFO":LIVE_READINESS_PATH,
                   "QUERY_STRING":"utm_source=chatgpt.com", "wsgi.input":BytesIO(b"")}
        if header is not None:
            environ["HTTP_AUTHORIZATION"] = header
        def respond(status, headers):
            capture.update(status=status, headers=dict(headers))
        body = b"".join(self.app(environ, respond)).decode()
        return capture, body
    def test_private_and_read_only(self):
        r,b = self.request()
        self.assertTrue(r["status"].startswith("401"))
        r,b = self.request("POST", auth())
        self.assertTrue(r["status"].startswith("404"))
        self.assertFalse(self.checkout.stripe.mock_calls)
        self.assertFalse(self.renderer.mock_calls)
    def test_configured_not_verified_and_no_credential_leak(self):
        r,b = self.request(header=auth())
        self.assertTrue(r["status"].startswith("200"))
        self.assertEqual(r["headers"]["Cache-Control"], "no-store, private")
        self.assertEqual(r["headers"]["X-Robots-Tag"], "noindex, nofollow")
        self.assertIn("Configured", b)
        self.assertIn("Missing or invalid", b)
        self.assertIn("None configured", b)
        self.assertIn("Off", b)
        self.assertIn("No switch can be changed here", b)
        for value in self.env.values():
            self.assertNotIn(value, b)
        self.assertFalse(self.checkout.stripe.mock_calls)
        self.assertFalse(self.renderer.mock_calls)

if __name__ == "__main__":
    unittest.main()
