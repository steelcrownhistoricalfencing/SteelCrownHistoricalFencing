"""Optional local visual/browser regression; no Stripe or Printful network calls.

Run: python owner_review_browser.py (Playwright and Chromium required).
Set CHROMIUM_EXECUTABLE for a system-installed browser if needed.
"""
import os
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from wsgiref.simple_server import make_server
from checkout import Checkout
from owner_review import OwnerReview, PATH
from server import application_factory
from test_owner_review import ReviewStripe, HatRenderer, OWNER, SID, signed_review_event


def main():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.environ.get("CHROMIUM_EXECUTABLE") or None,
                                  args=["--no-sandbox"])
        try:
            for width, scheme in ((1440,"light"),(1440,"dark"),(390,"light"),(390,"dark")):
                stripe,renderer=ReviewStripe(),HatRenderer()
                checkout=Checkout(renderer,stripe,shipping_form=True)
                owner=OwnerReview(checkout,renderer,OWNER)
                app=application_factory(renderer,checkout,owner=owner)
                with make_server("127.0.0.1",0,app) as server:
                    url=f"http://127.0.0.1:{server.server_port}"
                    thread=Thread(target=server.serve_forever,daemon=True)
                    with patch("owner_review.ORIGIN",url):
                        thread.start()
                        context=browser.new_context(viewport={"width":width,"height":900},
                                                     color_scheme=scheme,http_credentials={
                            "username":"chris","password":OWNER["SHOP_OWNER_CHRIS_PASSWORD"]})
                        try:
                            page=context.new_page()
                            page.goto(url+PATH)
                            page.get_by_text("Jacket production artwork required",exact=True).wait_for()
                            assert page.get_by_text("Awaiting sandbox processing",exact=True).is_visible()
                            assert page.get_by_role("button",name="Run sandbox processing").count()==1
                            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                            if os.environ.get("REVIEW_SCREENSHOTS"):
                                directory=Path(os.environ["REVIEW_SCREENSHOTS"])
                                directory.mkdir(parents=True,exist_ok=True)
                                page.screenshot(path=str(directory/f"review-{width}-{scheme}.png"),full_page=True)
                            # Simulate a real signed payment webhook; the owner
                            # never clicks a review or shipment button.
                            checkout.webhook(*signed_review_event())
                            page.reload()
                            page.get_by_text("Automatically processed (sandbox)",exact=True).wait_for()
                            assert page.get_by_role("button",name="Run sandbox processing").count()==0
                            assert page.get_by_role("button",name="Simulate owner approval").count()==0
                            assert stripe.sessions[SID]["metadata"]["sc_review_state"]=="auto_ready"
                            assert len(stripe.writes)==1
                            assert page.get_by_text("Jacket production artwork required",exact=True).is_visible()
                            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                            if os.environ.get("REVIEW_SCREENSHOTS"):
                                page.screenshot(path=str(directory/f"auto-{width}-{scheme}.png"),full_page=True)
                            assert page.get_by_text("Estimated fulfillment costs",exact=True).is_visible()
                            assert page.get_by_text("$16.69",exact=True).is_visible()
                            assert all(method=="GET" or (method,path)==("POST","/orders/estimate-costs")
                                       for method,path,_ in renderer.calls)
                            print(width,scheme,"passed")
                        finally:
                            context.close()
                            server.shutdown()
                            thread.join()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
