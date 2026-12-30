"""Printful preview and Stripe test-only API. No live payment or fulfillment."""
import io
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError

from PIL import Image
from checkout import Checkout, CheckoutError
from shipping import ShippingQuotes
from shipping_checkout import update_quote
from owner_review import OwnerReview, PATH as OWNER_PATH, ARTWORK_PATH, FRONT_ARTWORK_PATH, LIVE_READINESS_PATH
from artwork_store import ArtworkStore
from jacket_proof_store import ProofStore
from production_art import build_back_candidate, SOURCE_SHA256, SOURCE_SIZE, CANVAS_SIZE, DPI
from production_runtime import ProductionRuntime
from named_jacket import ROUTE as PRINT_ROUTE
from jacket_draft import JacketDraft, PATH as JACKET_DRAFT_PATH
from storefront import ORIGIN as SHOP_ORIGIN, SHOP
from membership import PATHS as MEMBERSHIP_PATHS, Membership
from public_shop import CATALOG_PATH, CHECKOUT_PATH, STATUS_PATH, PublicShop

LOG = logging.getLogger("gunicorn.error")
LIVE_RUNTIME = ProductionRuntime()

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
MAX_JOBS = 300
# Printful renders two mockups a minute for this account. Others wait in line.
RENDERS_PER_MINUTE = 2
# Counted from when Printful got the request. Asking early costs another minute.
RENDER_WINDOW = 62
MAX_WAITING = 30
# A customer who closed the page stops polling and loses their place.
# Browsers slow background tabs to about one request a minute.
ABANDONED = 90
ARTWORK_WAIT = 20
PANEL_LIMIT = 4 * 1024 * 1024
TEMPLATE_REVISION = 1797969863
PANEL_PLACEMENTS = {"front", "back", "sleeve_right", "sleeve_left", "details"}
FONT = ROOT / "fonts" / "OpenSans-Bold.woff2"
SEED_TTL = 900

def personalized_sizes():
    allowed = os.environ.get("PERSONALIZATION_TEST_SIZES", "").split(",")
    if not FONT.is_file():
        return []
    return [size for size in SIZES if size in allowed]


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

def printful(method, path, body=None):
    # Sandbox transport is incapable of creating, updating or confirming
    # Printful orders, even if the configured credential gains that scope.
    if path.startswith("/orders") and (method, path) != ("POST", "/orders/estimate-costs"):
        raise ApiError(403, "Printful order writes are disabled in sandbox.")
    if path.startswith("/files") and (method != "GET" or not re.fullmatch(r"/files/[1-9][0-9]{0,14}", path)):
        raise ApiError(403, "Only original artwork reads are enabled in sandbox.")
    # A dedicated store-scoped credential can grant the order-estimation
    # permission without broadening the original preview credential. It is
    # used exclusively for the exact read-only cost-estimation request.
    estimate = (method, path) == ("POST", "/orders/estimate-costs")
    token = (os.environ.get("PRINTFUL_ESTIMATE_TOKEN", "") if estimate else "") or os.environ.get("PRINTFUL_TOKEN", "")
    store = os.environ.get("PRINTFUL_STORE_ID", "")
    if not token or not store.isdigit():
        raise ApiError(503, "Printful rendering is not connected yet.")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    # Account-level templates are not scoped to an individual store.
    # The public catalog needs neither credentials nor a store header.
    if not path.startswith(("/products/", "/product-templates/")):
        headers["X-PF-Store-Id"] = store
    operation = "/".join(path.split("?", 1)[0].split("/")[:3])
    # Log only fixed endpoint categories and codes, never response bodies,
    # token values, task keys, names, URLs or artwork.
    if operation.startswith("/product-templates/"):
        operation = "/product-templates/{id}"
    elif operation.startswith("/products/"):
        operation = "/products/{id}"
    elif operation.startswith("/files/"):
        operation = "/files/{id}"
    req = Request("https://api.printful.com" + path,
                  data=json.dumps(body).encode() if body is not None else None,
                  headers=headers, method=method)
    if not path.startswith("/products/"):
        # Never forward the credential to a redirect target.
        req.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urlopen(req, timeout=8 if estimate or path == "/shipping/rates" else 25) as res:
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

def panel_url(url):
    if not image_url(url):
        return False
    host = urlsplit(url).hostname
    # Exact Printful-controlled storage observed in the authenticated response.
    return host == "printful-upload.s3-accelerate.amazonaws.com" or host.endswith(".printful.com") or host.endswith(".printfulcdn.com")

class PanelRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not panel_url(newurl):
            raise ApiError(502, "Unexpected artwork download location.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def download_panel(url):
    if not panel_url(url):
        raise ApiError(502, "Unexpected artwork download location.")
    try:
        with build_opener(PanelRedirect()).open(Request(url), timeout=20) as response:
            data = response.read(PANEL_LIMIT + 1)
        if len(data) > PANEL_LIMIT:
            raise ApiError(413, "Preview artwork is too large.")
        return data
    except (URLError, TimeoutError, OSError):
        raise ApiError(502, "Could not retrieve the saved jacket artwork. Try again.") from None

def mockup_images(result, variant):
    images, seen = [], set()
    for m in result.get("mockups") or []:
        if m.get("variant_ids") and variant not in m["variant_ids"]:
            continue
        choices = [(m.get("mockup_url"), m.get("display_name") or m.get("placement"))]
        choices.extend((x.get("url"), " · ".join(str(v) for v in
                        (x.get("option_group"),x.get("title") or x.get("option")) if v))
                       for x in m.get("extra") or [])
        for url, label in choices:
            if image_url(url) and url not in seen:
                images.append({"url": url, "label": str(label or "Jacket")[:80]})
                seen.add(url)
    return images[:12]

PREVIEW_GROUPS = ("Flat","Ghost","Men's 2","Women's")

class Renderer:
    def __init__(self, remote=printful, clock=time.monotonic, downloader=download_panel, candidate_composer=build_back_candidate, artwork_store=None, panels=None):
        self.remote, self.clock = remote, clock
        self.downloader = downloader
        self.candidate_composer = candidate_composer
        self.artwork_store = artwork_store or ArtworkStore()
        self.panels = panels or (lambda: None)
        self.source_lock = threading.Lock()
        self.source_cache = None
        self.lock = threading.RLock()
        self.jobs = {}
        self.by_design = {}
        self.starts = []
        self.rendered = {}
        self.metadata = None
        self.metadata_time = 0
        self.cooldown = 0

    def clean(self):
        now = self.clock()
        for k in list(self.jobs):
            if now-self.jobs[k]["created"]>JOB_TTL:
                job=self.jobs.pop(k)
                if self.by_design.get(job["design"])==k:
                    self.by_design.pop(job["design"],None)
        for name,(at,_) in list(self.rendered.items()):
            if now-at>JOB_TTL:
                self.rendered.pop(name)
        self.starts = [slot for slot in self.starts if now-slot["at"]<RENDER_WINDOW]

    def catalog(self):
        if self.metadata and self.clock()-self.metadata_time < 60:
            return self.metadata
        t=self.remote("GET", f"/product-templates/{TEMPLATE_ID}")
        pid=int(t["product_id"])
        allowed=set(t["available_variant_ids"])
        if pid!=BOMBER_PRODUCT_ID:
            raise ApiError(409,"The saved template does not match the verified bomber jacket.")
        variants={size:v for size,v in BOMBER_VARIANTS.items() if v in allowed}
        if not variants:
            raise ApiError(409,"No compatible jacket sizes found in the Printful template.")
        try:
            prints=self.remote("GET",f"/mockup-generator/printfiles/{pid}?technique=CUT-SEW")
        except ApiError:
            prints={}
        self.metadata=(pid,variants,prints,t)
        self.metadata_time=self.clock()
        return self.metadata

    def review_template(self):
        """Fresh read of the exact owner-reviewed, unnamed jacket template."""
        template = self.remote("GET", f"/product-templates/{TEMPLATE_ID}")
        if (template.get("id") != TEMPLATE_ID or template.get("product_id") != BOMBER_PRODUCT_ID
                or template.get("updated_at") != TEMPLATE_REVISION
                or not isinstance(template.get("available_variant_ids"), list)):
            raise ApiError(409, "The saved jacket template needs a new artwork review.")
        allowed = set(template["available_variant_ids"])
        return TEMPLATE_ID, {size: variant for size, variant in BOMBER_VARIANTS.items() if variant in allowed}

    def available(self):
        return bool(os.environ.get("PRINTFUL_TOKEN")) and os.environ.get("PRINTFUL_STORE_ID","").isdigit()

    def reserve(self):
        self.clean()
        if self.clock()<self.cooldown or len(self.starts)>=RENDERS_PER_MINUTE:
            return None
        slot = {"at":self.clock()}
        self.starts.append(slot)
        return slot

    def expected(self, variant, prints):
        maps=next((v["placements"] for v in prints.get("variant_printfiles",[]) if v["variant_id"]==variant),None)
        dimensions={p["printfile_id"]:(p["width"],p["height"]) for p in prints.get("printfiles",[])}
        if not maps or not PANEL_PLACEMENTS.issubset(maps):
            raise ApiError(409,"Printful's panel specification is unavailable.")
        expected={k:dimensions[i] for k,i in maps.items()}
        if expected["back"]!=(4650,5400):
            raise ApiError(409,"The back print specification has changed.")
        return expected

    def original_back_candidate(self, job):
        """Optional original-file proof for a mockup, never for fulfillment."""
        file_id = os.environ.get("PRINTFUL_BACK_SOURCE_FILE_ID", "")
        if not self.source_lock.acquire(timeout=ARTWORK_WAIT):
            return None
        try:
            prints = job["prints"]
            maps = next(v["placements"] for v in prints["variant_printfiles"]
                        if v["variant_id"] == job["variant"])
            spec = next(p for p in prints["printfiles"] if p["printfile_id"] == maps["back"])
            if (spec["width"], spec["height"]) != CANVAS_SIZE or spec.get("dpi") != DPI:
                raise ApiError(409, "Original-art proof specification changed.")
            now = self.clock()
            data = self.artwork_store.read()
            cached = self.source_cache
            if data is not None:
                LOG.info("Verified private artwork source available")
            elif not re.fullmatch(r"[1-9][0-9]{0,14}", file_id):
                return None
            elif cached and cached[0] == file_id and now-cached[1] < SEED_TTL:
                data = cached[2]
            else:
                self.source_cache = None
                info = self.remote("GET", "/files/"+file_id)
                checks = {
                    "id": str(info.get("id")) == file_id,
                    "dimensions": (info.get("width"), info.get("height")) == SOURCE_SIZE,
                    "mime": info.get("mime_type") == "image/png",
                    "status": info.get("status") == "ok",
                    "temporary": not info.get("is_temporary"),
                }
                if not all(checks.values()):
                    LOG.info("Original artwork metadata check failed: %s",
                             ",".join(k for k,v in checks.items() if not v))
                    raise ApiError(409, "Original source metadata is not verified.")
                # Printful may expose only a preview URL for a native upload.
                # Try only authenticated, allowlisted URLs; whatever the label,
                # exact pinned bytes are mandatory. Never enlarge a thumbnail.
                data = None
                candidates = list(dict.fromkeys(u for u in (info.get("url"),info.get("preview_url")) if panel_url(u)))
                if not candidates:
                    LOG.info("Original artwork metadata has no approved download URL")
                for url in candidates:
                    try:
                        attempt = self.downloader(url)
                    except ApiError:
                        continue
                    if isinstance(attempt,bytes) and 0<len(attempt)<=PANEL_LIMIT and hashlib.sha256(attempt).hexdigest()==SOURCE_SHA256:
                        data = attempt
                        break
                if data is None:
                    LOG.info("Original artwork download did not match the pinned source")
                    raise ApiError(409, "Original source digest is not verified.")
                self.source_cache = (file_id, now, data)
            candidate = self.candidate_composer(data, job["design"][1])
            if not isinstance(candidate, bytes) or not 0<len(candidate)<=PANEL_LIMIT:
                raise ApiError(409, "Original-art proof exceeds preview limits.")
            LOG.info("Verified original artwork candidate rendered for sandbox mockup")
            return candidate
        except (ApiError, CheckoutError, KeyError, StopIteration, TypeError, ValueError, OSError):
            # No exception text, signed URLs, names or image bytes in logs.
            LOG.info("Original artwork candidate unavailable; preview refused")
            return None
        finally:
            self.source_lock.release()

    def start(self,size,name):
        if size not in SIZES:
            raise ApiError(400,"Choose a jacket size.")
        name=normalized_name(name)
        if name and size not in personalized_sizes():
            raise ApiError(409,"Personalized artwork is not enabled for this size yet. You can request the original Printful mockup without a name.")
        with self.lock:
            self.clean()
            design=(size,name)
            if design in self.by_design:
                job=self.jobs[self.by_design[design]]
                if job["status"]!="failed":
                    job["seen"]=self.clock()
                    return self.public(job)
                self.by_design.pop(design)
            if len(self.jobs)>=MAX_JOBS or len(self.waiting())>=MAX_WAITING:
                raise ApiError(429,"Many people are creating previews right now. Please try again in a few minutes.")
            pid,variants,prints,t=self.catalog()
            if size not in variants:
                raise ApiError(409,"This size is not available on the Printful template.")
            self.expected(variants[size],prints)
            key=secrets.token_urlsafe(24)
            job={"id":key,"design":design,"variant":variants[size],"created":self.clock(),"seen":self.clock(),
                 "last_poll":self.clock(),"status":"pending","stage":"waiting","art":{},"images":[],"prints":prints}
            self.jobs[key]=job
            self.by_design[design]=key
        return self.submit(job)

    def waiting(self):
        """Jobs in line, oldest first, skipping customers who left the page."""
        now=self.clock()
        return [j for j in self.jobs.values() if j["stage"]=="waiting" and now-j["seen"]<=ABANDONED]

    def complete(self,job,images):
        job.update(images=images,status="completed",stage="completed",art={},created=self.clock())

    def fail(self,job):
        job.update(status="failed",stage="failed",art={})

    def submit(self,job):
        with self.lock:
            if job["stage"]!="waiting":
                return self.public(job)
            self.clean()
            done=self.rendered.get(job["design"][1])
            if done:
                # Printful's photos are the same for every size, so choosing
                # another size with the same name needs no new render.
                self.complete(job,done[1])
                return self.public(job)
            if any(j["stage"] in ("submitting","rendering") and j["design"][1]==job["design"][1] for j in self.jobs.values()):
                return self.public(job)
            slot=self.reserve() if self.waiting()[:1]==[job] else None
            if slot is None:
                return self.public(job)
            job["stage"]="submitting"
        try:
            prints=job["prints"]
            expected=self.expected(job["variant"],prints)
            base=os.environ.get("PUBLIC_BASE_URL","").rstrip("/")
            urls=self.panels()
            back=self.original_back_candidate(job)
            if base!="https://steel-crown-printful-preview.onrender.com" or not urls or back is None:
                raise ApiError(503,"The jacket artwork is not available. Please try again.")
            with self.lock:
                job["art"]={"back":back}
            urls={**urls,"back":f"{base}/art/{job['id']}/back.png"}
            payload={"variant_ids":[job["variant"]],"format":"jpg","width":2000,
                     "product_options":{"stitch_color":"black"},"files":[]}
            groups=[g for g in PREVIEW_GROUPS if g in prints.get("option_groups",[])]
            options=[o for o in ("Front","Back") if o in prints.get("options",[])]
            if groups:payload["option_groups"]=groups
            if options:payload["options"]=options
            for placement in sorted(PANEL_PLACEMENTS):
                w,h=expected[placement]
                payload["files"].append({"placement":placement,"image_url":urls[placement],
                    "position":{"area_width":w,"area_height":h,"width":w,"height":h,"left":0,"top":0}})
            result=self.remote("POST",f"/mockup-generator/create-task/{BOMBER_PRODUCT_ID}",payload)
            if not result.get("task_key"):
                raise ApiError(502,"Printful did not create a preview task.")
            with self.lock:
                slot["at"]=self.clock()
                job.update(task_key=result["task_key"],stage="rendering",last_poll=self.clock())
                return self.public(job)
        except ApiError as e:
            with self.lock:
                if e.code==429:
                    self.cooldown=self.clock()+60
                    job.update(stage="waiting",art={})
                    return self.public(job)
                self.fail(job)
            raise
        except Exception:
            with self.lock:
                self.fail(job)
            raise ApiError(502,"Unable to prepare the jacket preview.") from None

    def public(self,job):
        line=self.waiting()
        return {"id":job["id"],"status":job["status"],"size":job["design"][0],
                "personalized":bool(job["design"][1]),"images":job["images"],
                "poll_after_seconds":POLL_INTERVAL,
                "phase":"waiting" if job["stage"]=="waiting" else "rendering",
                "place_in_line":line.index(job)+1 if job in line else 0}

    def status(self,key):
        with self.lock:
            self.clean()
            job=self.jobs.get(key)
            if not job:
                raise ApiError(404,"Preview expired. Generate a new one.")
            job["seen"]=self.clock()
            if job["stage"]=="rendering":
                if self.clock()-job["last_poll"]<POLL_INTERVAL:
                    return self.public(job)
                job["last_poll"]=self.clock()
                task_key=job["task_key"]
            elif job["stage"]!="waiting":
                return self.public(job)
        if job["stage"]=="waiting":
            return self.submit(job)
        try:
            result=self.remote("GET","/mockup-generator/task?"+urlencode({"task_key":task_key}))
        except ApiError as e:
            if e.code==429:
                with self.lock:
                    job["last_poll"]=self.clock()+60
                    self.cooldown=self.clock()+60
                    return self.public(job)
            raise
        with self.lock:
            if job["stage"]!="rendering":
                return self.public(job)
            if result.get("status")=="completed":
                images=mockup_images(result,job["variant"])
                LOG.info("Printful completed jacket preview with %d usable images",len(images))
                if images:
                    self.rendered[job["design"][1]]=(self.clock(),images)
                    self.complete(job,images)
                else:
                    self.fail(job)
            elif result.get("status") in ("failed","error"):
                self.fail(job)
            return self.public(job)

    def artwork(self,key,placement):
        with self.lock:
            self.clean()
            return self.jobs.get(key,{}).get("art",{}).get(placement)

    def preview_design(self,key):
        """The (size, name) a customer actually previewed, or None if expired."""
        with self.lock:
            self.clean()
            job = self.jobs.get(key, {})
            if job.get("status") == "completed":
                return job["design"]
            return None

    def preview_photo(self,name):
        """The back photo from a recent preview of this name, or None."""
        with self.lock:
            self.clean()
            images = self.rendered.get(name, (0, []))[1]
        backs = [i for i in images if "back" in i["label"].lower()]
        return next((i["url"] for i in backs if "men" in i["label"].lower()), backs[0]["url"] if backs else None)

    def approved_preview(self,size,name,key):
        with self.lock:
            self.clean()
            job = self.jobs.get(key, {})
            return (job.get("status") == "completed" and job.get("design") == (size,name))

def application_factory(renderer=None, checkout=None, shipping=None, owner=None, production=None, membership=None):
    renderer = renderer or Renderer()
    checkout = checkout or Checkout(renderer)
    shipping = shipping or ShippingQuotes(renderer)
    owner = owner or OwnerReview(checkout, renderer)
    production = production or ProductionRuntime()
    renderer.panels = lambda: production.catalog.art.shared_urls() if production.catalog.art else None
    jacket_draft = JacketDraft(owner, production)
    shop = PublicShop(production, photos=getattr(renderer,"preview_photo",None))
    membership = membership or Membership()
    def preview(job):
        """Lets the customer order a name once its preview has been shown."""
        design = renderer.preview_design(job["id"]) if job["status"] == "completed" and job["personalized"] else None
        return {**job, "approval": shop.approve(design[1])} if design else job
    checkout.automatic_review = owner.auto_process
    def application(environ, start_response):
        origin = environ.get("HTTP_ORIGIN")
        method = environ["REQUEST_METHOD"]
        path = environ.get("PATH_INFO","")
        if method in {"GET", "HEAD"} and path in {"/", "/shop", "/shop/"}:
            start_response("302 Found",[("Location",SHOP),("Content-Length","0")])
            return [b""]
        if path in {CHECKOUT_PATH, STATUS_PATH}:
            if method == "GET" and environ.get("HTTP_HOST","").endswith(".onrender.com"):
                # One public address, so the browser accepts the form it submits.
                query = environ.get("QUERY_STRING","")
                start_response("302 Found",[("Location",SHOP_ORIGIN+path+("?"+query if query else "")),
                    ("Cache-Control","no-store"),("Referrer-Policy","no-referrer"),("Content-Length","0")])
                return [b""]
            return shop.handle(environ,start_response)
        if path in MEMBERSHIP_PATHS and membership.enabled():
            return membership.handle(environ, start_response)
        if path == JACKET_DRAFT_PATH:
            return jacket_draft.handle(environ, start_response)
        if path in {OWNER_PATH, ARTWORK_PATH, FRONT_ARTWORK_PATH, LIVE_READINESS_PATH}:
            return owner.handle(environ, start_response)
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
            print_url = PRINT_ROUTE.fullmatch(path)
            if method in {"GET", "HEAD"} and print_url:
                art = production.catalog.art
                content = art.read(print_url[1],print_url[2]) if art is not None else None
                if content is None:
                    return send(404,{"error":"Not found"})
                if method == "HEAD":
                    start_response("200 OK",headers+[("Content-Type","image/png"),("Content-Length",str(len(content)))])
                    return [b""]
                return send(200,content,"image/png")
            proof_url = re.fullmatch(r"/jacket-proof/([0-9a-f]{64})/([a-z_]+)\.png",path)
            if method in {"GET", "HEAD"} and proof_url:
                content = ProofStore(renderer.artwork_store.directory).read(proof_url[1],proof_url[2])
                if content is None:
                    return send(404,{"error":"Not found"})
                if method == "HEAD":
                    start_response("200 OK",headers+[("Content-Type","image/png"),("Content-Length",str(len(content)))])
                    return [b""]
                return send(200,content,"image/png")
            if method == "GET" and path == "/healthz":
                return send(200,{"status":"ok"})
            if method == "POST" and path == "/api/production/stripe/webhook":
                length = int(environ.get("CONTENT_LENGTH") or 0)
                if not 0 < length <= 256 * 1024 or "application/json" not in environ.get("CONTENT_TYPE",""):
                    return send(400,{"error":"Invalid live webhook."})
                code, data = production.webhook(environ["wsgi.input"].read(length),
                                                environ.get("HTTP_STRIPE_SIGNATURE",""))
                return send(code,data)
            if method == "GET" and path == CATALOG_PATH:
                return send(200,shop.catalog())
            if method == "GET" and path == "/api/config":
                return send(200,{"connected":renderer.available(),
                                 "personalized_sizes":personalized_sizes(),
                                 "mode":"preview_only"})
            if method == "OPTIONS" and path.startswith("/api/"):
                return send(204,b"") if origin in ORIGINS else send(403,{"error":"Origin not allowed"})
            if method == "GET" and path == "/api/checkout/config":
                return send(200,checkout.config())
            if method == "POST" and path in {"/api/cart/quote","/api/shipping/quote","/api/checkout/session","/api/checkout/shipping-session","/api/checkout/shipping-update","/api/checkout/status","/api/stripe/webhook"}:
                if path != "/api/stripe/webhook" and origin not in ORIGINS:
                    return send(403,{"error":"Origin not allowed"})
                length = int(environ.get("CONTENT_LENGTH") or 0)
                limit = 256 * 1024 if path == "/api/stripe/webhook" else 8192
                if not 0 < length <= limit or "application/json" not in environ.get("CONTENT_TYPE",""):
                    return send(400,{"error":"Invalid checkout request"})
                raw = environ["wsgi.input"].read(length)
                if path == "/api/stripe/webhook":
                    return send(200,checkout.webhook(raw,environ.get("HTTP_STRIPE_SIGNATURE","")))
                data = json.loads(raw)
                if path == "/api/shipping/quote":
                    return send(200,shipping.quote(data))
                if path == "/api/cart/quote":
                    return send(200,checkout.quote(data))
                if path == "/api/checkout/session":
                    return send(200,checkout.create(data,origin))
                if path == "/api/checkout/shipping-session":
                    return send(200, checkout.create(data, origin, shipping_form=True))
                if path == "/api/checkout/shipping-update":
                    if not checkout.shipping_form:
                        raise CheckoutError(503, "Shipping checkout testing is not enabled.")
                    return send(200, update_quote(checkout, shipping, data))
                return send(200,checkout.status(data))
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
                return send(202,preview(renderer.start(data.get("size"),data.get("name",""))))
            match = re.fullmatch(r"/api/previews/([A-Za-z0-9_-]{32})",path)
            if method == "GET" and match:
                return send(200,preview(renderer.status(match[1])))
            match = re.fullmatch(r"/art/([A-Za-z0-9_-]{32})/([a-zA-Z0-9_-]+)\.png",path)
            if method == "GET" and match:
                content = renderer.artwork(match[1], match[2])
                if content:
                    return send(200,content,"image/png")
            return send(404,{"error":"Not found"})
        except (ApiError, CheckoutError) as e:
            return send(e.code,{"error":e.message})
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            return send(400,{"error":"Invalid request or incomplete jacket configuration."})
    return application

app = application_factory(production=LIVE_RUNTIME)
