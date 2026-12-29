"""The product list: cart rules, Printful matching, and adding a product by configuration."""
from copy import deepcopy
from unittest import TestCase

from checkout import CheckoutError
from live_catalog import Approved, Fixed, LiveCatalog, PRODUCTS, approved_hats, design_signature, pack, unpack
from production_payment import sign_checkout_plan, verify_paid_plan
from production_preflight import ProductionHold
from production_orders import VerifiedPlan, build_payload, order_matches
import product_setup
from test_production_payment import ADDRESS, SECRET, SID, fixtures, line, stripe_price

ART = {"files": [{"id": 5, "type": "front", "hash": "c" * 32, "status": "ok"}], "options": []}
SAVED = {"sync_product": {"external_id": "shirt1", "name": "Club Shirt"},
         "sync_variants": [{**deepcopy(ART), "id": 70 + i, "variant_id": 80 + i, "synced": True, "is_ignored": False,
                            "availability_status": "active", "retail_price": "25.00", "name": f"Club Shirt / {size}"}
                           for i, size in enumerate(("S", "M"))]}


def shirt():
    """The exact entry product_setup.py prints, with the placeholders filled in."""
    text = (product_setup.entry(SAVED).replace("CHANGE-ME.webp", "shirt.webp").replace("CHANGE-ME", "club-shirt")
            .replace("price_CHANGE_ME", "price_" + "SHIRTPRICE1").replace("txcd_CHANGE_ME", "txcd_" + "87654321").replace("CHANGE_ME", "SHIRTS"))
    product, = eval(text, {"Fixed": Fixed, "Approved": Approved})
    return product


class CartRules(TestCase):
    def setUp(self):
        self.shop = LiveCatalog({}, hats={"Black": Approved(1, 2, "a" * 64)})

    def test_prices_come_from_the_list(self):
        quote = self.shop.quote([line("dad-hat", "Black", 2), line("team-jacket", "L", 1, "SMITH"), line("team-jacket", "L", 3)])
        self.assertEqual((quote["total"], quote["count"]), (5400 + 6900 * 4, 6))
        self.assertEqual(self.shop.quantities(quote), {"dad-hat": 2, "team-jacket": 4})

    def test_bad_lines(self):
        good = line("team-jacket", "L", 1, "SMITH")
        for lines in (None, [], [good, good], [good] * 9, [{**good, "price": 1}], [{**good, "quantity": True}], [{**good, "quantity": 0}],
                      [{**good, "name": "smith"}], [{**good, "name": "<B>"}], [{**good, "name": None}], [{**good, "variant": ["L"]}],
                      [{**good, "product": ["x"]}], [line("dad-hat", "Black", 1, "SMITH")], [line("dad-hat", "Dark Grey")], [line("mug", "One")],
                      [line("team-jacket", s, 5) for s in ("S", "M")]):
            with self.assertRaises(CheckoutError, msg=str(lines)):
                self.shop.quote(lines)

    def test_switches_are_separate(self):
        jacket, named, hat = line("team-jacket", "L"), line("team-jacket", "L", 1, "SMITH"), line("dad-hat", "Black")
        def sellable(*lines):
            try:
                self.shop.require_on_sale(self.shop.quote(list(lines)))
                return True
            except CheckoutError:
                return False
        self.assertFalse(sellable(hat) or sellable(jacket))
        self.shop.env.update(SHOP_LIVE_PUBLIC_HATS="enabled", SHOP_LIVE_SELL_JACKETS="enabled")
        self.assertFalse(sellable(jacket))  # no print files, no sale
        self.shop.art = object()
        self.assertTrue(sellable(hat, jacket))
        self.assertFalse(sellable(named))
        self.shop.env["SHOP_LIVE_NAMED_JACKETS"] = "enabled"
        self.assertTrue(sellable(hat, jacket, named))
        self.shop.env["SHOP_LIVE_PUBLIC_HATS"] = "disabled"
        self.assertFalse(sellable(hat, jacket))
        self.assertTrue(self.shop.public(True)["team-jacket"]["names"])
        self.assertFalse(any(p["on_sale"] or p["names"] for p in self.shop.public(False).values()))

    def test_lines_survive_stripe(self):
        lines = [line("team-jacket", s, 5, "Ñ" * 18) for s in ("XS", "S", "M", "L", "XL", "2XL", "3XL")] + [line("dad-hat", "Black")]
        self.assertEqual(unpack(pack(lines)), lines)
        for text in ("", "{}", "[1]", '[["a","b"]]'):
            with self.assertRaises(ProductionHold):
                unpack(text) or self.fail_empty()

    def fail_empty(self):
        raise ProductionHold("empty")  # an empty order is refused by quote()

    def test_hat_approval_setting(self):
        good = '{"Black":{"sync_id":1,"catalog_id":2,"design_hash":"%s"}}' % ("a" * 64)
        self.assertEqual(approved_hats({"SHOP_LIVE_APPROVED_HATS": good}), {"Black": Approved(1, 2, "a" * 64)})
        for bad in ("", "[]", "{", good.replace("Black", "Pink"), good.replace("1,", "true,"), good.replace("aaaa", "zzzz")):
            self.assertEqual(approved_hats({"SHOP_LIVE_APPROVED_HATS": bad}), {})


