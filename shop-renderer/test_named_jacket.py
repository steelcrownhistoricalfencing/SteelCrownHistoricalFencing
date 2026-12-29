"""Live jackets: exact name, exact files, never a blank substitute."""
from copy import deepcopy
import hashlib
import io
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from PIL import Image

import named_jacket
from checkout import CheckoutError
from jacket_draft import JacketDraft
from live_catalog import LiveCatalog
from named_jacket import PRINT_ORIGIN, PrintArt, named_item, named_item_matches, size_of
from owner_review import ORIGIN
from production_orders import ProductionWorker, VerifiedPlan
from production_preflight import ProductionHold
from standard_jacket import FILES, VARIANTS
# Import modules, not test classes, so discovery does not run those tests twice.
import test_production_checkout
import test_production_orders
from test_production_orders import SID
from test_production_payment import line
from test_standard_jacket import catalog

LINE = line("team-jacket", "M", 1, "O’BRIEN")


def fake_back(source, name):
    if name == "UNPRINTABLE":
        raise CheckoutError(400, "Unsupported lettering character.")
    return b"back:" + name.encode()


class Art(PrintArt):
    """Real storage and URLs; tiny stand-ins for the private artwork."""
    def _render(self, placement, name):
        return fake_back(None, name) if placement == "back" else b"shared:" + placement.encode()


def printful_item(expected, art):
    return {"sync_variant_id": None, "variant_id": expected["variant_id"], "quantity": expected["quantity"],
            "out_of_stock": False, "discontinued": False,
            "options": [{"id": "stitch_color", "value": "black"}, {"id": "license_type", "value": []}],
            "files": [{"type": f["type"], "status": "ok", "hash": art.md5(f["url"], f["type"]), "dpi": 150,
                       "width": size_of(f["type"])[0], "height": size_of(f["type"])[1]}
                      for f in expected["files"]] + [{"type": "preview", "status": "waiting"}]}


def held_hat(expected):
    return {**deepcopy(test_production_orders.ART), **expected, "variant_id": 6789, "out_of_stock": False, "discontinued": False}


class ArtTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.art = Art(self.root, b"k" * 32)

    def test_only_the_back_depends_on_the_name(self):
        a, b = ({f["type"]: f["url"] for f in self.art.order_files(n)} for n in ("SMITH", "JONES"))
        self.assertEqual(set(a), set(FILES))
        self.assertEqual({p for p in FILES if a[p] != b[p]}, {"back"})
        self.assertNotIn("SMITH", "".join(a.values()))
        self.assertEqual(a["back"], {f["type"]: f["url"] for f in self.art.order_files("SMITH")}["back"])

    def test_printful_accepts_the_file_host(self):
        # Printful refuses any file host containing its own name.
        self.assertNotIn("printful", PRINT_ORIGIN)
        self.assertTrue(all(f["url"].startswith(PRINT_ORIGIN + "/") for f in self.art.order_files("SMITH")))

    def test_preview_panels_are_the_printed_ones(self):
        urls = self.art.shared_urls()
        self.assertEqual(set(urls), {"front", "sleeve_left", "sleeve_right", "details"})
        printed = {f["type"]: f["url"] for f in self.art.order_files("SMITH")}
        self.assertEqual(urls["front"], printed["default"])
        self.assertEqual(self.art.md5(urls["details"], "details"), hashlib.md5(b"shared:details").hexdigest())

    def test_stored_file_is_reused_not_rendered_again(self):
        url = next(f["url"] for f in self.art.order_files("SMITH") if f["type"] == "back")
        with patch.object(Art, "_render", side_effect=AssertionError("rendered twice")):
            self.art.order_files("SMITH")
        self.assertEqual(self.art.md5(url, "back"), hashlib.md5(b"back:SMITH").hexdigest())

    def test_check_refuses_before_payment_and_stores_no_name(self):
        with self.assertRaises(ProductionHold):
            self.art.check("UNPRINTABLE")
        self.art.check("SMITH")
        self.assertEqual(list((self.root / "jacket-print").glob("*-back.png")), [])

    def test_reads_need_an_exact_token(self):
        self.art.order_files("SMITH")
        token = self.art.token("back", "SMITH")
        self.assertEqual(self.art.read(token, "back"), b"back:SMITH")
        for t, p in (("0" * 64, "back"), (token, "default"), (token, "../back"), ("../" + token, "back")):
            self.assertIsNone(self.art.read(t, p))

    def test_old_backs_are_removed(self):
        self.art.order_files("SMITH")
        later = Art(self.root, b"k" * 32, clock=lambda: named_jacket.time.time() + named_jacket.KEEP_SECONDS + 60)
        later.order_files("JONES")
        self.assertIsNone(self.art.read(self.art.token("back", "SMITH"), "back"))
        self.assertIsNotNone(self.art.read(self.art.token("default", ""), "default"))

    def test_solid_panels_are_print_size(self):
        with Image.open(io.BytesIO(PrintArt(self.root, b"k" * 32)._render("label_inside", ""))) as im:
            self.assertEqual((im.size, im.getextrema()), ((375, 150), ((0, 0),) * 3))
            self.assertAlmostEqual(im.info["dpi"][0], 150, delta=.1)

    def test_item_must_match_every_file(self):
        expected = named_item(LINE, self.art)
        self.assertEqual(expected["variant_id"], VARIANTS["M"][0])
        self.assertNotIn("sync_variant_id", expected)
        good = printful_item(expected, self.art)
        self.assertTrue(named_item_matches(good, expected, self.art, True))
        blank = hashlib.md5(b"back:").hexdigest()
        for change in (lambda x: x["files"][1].update(hash=blank), lambda x: x["files"][0].update(status="failed"),
                       lambda x: x["files"][1].update(hash=None), lambda x: x["files"][0].update(width=1),
                       lambda x: x["files"][0].update(dpi=72), lambda x: x["files"].pop(2),
                       lambda x: x["files"].append(dict(x["files"][1])),
                       lambda x: x.update(variant_id=VARIANTS["L"][0]), lambda x: x.update(quantity=2),
                       lambda x: x.update(sync_variant_id=VARIANTS["M"][1]), lambda x: x.update(out_of_stock=True),
                       lambda x: x["options"][0].update(value="white")):
            bad = deepcopy(good); change(bad)
            self.assertFalse(named_item_matches(bad, expected, self.art, True))


