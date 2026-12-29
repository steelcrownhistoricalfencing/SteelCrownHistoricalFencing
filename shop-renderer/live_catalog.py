"""Everything the live store sells, and how each product is ordered from Printful.

Add a fixed design (nothing personalized) with one more `Fixed(...)` entry in
PRODUCTS. `python product_setup.py <Printful product ID>` prints the entry. The
cart, checkout, payment check, fulfillment, emails and order pages all read
this list. See contributing/shop-catalog.md for the full steps.

An order line is {"product", "variant", "name", "quantity"}. `name` is "" unless
the product takes lettering. Prices are only ever taken from here.
"""
from dataclasses import dataclass, field
import hashlib
import json
import re

from checkout import CheckoutError, normalized_name
import named_jacket
from named_jacket import named_item, named_item_matches
from production_preflight import ProductionHold
import standard_jacket

SITE_PHOTOS = "https://steelcrownhistoricalfencing.com/assets/shop/"
MAX_LINES, MAX_QUANTITY, MAX_MERCHANDISE = 8, 5, 50000
PRICE_ID = re.compile(r"price_[A-Za-z0-9]{10,200}")
TAX_CODE = re.compile(r"txcd_(?!00000000)[0-9]{8}")
STRIPE_LIMIT = 500  # characters in one metadata value


def hold(message):
    raise ProductionHold(message)


def positive(value):
    return type(value) is int and 0 < value < 10**15


def plain_color(value):
    """Printful saves thread colors as #96a1a8 but returns #96A1A8 in an order."""
    if isinstance(value, list):
        return [plain_color(v) for v in value]
    return value.lower() if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value) else value


def design_signature(item):
    """Pin exact provider file IDs, types, hashes, processed status and options.

    Provider file hashes are identifiers for reconciliation, not proof of
    physical print quality. Approval requires a separately inspected sample.
    No URLs or original artwork are stored in the manifest.
    """
    try:
        files = item["files"]
        options = item["options"]
        if (not isinstance(files, list) or not files or not isinstance(options, list)
                or any(not positive(f["id"]) or not isinstance(f["type"], str)
                       or not re.fullmatch(r"[0-9a-fA-F]{32,64}", f["hash"])
                       or f["status"] != "ok" for f in files)
                or len({f["type"] for f in files}) != len(files)
                or any(not isinstance(option["id"], str) or "value" not in option for option in options)
                or len({option["id"] for option in options}) != len(options)):
            hold("Print files or embroidery options are unverified.")
        identity = {"files": sorted((f["type"], f["id"], f["hash"].lower()) for f in files),
                    "options": sorted((o["id"], plain_color(o["value"])) for o in options)}
        return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError, KeyError, AttributeError):
        hold("Print files or embroidery options are unverified.")


@dataclass(frozen=True)
class Approved:
    """A synced Printful variant whose artwork the owner approved."""
    sync_id: int
    catalog_id: int
    design_hash: str


@dataclass(frozen=True)
class Product:
    key: str
    title: str
    price: int               # cents
    photo: str
    path: str                # Printful store product
    switch: str              # environment setting that opens sales
    stripe_price: str = ""   # live Price ID, or an environment setting naming it
    tax_code: str = ""       # Stripe product tax code, or an environment setting
    names_switch: str = ""   # set only for products that take a name

    def _setting(self, env, value, pattern):
        value = value if pattern.fullmatch(value) else env.get(value, "")
        return value if pattern.fullmatch(value) else hold(f"{self.title} is not set up in Stripe.")

    def stripe(self, env):
        return self._setting(env, self.stripe_price, PRICE_ID), self._setting(env, self.tax_code, TAX_CODE)

    def describe(self, variant):
        return variant