class NewProduct(TestCase):
    """A fixed design needs only one entry in PRODUCTS."""

    def setUp(self):
        self.product = shirt()
        self.shop = LiveCatalog({"SHOP_LIVE_SELL_SHIRTS": "enabled"}, products=(*PRODUCTS, self.product), hats={})
        self.lines = [line("club-shirt", "S", 2), line("club-shirt", "M")]
        self.provider = type("P", (), {"product": lambda _, path: deepcopy(SAVED)})()

    def test_paid_order_reaches_printful(self):
        self.shop.require_on_sale(self.shop.quote(self.lines))
        self.assertEqual(self.shop.public(True)["club-shirt"]["variants"], {"S": "S", "M": "M"})
        session, items, _ = fixtures()
        session["metadata"] = sign_checkout_plan(SECRET, SID, self.shop, self.lines, "STANDARD", 1338, ADDRESS)
        session.update(amount_subtotal=7500, amount_total=7500 + 1338 + 600)
        session["total_details"]["amount_tax"] = 600
        items["data"] = [{"quantity": 3, "currency": "usd", "price": {"id": "price_SHIRTPRICE1", "livemode": True},
                          "amount_subtotal": 7500, "amount_tax": 500, "amount_total": 8000, "amount_discount": 0}]
        prices = {"club-shirt": stripe_price("price_SHIRTPRICE1", "txcd_87654321", 2500)}
        plan = verify_paid_plan(session, items, prices, secret=SECRET, catalog=self.shop)
        payload, quote = build_payload(plan, self.shop, self.provider)
        self.assertEqual(payload["items"], [{"sync_variant_id": 70, "quantity": 2}, {"sync_variant_id": 71, "quantity": 1}])
        held = [{**deepcopy(ART), "sync_variant_id": 70 + i, "variant_id": 80 + i, "quantity": q, "out_of_stock": False, "discontinued": False}
                for i, q in ((1, 1), (0, 2))]  # Printful may list them in any order
        order = {**deepcopy(payload), "id": 9, "store": 1, "is_sample": False, "not_synced": False,
                 "has_discontinued_items": False, "needs_approval": False, "items": held}
        self.assertTrue(order_matches(order, payload, quote, self.shop, 1))
        for change in (lambda x: x.pop(), lambda x: x.append(deepcopy(x[0])), lambda x: x[0].update(quantity=2),
                       lambda x: x.__setitem__(0, deepcopy(x[1])), lambda x: x[1]["files"][0].update(hash="d" * 32), lambda x: x[0].update(out_of_stock=True)):
            changed = deepcopy(order); change(changed["items"])
            self.assertFalse(order_matches(changed, payload, quote, self.shop, 1))

    def test_changed_artwork_or_stock_stops_orders(self):
        for change in (dict(availability_status="out_of_stock"), dict(files=[{**ART["files"][0], "hash": "d" * 32}]), dict(synced=False), dict(variant_id=1)):
            saved = deepcopy(SAVED); saved["sync_variants"][0].update(change)
            with self.assertRaises(ProductionHold):
                self.shop.items(self.shop.quote(self.lines), type("P", (), {"product": lambda _, path: saved})())

    def test_setup_refuses_ambiguous_variants(self):
        saved = deepcopy(SAVED); saved["sync_variants"][1]["name"] = "Club Shirt / S"
        with self.assertRaises(SystemExit):
            product_setup.entry(saved)
        self.assertEqual(self.product.approved["S"], Approved(70, 80, design_signature(ART)))
