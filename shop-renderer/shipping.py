"""Read-only Printful shipping estimates. No order or payment mutations."""
import re
import threading
import time
from collections import deque
from decimal import Decimal
from checkout import CheckoutError, cart_quote, COLORS

HAT_EXTERNAL_ID = "6b2967b4a1dbf2"
STATES = frozenset("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
ZIP = re.compile(r"[0-9]{5}(?:-[0-9]{4})?")
RATE = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,2})?")


def destination(data):
    if not isinstance(data, dict) or set(data) - {"state_code", "zip", "city"}:
        raise CheckoutError(400, "Enter a US shipping destination.")
    state, zip_code, city = data.get("state_code"), data.get("zip"), data.get("city", "")
    if not isinstance(state, str) or state not in STATES or not isinstance(zip_code, str) or not ZIP.fullmatch(zip_code):
        raise CheckoutError(400, "Choose a US state and enter a valid ZIP code.")
    if not isinstance(city, str) or len(city) > 80 or any(not (c.isalpha() or c in " .'-") for c in city):
        raise CheckoutError(400, "Enter a valid city name.")
    result = {"country_code": "US", "state_code": state, "zip": zip_code}
    if city.strip():
        result["city"] = city.strip()
    return result


def positive_id(value):
    return type(value) is int and value > 0


class ShippingQuotes:
    def __init__(self, renderer, clock=time.monotonic):
        self.renderer, self.clock = renderer, clock
        self.lock, self.starts = threading.Lock(), deque()
        self.hat_cache, self.hat_time = {}, 0

    def reserve(self):
        with self.lock:
            now = self.clock()
            while self.starts and now - self.starts[0] >= 60:
                self.starts.popleft()
            if len(self.starts) >= 12:
                raise CheckoutError(429, "Shipping estimates are busy. Try again in a minute.")
            self.starts.append(now)

    def hats(self):
        if self.hat_cache and self.clock() - self.hat_time < 60:
            return self.hat_cache
        data = self.renderer.remote("GET", "/store/products/@" + HAT_EXTERNAL_ID)
        product, variants = data.get("sync_product", {}), data.get("sync_variants", [])
        if product.get("external_id") != HAT_EXTERNAL_ID:
            raise CheckoutError(409, "The published hat configuration needs review.")
        # Verify each actual synced variant against the public catalog's color,
        # not a guessed product/variant ID or client-supplied label.
        synced = [v for v in variants if v.get("synced") is True and not v.get("is_ignored")]
        catalog = {}
        result = {}
        for v in synced:
            variant_id, product_id = v.get("variant_id"), (v.get("product") or {}).get("product_id")
            if not positive_id(variant_id) or not positive_id(product_id):
                continue
            if product_id not in catalog:
                catalog[product_id] = self.renderer.remote("GET", f"/products/{product_id}")
            matches = [entry for entry in catalog[product_id].get("variants", []) if entry.get("id") == variant_id]
            if len(matches) != 1:
                continue
            color = matches[0].get("color")
            if color not in COLORS:
                continue
            if color in result:
                raise CheckoutError(409, "The hat variants need review.")
            result[color] = variant_id
        if not result:
            raise CheckoutError(409, "No verified hat variants are available.")
        self.hat_cache, self.hat_time = result, self.clock()
        return result

    def quote(self, data):
        if not isinstance(data, dict) or set(data) != {"items", "destination"}:
            raise CheckoutError(400, "Enter your cart and US shipping destination.")
        quote = cart_quote(data["items"])
        recipient = destination(data["destination"])
        self.reserve()
        items = []
        for line in quote["lines"]:
            if line["product"] == "team-jacket":
                _, variants, _, _ = self.renderer.catalog()
                variant = variants.get(line["size"])
            else:
                variant = self.hats().get(line["color"])
            if not positive_id(variant):
                raise CheckoutError(409, "A selected product is unavailable for shipping estimates.")
            items.append({"variant_id": variant, "quantity": line["quantity"],
                          "value": f'{Decimal(line["unit_amount"]) / 100:.2f}'})
        response = self.renderer.remote("POST", "/shipping/rates", {
            "recipient": recipient, "items": items, "currency": "USD", "locale": "en_US"})
        if not isinstance(response, list):
            raise CheckoutError(502, "Printful returned an invalid shipping estimate.")
        rates = []
        for rate in response:
            if not isinstance(rate, dict) or rate.get("currency") != "USD":
                continue
            amount, name = rate.get("rate"), rate.get("name")
            if not isinstance(amount, str) or not RATE.fullmatch(amount) or not isinstance(name, str) or not 1 <= len(name) <= 120:
                continue
            cents = int(Decimal(amount) * 100)
            option = {"name": name, "amount": cents, "estimated_total": quote["total"] + cents}
            lo, hi = rate.get("minDeliveryDays"), rate.get("maxDeliveryDays")
            if type(lo) is int and type(hi) is int and 0 <= lo <= hi <= 365:
                option["min_delivery_days"], option["max_delivery_days"] = lo, hi
            rates.append(option)
        if not rates:
            raise CheckoutError(409, "Printful has no shipping estimate for this cart and destination.")
        return {"estimate_only": True, "currency": "usd", "merchandise_total": quote["total"],
                "rates": sorted(rates, key=lambda r: r["amount"])}
