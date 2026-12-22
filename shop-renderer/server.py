"""Printful mockup-only API. No payment, order or fulfillment endpoints."""
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import threading
import time
import unicodedata
from collections import deque
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from PIL import Image, ImageDraw, ImageFont

LOG = logging.getLogger("gunicorn.error")

SIZES = ("XS", "S", "M", "L", "XL", "2XL", "3XL")
TEMPLATE_ID = 112524645
# Verified against the public Printful catalog product 390, 2026-12-22.
# Always intersect with the authenticated template variants before use.
BOMBER_PRODUCT_ID = 390
BOMBER_VARIANTS = {"XS":10877, "S":10878, "M":10879, "L":10880,
                   "XL":10881, "2XL":10882, "3XL":10883}
ROOT = Path(__file__).resolve().parent
ORIGINS = {"https://steelcrownhistoricalfencing.com", "https://www.steelcrownhistoricalfencing.com"}
POLL_INTERVAL = 12
JOB_TTL = 1800
MAX_JOBS = 30
MAX_BYTES = 24 * 1024 * 1024

class ApiError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)

def normalized_name(value):
    if not isinstance(value, str) or len(value) > 80:
        raise ApiError(400, "Enter up to 18 letters.")
    value = " ".join(unicodedata.normalize("NFC", value).upper().split())
    if len(value) > 18 or (value and (not value[0].isalpha() or any(
        not (c.isalpha() or unicodedata.category(c).startswith("M") or c in " .'-’") for c in value
    ))):
        raise ApiError(400, "Use up to 18 letters, spaces, hyphens or apostrophes.")
    return value

def safe_asset(path):
    p = (ROOT / path).resolve()
    if ROOT not in p.parents or not p.is_file():
        raise ValueError("Artwork asset unavailable")
    return p

def config():
    try:
        m = json.loads((ROOT / "artwork" / "manifest.json").read_text())
        if m.get("reviewed") is not True or m.get("template_id") != TEMPLATE_ID:
            return None
        safe_asset(m["font"])
        for spec in m["sizes"].values():
            for f in spec["panels"].values():
                safe_asset(f)
            if "back" not in spec["panels"] or len(spec["name_box"]) != 4:
                return None
        return m
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None

def printful(method, path, body=None):
    token = os.environ.get("PRINTFUL_TOKEN", "")
    store = os.environ.get("PRINTFUL_STORE_ID", "")
    if not token or not store.isdigit():
        raise ApiError(503, "Printful rendering is not connected yet.")
    headers = {"Authorization": "Bearer " + token,
               "Content-Type": "application/json", "Accept": "application/json"}
    # Account-level templates are not scoped to an individual store.
    if path.startswith("/products/"):
        # The catalog is public and does not need credentials or a store.
        headers.pop("Authorization")
    elif not path.startswith("/product-templates/"):
        headers["X-PF-Store-Id"] = store
    operation = "/".join(path.split("?", 1)[0].split("/")[:3])
    # Log only fixed endpoint categories and codes, never response bodies,
    # token values, task keys, names, URLs or artwork.
    if operation.startswith("/product-templates/"):
        operation = "/product-templates/{id}"
    elif operation.startswith("/products/"):
        operation = "/products/{id}"
    req = Request("https://api.printful.com" + path,
                  data=json.dumps(body).encode() if body is not None else None,
                  headers=headers, method=method)
    try:
        with urlopen(req, timeout=25) as res:
            payload = json.loads(res.read(4 * 1024 * 1024))
        if payload.get("code") != 200:
            LOG.warning("Printful %s %s returned an unexpected response code", method, operation)
            raise ApiError(502, "Printful did not accept the rendering request.")
        LOG.info("Printful %s %s accepted", method, operation)
        return payload["result"]
    except HTTPError as e:
        # Classify the upstream error without recording its raw text.
        reason = "unclassified"
        try:
            err = e.read(8192).decode("utf-8", errors="replace").lower()
            for pattern, label in (
                ("scope", "scope"), ("permission", "permission"),
                ("store", "store"), ("technique", "technique"),
                ("option", "option"), ("template", "template"),
                ("variant", "variant"), ("unauthorized", "authorization"),
            ):
                if pattern in err:
                    reason = label
                    break
        except OSError:
            pass
        LOG.warning("Printful %s %s HTTP %d (%s)", method, operation, e.code, reason)
        if e.code == 429:
            raise ApiError(429, "Printful is busy. Please try again in a minute.")
        raise ApiError(502, "Printful could not complete this preview. Please try again later.") from None
    except (URLError, TimeoutError, ValueError, KeyError, OSError) as e:
        LOG.warning("Printful %s %s failed (%s)", method, operation, type(e).__name__)
        raise ApiError(502, "Could not reach Printful. Please try again later.") from None

