"""Print files and order items for every live jacket, with or without a name.

Printful refuses to reuse the synchronized product's generated panels in a
custom order ("temporary print file"), so jackets are ordered from the
catalog variant with all six panels supplied by URL. Five never change. Only
the back is rendered per name, from the original artwork. Printful reports the
MD5 of each file it stored, which proves it will print exactly our bytes.
Unnamed jackets use the same path, so both always carry the same design.
"""
import hashlib
import hmac
import os
from pathlib import Path
import re
import tempfile
import threading
import time

from PIL import Image

from artwork_store import ArtworkStore, FrontArtworkStore
from checkout import CheckoutError
from jacket_artwork_proof import PANEL_SPECS, encode, front_from_measured_geometry
from production_art import DPI, build_back_candidate
from production_preflight import ProductionHold
from standard_jacket import FILES, VARIANTS, approved_jacket_items

FLAG = "SHOP_LIVE_NAMED_JACKETS"
# Printful rejects file URLs whose host contains "printful" ("not a valid URL"),
# which rules out this service's onrender.com name. This is a custom domain of
# the same service.
PRINT_ORIGIN = "https://shop.steelcrownhistoricalfencing.com"
ROUTE = re.compile(r"/jacket-print/([0-9a-f]{64})/([a-z_]+)\.png")
# Change when the artwork or layout changes: Printful caches files by URL.
VERSION = "v2"
KEEP_SECONDS = 90 * 86400
OPTIONS = [{"id": "stitch_color", "value": "black"}]


def hold(message):
    raise ProductionHold(message)


def size_of(placement):
    return PANEL_SPECS["front" if placement == "default" else placement]


class PrintArt:
    """Private print files, readable only through unguessable per-name URLs."""

    def __init__(self, directory, secret, *, clock=time.time):
        self.root = Path(directory)
        self.files = self.root / "jacket-print"
        self.secret, self.clock = secret, clock
        self.lock = threading.Lock()  # one full-resolution render at a time

    def token(self, placement, name):
        subject = "back:" + name if placement == "back" else "shared:" + placement
        return hmac.new(self.secret, f"jacket-print-{VERSION}:{subject}".encode(), hashlib.sha256).hexdigest()

    def _render(self, placement, name):
        if placement == "back":
            source = ArtworkStore(self.root).read()
            if source is None:
                hold("Original back artwork is not available.")
            return build_back_candidate(source, name)
        if placement == "default":
            source = FrontArtworkStore(self.root).read()
            if source is None:
                hold("Original front artwork is not available.")
            return encode(front_from_measured_geometry(source))
        # The reviewed template's sleeves, details and inside label are black.
        return encode(Image.new("RGB", size_of(placement), (0, 0, 0)))

    def _path(self, token, placement):
        return self.files / f"{token}-{placement}.png"

    def _ensure(self, placement, name):
        path = self._path(self.token(placement, name), placement)
        if not path.is_file():
            data = self._render(placement, name)
            self.files.mkdir(mode=0o700, exist_ok=True)
            fd, temp = tempfile.mkstemp(dir=self.files, prefix=".new-")
            try:
                with os.fdopen(fd, "wb") as out:
                    out.write(data)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temp, path)
            except BaseException:
                Path(temp).unlink(missing_ok=True)
                raise
        return path

    def check(self, name):
        """Prove this name can be printed, before payment. Stores no name."""
        try:
            with self.lock:
                for placement in FILES:
                    if placement != "back":
                        self._ensure(placement, "")
                self._render("back", name)
        except (OSError, CheckoutError):
            hold("This name cannot be printed.")

    def order_files(self, name):
        """Store the paid order's files once, so retries always send the same bytes."""
        try:
            with self.lock:
                for old in self.files.glob("*-back.png") if self.files.is_dir() else ():
                    if self.clock() - old.stat().st_mtime > KEEP_SECONDS:
                        old.unlink()
                for placement in FILES:
                    self._ensure(placement, name)
        except (OSError, CheckoutError):
            hold("Jacket print files could not be prepared.")
        return [{"type": p, "url": f"{PRINT_ORIGIN}/jacket-print/{self.token(p, name)}/{p}.png"} for p in FILES]

    def shared_urls(self):
        """Garment panels that never change, for previews. Keyed like Printful's mockups."""
        with self.lock:
            for placement in FILES:
                if placement != "back":
                    self._ensure(placement, "")
        return {"front" if p == "default" else p: f"{PRINT_ORIGIN}/jacket-print/{self.token(p, '')}/{p}.png"
                for p in FILES if p not in ("back", "label_inside")}

    def read(self, token, placement):
        if placement not in FILES or not re.fullmatch(r"[0-9a-f]{64}", token):
            return None
        try:
            return self._path(token, placement).read_bytes()
        except OSError:
            return None

    def md5(self, url, placement):
        match = ROUTE.fullmatch(url.removeprefix(PRINT_ORIGIN))
        data = self.read(match[1], placement) if match and match[2] == placement else None
        if data is None:
            hold("Jacket print file is missing.")
        return hashlib.md5(data, usedforsecurity=False).hexdigest()


def is_named(lines):
    return bool(lines[0].get("name"))


def unnamed(quote):
    """The same jacket without lettering, for stock and cost checks."""
    return {**quote, "lines": [{**line, "name": "", "preview_id": ""} for line in quote["lines"]]}


def named_items(quote, catalog, art):
    # Same garment, so the standard product still proves size and stock.
    approved_jacket_items(unnamed(quote), catalog)
    if art is None:
        hold("Jacket print files are not available.")
    line, = quote["lines"]
    return [{"variant_id": VARIANTS[line["size"]][0], "quantity": line["quantity"],
             "files": art.order_files(line["name"]), "options": OPTIONS}]


def is_named_item(item):
    return "files" in item


def files_pending(order):
    """Printful downloads files after creating a draft. Wait, don't reject."""
    return any(f.get("status") == "waiting" for item in order.get("items", [])
               for f in item.get("files", []) if f.get("type") != "preview")


def named_item_matches(actual, expected, art, check_stock):
    """Require every panel Printful holds to be byte-for-byte the one we made."""
    try:
        files = {f["type"]: f for f in actual["files"] if f["type"] != "preview"}
        wanted = {f["type"]: f["url"] for f in expected["files"]}
        if (len([f for f in actual["files"] if f["type"] != "preview"]) != len(files)
                or set(files) != set(wanted) or actual.get("sync_variant_id")
                or actual["variant_id"] != expected["variant_id"]
                or actual["quantity"] != expected["quantity"]):
            return False
        for placement, url in wanted.items():
            f = files[placement]
            if (f["status"] != "ok" or (f["width"], f["height"]) != size_of(placement)
                    or abs(f["dpi"] - DPI) > .5
                    or not hmac.compare_digest(f["hash"].lower(), art.md5(url, placement))):
                return False
        options = {o["id"]: o["value"] for o in actual["options"]}
        if options.pop("stitch_color", None) != "black" or options not in ({}, {"license_type": []}):
            return False
        return not check_stock or (actual["out_of_stock"] is False and actual["discontinued"] is False)
    except (KeyError, TypeError, ValueError, AttributeError, ProductionHold):
        return False