@dataclass(frozen=True)
class Fixed(Product):
    """A saved Printful product, printed exactly as saved."""
    external_id: str = ""
    approved: dict = field(default_factory=dict)
    note: str = ""

    def variants(self, shop):
        return tuple(self._approved(shop))

    def _approved(self, shop):
        return self.approved or shop.hats

    def describe(self, variant):
        return f"{variant} · {self.note}" if self.note else variant

    def item(self, line, saved, shop, *, estimate=False):
        pinned = self._approved(shop)[line["variant"]]
        rows = [v for v in saved.get("sync_variants", []) if v.get("id") == pinned.sync_id]
        if saved.get("sync_product", {}).get("external_id") != self.external_id or len(rows) != 1:
            hold(f"{self.title} changed in Printful.")
        row = rows[0]
        if (row.get("synced") is not True or row.get("is_ignored") is not False
                or row.get("availability_status") != "active" or row.get("variant_id") != pinned.catalog_id
                or design_signature(row) != pinned.design_hash):
            hold(f"{self.title} stock or artwork changed.")
        # Printful drops the saved thread colors from an order unless they are
        # sent again, and would then choose its own.
        options = [{"id": o["id"], "value": o["value"]} for o in row["options"] if o["value"] not in ([], "", None)]
        return {"sync_variant_id": pinned.sync_id, "quantity": line["quantity"], **({"options": options} if options else {})}

    def matches(self, actual, expected, line, shop, check_stock):
        pinned = self._approved(shop)[line["variant"]]
        return (actual["sync_variant_id"] == pinned.sync_id and actual["variant_id"] == pinned.catalog_id
                and actual["quantity"] == line["quantity"] and design_signature(actual) == pinned.design_hash
                and (not check_stock or (actual["out_of_stock"] is False and actual["discontinued"] is False)))

    def pin(self, line, shop):
        return vars(self._approved(shop)[line["variant"]])


@dataclass(frozen=True)
class Jacket(Product):
    """The team jacket. Every panel is our own file, with or without a name."""

    def variants(self, shop):
        return tuple(standard_jacket.VARIANTS)

    def describe(self, variant):
        return f"Size {variant}"

    def item(self, line, saved, shop, *, estimate=False):
        # The saved product proves size and stock. Names don't change the price.
        plain = standard_jacket.saved_item(line, saved)
        return plain if estimate else named_item(line, shop.art)

    def matches(self, actual, expected, line, shop, check_stock):
        return named_item_matches(actual, expected, shop.art, check_stock)

    def pin(self, line, shop):
        return named_jacket.VERSION


PRODUCTS = (
    Jacket(key="team-jacket", title="Steel Crown Team Jacket", price=6900,
           photo="team-jacket-front-hd.webp", path=f"/store/products/{standard_jacket.PRODUCT_ID}",
           switch="SHOP_LIVE_SELL_JACKETS", names_switch="SHOP_LIVE_NAMED_JACKETS",
           stripe_price=standard_jacket.PRICE_ID, tax_code=standard_jacket.TAX_CODE),
    # Hat approvals stay in the SHOP_LIVE_APPROVED_HATS setting.
    Fixed(key="dad-hat", title="Steel Crown Dad Hat", price=2700, note="One size, adjustable",
          photo="dad-hat-black-left-front.webp", path="/store/products/@6b2967b4a1dbf2",
          external_id="6b2967b4a1dbf2", switch="SHOP_LIVE_PUBLIC_HATS",
          stripe_price="STRIPE_LIVE_HAT_PRICE_ID", tax_code="STRIPE_LIVE_HAT_TAX_CODE"),
)
PATHS = frozenset(p.path for p in PRODUCTS)


def approved_hats(env):
    """Owner-approved hat artwork. Any mistake in the setting approves nothing."""
    try:
        raw = json.loads(env.get("SHOP_LIVE_APPROVED_HATS", "{}"))
        result = {}
        for color, item in raw.items():
            if (color not in {"Black", "Dark Grey"} or set(item) != {"sync_id", "catalog_id", "design_hash"}
                    or any(type(item[k]) is not int or item[k] <= 0 for k in ("sync_id", "catalog_id"))
                    or not re.fullmatch(r"[a-f0-9]{64}", item["design_hash"])):
                return {}
            result[color] = Approved(**item)
        return result
    except (TypeError, ValueError, KeyError, AttributeError):
        return {}