def image_url(value):
    if not isinstance(value, str) or len(value) > 4096:
        return False
    u = urlsplit(value)
    return u.scheme == "https" and bool(u.hostname) and (
        u.hostname == "printful.com" or u.hostname.endswith(".printful.com")
        or u.hostname == "printfulcdn.com" or u.hostname.endswith(".printfulcdn.com")
        or u.hostname.endswith(".amazonaws.com") or u.hostname.endswith(".cloudfront.net")
    ) and not u.username and not u.password

def review_authorized(environ):
    """Temporary private engineering review, disabled without a configured hash."""
    expected = os.environ.get("ARTWORK_REVIEW_SHA256", "")
    auth = environ.get("HTTP_AUTHORIZATION", "")
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or not auth.startswith("Bearer ") or len(auth) > 256:
        return False
    digest = hashlib.sha256(auth[7:].encode()).hexdigest()
    return hmac.compare_digest(digest, expected)

def panel_refs(result, variant):
    refs = {}
    for panel in result.get("printfiles") or []:
        placement, url = panel.get("placement"), panel.get("url")
        if (variant in (panel.get("variant_ids") or []) and isinstance(placement,str)
            and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", placement) and image_url(url)):
            if placement in refs:
                raise ApiError(409, "Duplicate Printful panel placement")
            refs[placement] = url
    return refs

def mockup_images(result, variant):
    images, seen = [], set()
    for m in result.get("mockups") or []:
        if m.get("variant_ids") and variant not in m["variant_ids"]:
            continue
        choices = [(m.get("mockup_url"), m.get("display_name") or m.get("placement"))]
        choices.extend((x.get("url"), x.get("title") or x.get("option")) for x in m.get("extra") or [])
        for url, label in choices:
            if image_url(url) and url not in seen:
                images.append({"url": url, "label": str(label or "Jacket")[:80]})
                seen.add(url)
    return images[:12]

def compose_panels(manifest, size, name, expected):
    """Use reviewed ORIGINAL full print panels only, never mockup photos."""
    spec = manifest["sizes"].get(size)
    if not spec or set(spec["panels"]) != set(expected):
        raise ApiError(409, "Artwork for this size is not approved yet.")
    result = {}
    for placement, asset in spec["panels"].items():
        with Image.open(safe_asset(asset)) as source:
            im = source.convert("RGB")
        if im.size != expected[placement]:
            raise ApiError(409, "Print panel dimensions do not match Printful.")
        if placement == "back" and name:
            box = spec["name_box"]
            x, y, w, h = map(int, box)
            if min(x, y) < 0 or min(w, h) < 1 or x+w > im.width or y+h > im.height:
                raise ApiError(409, "Name placement has not been approved.")
            draw = ImageDraw.Draw(im)
            font = None
            for point in range(min(h*2, 2500), 7, -max(1, h//80)):
                f = ImageFont.truetype(str(safe_asset(manifest["font"])), point)
                bounds = draw.textbbox((0, 0), name, font=f)
                if bounds[2]-bounds[0] <= w and bounds[3]-bounds[1] <= h:
                    font = f
                    break
            if font is None:
                raise ApiError(400, "This name does not fit the approved print area.")
            draw.text((x+(w-bounds[2]+bounds[0])/2-bounds[0],
                       y+(h-bounds[3]+bounds[1])/2-bounds[1]), name,
                      font=font, fill=manifest["name_color"])
        # Printful can generate 2000px mockups from smaller artwork copies.
        im.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        result[placement] = buf.getvalue()
    if sum(map(len, result.values())) > MAX_BYTES:
        raise ApiError(413, "Print artwork is too large for the preview service.")
    return result

class Renderer:
    def __init__(self, remote=printful, clock=time.monotonic):
        self.remote, self.clock = remote, clock
        self.lock = threading.RLock()
        self.jobs = {}
        self.by_design = {}
        self.starts = deque()
        self.metadata = None
        self.metadata_time = 0
        self.cooldown = 0

    def clean(self):
        now = self.clock()
        for k in list(self.jobs):
            if now - self.jobs[k]["created"] > JOB_TTL:
                job = self.jobs.pop(k)
                self.by_design.pop(job["design"], None)
        while self.starts and now - self.starts[0] >= 60:
            self.starts.popleft()

    def catalog(self):
        if self.metadata and self.clock() - self.metadata_time < 3600:
            return self.metadata
        t = self.remote("GET", f"/product-templates/{TEMPLATE_ID}")
        pid = int(t["product_id"])
        allowed = set(t["available_variant_ids"])
        if pid != BOMBER_PRODUCT_ID:
            raise ApiError(409, "The saved template does not match the verified bomber jacket.")
        variants = {size: variant for size, variant in BOMBER_VARIANTS.items() if variant in allowed}
        if not variants:
            raise ApiError(409, "No compatible jacket sizes found in the Printful template.")
        techniques = {p.get("technique_key") for p in t.get("placements", [])}
        technique = next((x for x in ("CUT-SEW", "SUBLIMATION") if x in techniques), "CUT-SEW")
        try:
            prints = self.remote("GET", f"/mockup-generator/printfiles/{pid}?technique={technique}")
        except ApiError:
            # A saved template supplies its artwork and needs no panel spec
            # to request default mockups. Personalized previews still need it.
            if config():
                raise
            prints = {}
        LOG.info("Printful verified bomber template with %d available sizes", len(variants))
        self.metadata = (pid, variants, prints, t)
        self.metadata_time = self.clock()
        return self.metadata

    def available(self):
        return bool(os.environ.get("PRINTFUL_TOKEN")) and os.environ.get("PRINTFUL_STORE_ID","").isdigit()

    def start(self, size, name):
        if size not in SIZES:
            raise ApiError(400, "Choose a jacket size.")
        name = normalized_name(name)
        manifest = config()
        if name and (not manifest or size not in manifest["sizes"]):
            raise ApiError(409, "Personalized printing artwork is not configured yet. You can request the original Printful mockup without a name.")
        with self.lock:
            self.clean()
            design = (size, name)
            if design in self.by_design:
                job = self.jobs[self.by_design[design]]
                if job["status"] != "failed":
                    return self.public(job)
                self.by_design.pop(design)
            if self.clock() < self.cooldown or len(self.starts) >= 2 or len(self.jobs) >= MAX_JOBS or sum(sum(map(len, j["art"].values())) for j in self.jobs.values()) > MAX_BYTES*2:
                raise ApiError(429, "The preview generator is busy. Please try again in a minute.")
            self.starts.append(self.clock())
            pid, variants, prints, t = self.catalog()
            if size not in variants:
                raise ApiError(409, "This size is not available on the Printful template.")
            variant = variants[size]
            key = secrets.token_urlsafe(24)
            job = {"id": key, "design": design, "variant": variant, "created": self.clock(),
                   "last_poll": self.clock(), "status": "pending", "art": {}, "images": []}
            payload = {"variant_ids": [variant], "format": "jpg", "width": 2000}
            groups = [g for g in prints.get("option_groups", []) if isinstance(g,str)
                      and any(w in g.lower() for w in ("model", "flat", "basic", "lifestyle", "men's", "women's"))]
            if groups:
                payload["option_groups"] = groups[:3]
            options = [o for o in prints.get("options", []) if isinstance(o,str)
                       and any(w in o.lower() for w in ("front","back","angle"))]
            if options:
                payload["options"] = options[:4]
            if manifest and size in manifest["sizes"]:
                public_base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
                if not public_base.startswith("https://"):
                    raise ApiError(503, "Print artwork hosting is not configured yet.")
                mappings = next((v["placements"] for v in prints["variant_printfiles"] if v["variant_id"] == variant), None)
                if not mappings:
                    raise ApiError(409, "Missing Printful print panel specification.")
                dimensions = {p["printfile_id"]: (p["width"],p["height"]) for p in prints["printfiles"]}
                expected = {k: dimensions[i] for k,i in mappings.items()}
                job["art"] = compose_panels(manifest,size,name,expected)
                payload["files"] = [{"placement": p, "image_url": f"{public_base}/art/{key}/{p}.png",
                                     "position":{"area_width":expected[p][0],"area_height":expected[p][1],
                                                 "width":expected[p][0],"height":expected[p][1],"left":0,"top":0}}
                                    for p in job["art"]]
                # Copy only specifically approved product options for this artwork.
                payload["product_options"] = manifest.get("product_options", {})
            else:
                payload["product_template_id"] = TEMPLATE_ID
            self.jobs[key] = job
            self.by_design[design] = key
        # Do not hold the lock while Printful downloads artwork from our service.
        try:
            result = self.remote("POST", f"/mockup-generator/create-task/{pid}", payload)
            if not result.get("task_key"):
                raise ApiError(502, "Printful did not create a preview task.")
            with self.lock:
                job["task_key"] = result["task_key"]
                job["last_poll"] = self.clock()
                return self.public(job)
        except ApiError as e:
            with self.lock:
                job["status"] = "failed"
                job["art"] = {}
                if e.code == 429:
                    self.cooldown = self.clock()+60
            raise

    def public(self, job):
        return {"id": job["id"], "status": job["status"], "size":job["design"][0],
                "personalized": bool(job["design"][1]), "images": job["images"],
                "poll_after_seconds": POLL_INTERVAL}

    def status(self, key):
        with self.lock:
            self.clean()
            job = self.jobs.get(key)
            if not job:
                raise ApiError(404, "Preview expired. Generate a new one.")
            if job["status"] != "pending" or not job.get("task_key") or self.clock()-job["last_poll"] < POLL_INTERVAL:
                return self.public(job)
            job["last_poll"] = self.clock()
        try:
            result = self.remote("GET", "/mockup-generator/task?" + urlencode({"task_key": job["task_key"]}))
        except ApiError as e:
            if e.code == 429:
                with self.lock:
                    job["last_poll"] = self.clock() + 60
                    self.cooldown = self.clock()+60
                return self.public(job)
            raise
        with self.lock:
            status = result.get("status")
            if status == "completed":
                job["images"] = mockup_images(result, job["variant"])
                if not job["design"][1] and os.environ.get("ARTWORK_REVIEW_SHA256"):
                    job["panel_refs"] = panel_refs(result, job["variant"])
                LOG.info("Printful completed task: %d usable images, %d returned printfiles",
                         len(job["images"]), len(result.get("printfiles") or []))
                job["status"] = "completed" if job["images"] else "failed"
                job["art"] = {}
            elif status in ("failed","error"):
                job["status"] = "failed"
                job["art"] = {}
            return self.public(job)

    def review(self, key):
        with self.lock:
            self.clean()
            job = self.jobs.get(key)
            if not job or job["status"] != "completed" or job["design"][1]:
                raise ApiError(404, "Review not available")
            _, _, prints, template = self.catalog()
            return {"variant":job["variant"], "size":job["design"][0],
                    "panels":job.get("panel_refs", {}), "print_spec":prints,
                    "template_updated_at":template.get("updated_at"),
                    "template_placements":template.get("placements"),
                    "option_data":template.get("option_data"),
                    "placement_option_data":template.get("placement_option_data")}

    def artwork(self, key, placement):
        with self.lock:
            self.clean()
            return self.jobs.get(key,{}).get("art",{}).get(placement)

def application_factory(renderer=None):
    renderer = renderer or Renderer()
    def application(environ, start_response):
        origin = environ.get("HTTP_ORIGIN")
        method = environ["REQUEST_METHOD"]
        path = environ.get("PATH_INFO","")
        headers = [("Cache-Control", "no-store"), ("X-Content-Type-Options","nosniff"),
                   ("Referrer-Policy","no-referrer")]
        if origin in ORIGINS:
            headers += [("Access-Control-Allow-Origin",origin), ("Vary","Origin"),
                        ("Access-Control-Allow-Methods","GET, POST, OPTIONS"),
                        ("Access-Control-Allow-Headers","Content-Type")]
        def send(code, data, content="application/json"):
            body = data if isinstance(data,bytes) else json.dumps(data).encode()
            phrases = {200:"OK",202:"Accepted",204:"No Content",400:"Bad Request",403:"Forbidden",
                       404:"Not Found",409:"Conflict",413:"Payload Too Large",429:"Too Many Requests",
                       502:"Bad Gateway",503:"Service Unavailable"}
            start_response(f"{code} {phrases[code]}",headers+[("Content-Type",content),("Content-Length",str(len(body)))])
            return [body]
        try:
            if method == "GET" and path == "/healthz":
                return send(200,{"status":"ok"})
            if method == "GET" and path == "/api/config":
                manifest = config()
                return send(200,{"connected":renderer.available(),
                                 "personalized_sizes":list(manifest["sizes"]) if manifest else [],
                                 "mode":"preview_only"})
            if method == "OPTIONS" and path.startswith("/api/"):
                return send(204,b"") if origin in ORIGINS else send(403,{"error":"Origin not allowed"})
            if method == "POST" and path == "/api/previews":
                if origin not in ORIGINS:
                    return send(403,{"error":"Origin not allowed"})
                if not renderer.available():
                    return send(503,{"error":"Printful rendering is not connected yet."})
                length = int(environ.get("CONTENT_LENGTH") or 0)
                if length < 1 or length > 1024 or "application/json" not in environ.get("CONTENT_TYPE",""):
                    return send(400,{"error":"Invalid preview request"})
                data = json.loads(environ["wsgi.input"].read(length))
                if not isinstance(data,dict) or set(data) - {"size","name"}:
                    return send(400,{"error":"Invalid preview request"})
                return send(202,renderer.start(data.get("size"),data.get("name","")))
            match = re.fullmatch(r"/api/previews/([A-Za-z0-9_-]{32})",path)
            if method == "GET" and match:
                return send(200,renderer.status(match[1]))
            match = re.fullmatch(r"/internal/review/([A-Za-z0-9_-]{32})",path)
            if method == "GET" and match and review_authorized(environ):
                return send(200,renderer.review(match[1]))
            match = re.fullmatch(r"/art/([A-Za-z0-9_-]{32})/([a-zA-Z0-9_-]+)\.png",path)
            if method == "GET" and match:
                content = renderer.artwork(match[1], match[2])
                if content:
                    return send(200,content,"image/png")
            return send(404,{"error":"Not found"})
        except ApiError as e:
            return send(e.code,{"error":e.message})
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            return send(400,{"error":"Invalid request or incomplete jacket configuration."})
    return application

app = application_factory()