class NamedWorkerTests(TestCase):
    """The paid order flow, with Printful downloading files after creation."""
    def setUp(self):
        test_production_orders.WorkerTests.setUp(self)
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.art = Art(temp.name, b"k" * 32)
        self.named = [deepcopy(LINE)]
        # Sales switches are off: closing sales never strands a paid order.
        hats, hat = self.approval.hats, self.remote.catalog
        self.approval = LiveCatalog({}, art=self.art, hats=hats)
        self.remote.product = lambda path: deepcopy(hat) if "@" in path else catalog()
        self.payload = None
        self.status = "ok"
        create = self.remote.create
        def created(payload):
            self.payload = deepcopy(payload)
            create(payload)
            # Printful may list the items in another order.
            self.remote.order["items"] = [printful_item(x, self.art) if "files" in x else held_hat(x) for x in reversed(payload["items"])]
            self.set_status(self.status)
        self.remote.create = created

    def set_status(self, status):
        for f in self.jacket()["files"]:
            f["status"] = status

    def jacket(self):
        return next(x for x in self.remote.order["items"] if not x["sync_variant_id"])

    def named_worker(self):
        session = deepcopy(self.session)
        goods = sum({"team-jacket": 6900, "dad-hat": 2700}[x["product"]] * x["quantity"] for x in self.named)
        money = goods + 869
        session.update(amount_subtotal=goods, amount_total=money)
        session["total_details"].update(amount_shipping=869, amount_tax=0)
        intent = session["payment_intent"]; intent.update(amount=money, amount_received=money)
        charge = intent["latest_charge"]; charge.update(amount=money, amount_captured=money)
        fee = charge["balance_transaction"]["fee"]
        charge["balance_transaction"].update(amount=money, net=money - fee)
        self.remote.estimate_cost = self.remote.final_cost = {"currency": "USD", "total": "63.46", "shipping": "8.69"}
        return ProductionWorker(self.remote, self.db, self.approval, b"x" * 32,
            lambda sid: VerifiedPlan(deepcopy(session), deepcopy(self.named), "STANDARD", 869),
            registration_verified=True)

    def test_named_order_confirmed_once(self):
        for _ in range(3):
            self.assertEqual(self.named_worker().process(SID), "submitted_verified")
        self.assertEqual((self.remote.creates, self.remote.confirms), (1, 1))
        back = next(f["url"] for f in self.payload["items"][0]["files"] if f["type"] == "back")
        self.assertEqual(self.art.md5(back, "back"), hashlib.md5("back:O’BRIEN".encode()).hexdigest())

    def test_waits_for_files_then_confirms_without_a_second_order(self):
        self.status = "waiting"
        for _ in range(2):
            with self.assertRaises(ProductionHold):
                self.named_worker().process(SID)
        self.assertEqual((self.remote.creates, self.remote.confirms), (1, 0))
        self.set_status("ok")
        self.assertEqual(self.named_worker().process(SID), "submitted_verified")
        self.assertEqual((self.remote.creates, self.remote.confirms), (1, 1))

    def test_plain_jacket_prints_our_files_not_the_saved_product(self):
        self.named = [line("team-jacket", "M")]
        self.assertEqual(self.named_worker().process(SID), "submitted_verified")
        item, = self.payload["items"]
        self.assertNotIn("sync_variant_id", item)
        back = next(f["url"] for f in item["files"] if f["type"] == "back")
        self.assertEqual(self.art.md5(back, "back"), hashlib.md5(b"back:").hexdigest())

    def test_hat_and_two_jackets_in_one_order(self):
        self.named = [line("dad-hat", "Black"), LINE, line("team-jacket", "L", 1, "SMITH")]
        for _ in range(2):
            self.assertEqual(self.named_worker().process(SID), "submitted_verified")
        self.assertEqual((self.remote.creates, self.remote.confirms), (1, 1))
        self.assertEqual([x.get("variant_id") or x["sync_variant_id"] for x in self.payload["items"]], [12345, VARIANTS["M"][0], VARIANTS["L"][0]])

    def test_swapped_names_are_never_confirmed(self):
        self.named = [LINE, line("team-jacket", "L", 1, "SMITH")]
        self.status = "waiting"
        with self.assertRaises(ProductionHold):
            self.named_worker().process(SID)
        first, second = self.remote.order["items"]
        for item in (first, second):
            for f in item["files"]:
                f["status"] = "ok"
        first["files"], second["files"] = second["files"], first["files"]
        self.assertEqual(self.named_worker().process(SID), "review_required")
        self.assertEqual(self.remote.confirms, 0)

    def test_no_print_files_means_no_order(self):
        self.approval.art = None
        with self.assertRaises(ProductionHold):
            self.named_worker().process(SID)
        self.assertEqual(self.remote.creates, 0)

    def test_wrong_back_is_never_confirmed(self):
        self.status = "waiting"
        with self.assertRaises(ProductionHold):
            self.named_worker().process(SID)
        self.set_status("ok")
        self.jacket()["files"][1]["hash"] = hashlib.md5(b"back:").hexdigest()
        self.assertEqual(self.named_worker().process(SID), "review_required")
        self.assertEqual(self.remote.confirms, 0)


class DraftPageTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.art = Art(temp.name, b"k" * 32)
        self.sent = []
        def lookup(ref):
            if not self.sent or self.sent[-1]["external_id"] != ref:
                return None
            expected, = self.sent[-1]["items"]
            item = printful_item(expected, self.art)
            for f, e in zip(item["files"], expected["files"]):
                f["url"] = e["url"]
            return {"id": 900, "status": "draft", "items": [item]}
        self.provider = Mock(product=lambda path: catalog(), create=self.sent.append, lookup=lookup)
        self.owner = Mock(authenticate=Mock(return_value="chris"), csrf=Mock(return_value="token"))
        runtime = Mock(start=Mock(return_value=True))
        runtime.queue.worker.catalog, runtime.queue.worker.provider = LiveCatalog({}, art=self.art), self.provider
        self.page = JacketDraft(self.owner, runtime)

    def request(self, method="GET", query="", origin=ORIGIN, **fields):
        body = urlencode(fields).encode(); seen = {}
        html = b"".join(self.page.handle({"REQUEST_METHOD": method, "QUERY_STRING": query, "HTTP_ORIGIN": origin,
            "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body)}, lambda s, h: seen.update(status=s[:3], **dict(h)))).decode()
        return seen, html

    def test_draft_is_created_compared_and_never_confirmed(self):
        seen, _ = self.request("POST", csrf="token", size="L", name="Mineweaser")
        self.assertEqual(seen["status"], "303")
        self.assertEqual(self.sent[0]["items"][0]["variant_id"], VARIANTS["L"][0])
        seen, html = self.request(query=seen["Location"].partition("?")[2])
        self.assertIn("All files match.", html)
        self.provider.confirm.assert_not_called()

    def test_plain_draft(self):
        self.assertEqual(self.request("POST", csrf="token", size="L", name="")[0]["status"], "303")
        self.assertIn(self.art.token("back", ""), self.sent[0]["items"][0]["files"][1]["url"])

    def test_refuses_strangers_and_forgeries(self):
        good = dict(csrf="token", size="L", name="Mineweaser")
        for code, origin, change in (("403", "https://evil.example", {}), ("403", ORIGIN, {"csrf": "bad"}),
                                     ("400", ORIGIN, {"name": "<b>"}), ("400", ORIGIN, {"size": "9XL"})):
            self.assertEqual(self.request("POST", origin=origin, **{**good, **change})[0]["status"], code)
        self.owner.authenticate.side_effect = CheckoutError(401, "Sign in.")
        self.assertEqual(self.request("POST", **good)[0]["status"], "401")
        self.assertEqual(self.sent, [])


class NamedProducerTests(TestCase):
    def test_unprintable_name_blocks_before_stripe(self):
        base = test_production_checkout.ProducerTests("test_session_is_signed_and_locked"); base.setUp()
        base.env.update(SHOP_LIVE_SELL_JACKETS="enabled", SHOP_LIVE_NAMED_JACKETS="enabled")
        with tempfile.TemporaryDirectory() as root:
            base.catalog.art = Art(root, b"k" * 32)
            with self.assertRaises(ProductionHold):
                base.create([line("dad-hat", "Black"), line("team-jacket", "M", 1, "UNPRINTABLE")])
        self.assertEqual((base.sessions.calls, base.verified), ([], 0))