class LiveCatalog:
    """The product list plus this deployment's approvals, artwork and switches."""

    def __init__(self, env, *, art=None, products=PRODUCTS, hats=None):
        self.env, self.art = env, art
        self.products = {p.key: p for p in products}
        self.hats = approved_hats(env) if hats is None else hats

    def on_sale(self, key):
        product = self.products[key]
        return (self.env.get(product.switch) == "enabled" and bool(product.variants(self))
                and (not isinstance(product, Jacket) or self.art is not None))

    def names_on_sale(self, key):
        switch = self.products[key].names_switch
        return bool(switch) and self.on_sale(key) and self.env.get(switch) == "enabled"

    def quote(self, lines):
        """Validate untrusted or signed lines and price them. CheckoutError if wrong."""
        if not isinstance(lines, list) or not 1 <= len(lines) <= MAX_LINES:
            raise CheckoutError(400, f"An order can have up to {MAX_LINES} different items.")
        result, seen = [], set()
        for line in lines:
            if not isinstance(line, dict) or set(line) != {"product", "variant", "name", "quantity"}:
                raise CheckoutError(400, "Your cart couldn't be read. Please add your items again.")
            key, variant, name, quantity = (line[k] for k in ("product", "variant", "name", "quantity"))
            product = self.products.get(key) if isinstance(key, str) else None
            if product is None or not isinstance(variant, str) or variant not in product.variants(self):
                raise CheckoutError(400, "An item in your cart is no longer available.")
            if type(quantity) is not int or not 1 <= quantity <= MAX_QUANTITY:
                raise CheckoutError(400, f"Choose between 1 and {MAX_QUANTITY} of each item.")
            if name != normalized_name(name) or (name and not product.names_switch):
                raise CheckoutError(400, "The name on an item isn't valid.")
            if (key, variant, name) in seen:
                raise CheckoutError(400, "Your cart lists the same item twice.")
            seen.add((key, variant, name))
            result.append({**line, "unit_amount": product.price, "subtotal": product.price * quantity})
        total = sum(line["subtotal"] for line in result)
        if total > MAX_MERCHANDISE:
            raise CheckoutError(400, f"Orders are limited to ${MAX_MERCHANDISE // 100}. Please split it, or email us.")
        return {"lines": result, "total": total, "count": sum(line["quantity"] for line in result)}

    def require_on_sale(self, quote):
        for line in quote["lines"]:
            product = self.products[line["product"]]
            if not self.on_sale(product.key):
                raise CheckoutError(409, f"The {product.title} isn't on sale right now. Please remove it from your cart.")
            if line["name"] and not self.names_on_sale(product.key):
                raise CheckoutError(409, f"The {product.title} can't be ordered with a name right now.")

    def quantities(self, quote):
        """Units of each product: one Stripe line item each."""
        result = {}
        for line in quote["lines"]:
            result[line["product"]] = result.get(line["product"], 0) + line["quantity"]
        return result

    def prices(self, keys):
        return {key: self.products[key].stripe(self.env) for key in sorted(keys)}

    def items(self, quote, provider, *, estimate=False):
        """Printful order items, checked against what Printful has right now."""
        saved = {key: provider.product(self.products[key].path) for key in self.quantities(quote)}
        try:
            return [self.products[line["product"]].item(line, saved[line["product"]], self, estimate=estimate)
                    for line in quote["lines"]]
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise error if isinstance(error, ProductionHold) else ProductionHold("A product needs review.") from None

    def pins(self, quote):
        return [self.products[line["product"]].pin(line, self) for line in quote["lines"]]

    def items_match(self, actual, expected, quote, check_stock):
        """Each expected item appears exactly once, with nothing left over."""
        left = list(actual)
        if len(left) != len(expected):
            return False
        for item, line in zip(expected, quote["lines"], strict=True):
            product = self.products[line["product"]]
            for candidate in left:
                try:
                    found = product.matches(candidate, item, line, self, check_stock)
                except (KeyError, TypeError, ValueError, AttributeError):
                    found = False
                if found:
                    left.remove(candidate)
                    break
            else:
                return False
        return not left

    def card(self, line):
        """How a line is shown to customers and in emails."""
        product = self.products[line["product"]]
        return {"title": product.title, "details": product.describe(line["variant"]), "name": line["name"],
                "names": bool(product.names_switch), "quantity": line["quantity"],
                "amount": product.price * line["quantity"], "photo": SITE_PHOTOS + product.photo}

    def public(self, open_now):
        """What the website's cart needs to know. No secrets."""
        return {key: {"title": p.title, "price": p.price, "photo": p.photo, "on_sale": open_now and self.on_sale(key),
                      "names": open_now and self.names_on_sale(key),
                      "variants": {v: p.describe(v) for v in p.variants(self)}} for key, p in self.products.items()}


def pack(lines):
    """Order lines as short text for Stripe metadata."""
    text = json.dumps([[line["product"], line["variant"], line["quantity"], line["name"]] for line in lines],
                      ensure_ascii=False, separators=(",", ":"))
    return text if len(text) <= STRIPE_LIMIT else hold("This order has too many items.")


def unpack(text):
    try:
        return [{"product": product, "variant": variant, "name": name, "quantity": quantity}
                for product, variant, quantity, name in json.loads(text)]
    except (TypeError, ValueError):
        hold("Order lines are unreadable.")
