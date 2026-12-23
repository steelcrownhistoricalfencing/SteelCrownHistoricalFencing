"""Run after mkdocs build --strict: python tests/shipping_form_browser.py.

Requires Playwright and Chromium (playwright install chromium), or set
CHROMIUM_EXECUTABLE to an installed browser. All Stripe and Render requests
are mocked; this test does not create payments or Printful orders.
"""
import json
import os
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread


ROOT = Path(__file__).resolve().parents[1]
API = "https://steel-crown-printful-preview.onrender.com"
STRIPE = "https://js.stripe.com/endive/stripe.js"
SESSION = "cs_test_fakecheckout123"
STRIPE_MOCK = """
window.scFormEvents = {};
window.confirmCount = 0;
window.Stripe = () => ({
  initCheckoutFormSdk: async () => ({
    createForm: options => {
      // Validate the actual StripeCheckoutFormOptions nesting. Express checkout
      // is a sibling of features, not a feature. All wallet shortcuts must be off.
      if (options.features?.expressCheckout) throw Error('Invalid features.expressCheckout');
      if (options.features?.amountSummary?.expanded !== 'always') throw Error('Invalid amount summary');
      const methods = options.expressCheckout?.paymentMethods || {};
      for (const method of ['amazonPay','applePay','googlePay','klarna','link','paypal']) {
        if (methods[method] !== 'never') throw Error('Unexpected wallet: '+method);
      }
      return {on: (event, cb) => window.scFormEvents[event] = cb,
        mount: selector => document.querySelector(selector).textContent = 'Mock Stripe form',
        destroy: () => {}};
    },
    loadActions: async () => ({type:'success', actions:{
      runServerUpdate: async update => { await update(); return {type:'success'}; },
      confirm: async () => { window.confirmCount++; return {type:'success'}; }
    }})
  })
});
"""


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def test_browser():
    from playwright.sync_api import sync_playwright
    site = ROOT / "site"
    assert (site / "shop/checkout/index.html").exists(), "Build the MkDocs site first"
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(site)))
    Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as p:
            launch = {"args": ["--no-sandbox", "--disable-dev-shm-usage"]}
            if os.getenv("CHROMIUM_EXECUTABLE"):
                launch["executable_path"] = os.environ["CHROMIUM_EXECUTABLE"]
            browser = p.chromium.launch(**launch)
            for width in (1440, 390):
                for theme in ("default", "slate"):
                    page = browser.new_page(viewport={"width": width, "height": 1000})
                    errors, attempts = [], []
                    page.on("pageerror", lambda e: errors.append(str(e)))

                    def fake(route):
                        url = route.request.url
                        headers = {"Access-Control-Allow-Origin": "*",
                                   "Access-Control-Allow-Headers": "Content-Type",
                                   "Access-Control-Allow-Methods": "GET,POST,OPTIONS"}
                        if route.request.method == "OPTIONS":
                            route.fulfill(status=204, headers=headers)
                            return
                        if url.endswith("/api/cart/quote"):
                            data = {"total": 1950}
                        elif url.endswith("/api/checkout/config"):
                            data = {"mode": "test_only", "connected": True,
                                    "publishable_key": "pk_test_fake", "shipping_form": True}
                        elif url.endswith("/api/checkout/shipping-session"):
                            data = {"session_id": SESSION, "client_secret": SESSION + "_secret_fake"}
                        elif url.endswith("/api/checkout/shipping-update"):
                            postal = route.request.post_data_json["shipping_details"]["address"]["postal_code"]
                            attempts.append(postal)
                            if postal == "00000":
                                route.fulfill(status=409, headers=headers, content_type="application/json",
                                              body='{"error":"Shipping unavailable"}')
                                return
                            cents = 469 if postal == "28202" else 590
                            data = {"shipping_amount": cents, "total": 1950 + cents,
                                    "method": "Standard", "mode": "test_only"}
                        else:
                            raise AssertionError("Unexpected endpoint")
                        route.fulfill(status=200, headers=headers, content_type="application/json",
                                      body=json.dumps(data))

                    page.route(API + "/**", fake)
                    page.route(STRIPE, lambda r: r.fulfill(status=200, content_type="application/javascript",
                                                          body=STRIPE_MOCK))
                    page.goto(base + "/shop/checkout/")
                    page.evaluate("""() => sessionStorage.setItem('sc_cart_v1',JSON.stringify(
                        [{product:'dad-hat',quantity:1,color:'Black'}]))""")
                    page.reload()
                    page.evaluate("(t)=>document.body.setAttribute('data-md-color-scheme',t)", theme)
                    page.get_by_role("button", name="Open Stripe test checkout").click()
                    page.get_by_text("Enter a fictional US shipping address.", exact=False).wait_for()
                    page.evaluate("()=>window.scFormEvents.confirm({})")
                    assert page.evaluate("window.confirmCount") == 0

                    def change(postal):
                        page.evaluate("""z => window.scFormEvents.change({
                            status:{shippingAddress:{complete:true}},value:{shippingAddress:{address:
                            {country:'US',state:'NC',postal_code:z,city:'Charlotte',
                             line1:'100 Example Street',line2:''}}}})""", postal)

                    change("28202")
                    page.get_by_text("Shipping: $4.69 · Test total: $24.19.", exact=False).wait_for()
                    page.evaluate("()=>window.scFormEvents.confirm({})")
                    assert page.evaluate("window.confirmCount") == 1
                    change("28203")
                    page.get_by_text("Shipping: $5.90 · Test total: $25.40.", exact=False).wait_for()
                    change("00000")
                    page.get_by_text("Shipping is unavailable.", exact=False).wait_for()
                    page.evaluate("()=>window.scFormEvents.confirm({})")
                    assert page.evaluate("window.confirmCount") == 1
                    assert attempts == ["28202", "28203", "00000"]
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    assert not errors, errors
                    print(width, theme, "passed", flush=True)
                    page.close()
            browser.close()
    finally:
        server.shutdown()


if __name__ == "__main__":
    test_browser()
