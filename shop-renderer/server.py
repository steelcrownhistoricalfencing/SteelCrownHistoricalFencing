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
from collections import deque
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError

from PIL import Image, ImageDraw, ImageFont
from checkout import Checkout, CheckoutError
from shipping import ShippingQuotes
from shipping_checkout import update_quote
from owner_review import OwnerReview, PATH as OWNER_PATH, ARTWORK_PATH, FRONT_ARTWORK_PATH, LIVE_READINESS_PATH
from artwork_store import ArtworkStore
from jacket_proof_store import ProofStore
from production_art import build_back_candidate, SOURCE_SHA256, SOURCE_SIZE, CANVAS_SIZE, DPI
from production_runtime import ProductionRuntime
from live_pilot import LivePilot, PATH as LIVE_PILOT_PATH
from named_jacket import ROUTE as PRINT_ROUTE
from jacket_draft import JacketDraft, PATH as JACKET_DRAFT_PATH
from public_hats import PublicHats, CHECKOUT_PATH, STATUS_PATH, CONFIG_PATH, JACKET_PATH, JACKET_STATUS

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
MAX_JOBS = 30
MAX_BYTES = 24 * 1024 * 1024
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

def panel_refs(result, variant):
    refs = {}
    for panel in result.get("printfiles") or []:
        placement, url = panel.get("placement"), panel.get("url")
        ids = panel.get("variant_ids") or []
        if placement not in PANEL_PLACEMENTS | {"label_inside"}:
            continue
        if variant not in ids:
            # A native label can be shared across variants; do not take
            # another specific variant's files.
            if placement != "label_inside" or ids:
                continue
        if not panel_url(url) or placement in refs:
            raise ApiError(409, "Printful returned unexpected panel artwork.")
        refs[placement] = url
    if not PANEL_PLACEMENTS.issubset(refs):
        raise ApiError(409, "Printful did not return all five exterior jacket panels.")
    return refs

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

def personalize_back(data, name, font_path=FONT):
    """Only modify the real 2000px Printful back panel; never a product photo."""
    try:
        with Image.open(io.BytesIO(data)) as source:
            if not 1000 <= source.height <= 2200 or not 0.84 <= source.width/source.height <= 0.88:
                raise ApiError(409, "Back panel dimensions have changed.")
            im = source.convert("RGBA")
        mask = im.convert("L").point(lambda x: 255 if x > 70 else 0)
        bbox = mask.getbbox()
        if not bbox:
            raise ApiError(409, "Back logo is missing.")
        x0,y0,x1,y1 = bbox
        w,h = im.size
        # Matched against the untouched, authenticated template's real panel.
        target = (0.259,0.307,0.740,0.736)
        actual = (x0/w,y0/h,x1/w,y1/h)
        if any(abs(a-b)>0.018 for a,b in zip(actual,target)):
            raise ApiError(409, "The back panel has changed. Name placement needs review.")
        logo_width = x1-x0
        box_width = round(logo_width*1.12)
        box_height = round(logo_width*0.096)
        center_x = (x0+x1)/2
        bottom = y0-round(logo_width*0.08)
        top = bottom-box_height
        left = round(center_x-box_width/2)
        right = round(center_x+box_width/2)
        if min(top,left)<0 or right>w or bottom>=h or mask.crop((left,top,right,bottom)).getbbox():
            raise ApiError(409, "The name area is not clear on this template.")
        draw = ImageDraw.Draw(im)
        font = None
        for px in range(box_height*2, 11, -1):
            candidate = ImageFont.truetype(str(font_path),px)
            bounds = draw.textbbox((0,0),name,font=candidate)
            if bounds[2]-bounds[0] <= box_width and bounds[3]-bounds[1] <= box_height:
                font = candidate
                break
        if not font:
            raise ApiError(400, "This name does not fit the print area.")
        missing = bytes(font.getmask("\uffff"))
        if any(not c.isspace() and bytes(font.getmask(c)) == missing for c in name):
            raise ApiError(400, "One of these characters is not supported in the lettering font.")
        draw.text((center_x-(bounds[2]+bounds[0])/2,top+(box_height-bounds[3]-bounds[1])/2),
                  name,font=font,fill=(182,182,182,255))
        buf=io.BytesIO()
        im.save(buf,"PNG",optimize=True)
        if buf.tell()>PANEL_LIMIT:
            raise ApiError(413, "Personalized artwork is too large.")
        return buf.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise ApiError(409, "The original print artwork could not be safely personalized.") from None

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

class Renderer:
    def __init__(self, remote=printful, clock=time.monotonic, downloader=download_panel, composer=personalize_back, candidate_composer=build_back_candidate, artwork_store=None):
        self.remote, self.clock = remote, clock
        self.downloader, self.composer = downloader, composer
        self.candidate_composer = candidate_composer
        self.artwork_store = artwork_store or ArtworkStore()
        self.source_lock = threading.Lock()
        self.source_cache = None
        self.lock = threading.RLock()
        self.jobs = {}
        self.by_design = {}
        self.starts = deque()
        self.seeds = {}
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
        for key,seed in list(self.seeds.items()):
            if now-seed["at"]>SEED_TTL:
                self.seeds.pop(key,None)
        while self.starts and now-self.starts[0]>=60:
            self.starts.popleft()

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
        if self.clock()<self.cooldown or len(self.starts)>=2:
            return False
        self.starts.append(self.clock())
        return True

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
        if not self.source_lock.acquire(blocking=False):
            return None
        try:
            if job["revision"] != TEMPLATE_REVISION:
                return None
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
            LOG.info("Original artwork candidate unavailable; using template preview artwork")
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
                    return self.public(job)
                self.by_design.pop(design)
            if len(self.jobs)>=MAX_JOBS or sum(sum(map(len,j["art"].values())) for j in self.jobs.values())>MAX_BYTES*2:
                raise ApiError(429,"The preview generator is busy. Please try again in a minute.")
            pid,variants,prints,t=self.catalog()
            if size not in variants:
                raise ApiError(409,"This size is not available on the Printful template.")
            variant=variants[size]
            if name:
                if t.get("updated_at")!=TEMPLATE_REVISION:
                    raise ApiError(409,"The saved jacket design has changed and needs a new name-placement review.")
                self.expected(variant,prints)
            key=secrets.token_urlsafe(24)
            seed=self.seeds.get((size,t.get("updated_at")))
            # Complete already queued work before accepting additional calls.
            if self.clock()<self.cooldown or len(self.starts)>=2:
                raise ApiError(429,"The preview generator is busy. Please try again in a minute.")
            stage="named_ready" if name and seed else "template_ready"
            job={"id":key,"design":design,"variant":variant,"created":self.clock(),
                 "last_poll":self.clock(),"status":"pending","stage":stage,"art":{},"images":[],
                 "prints":prints,"revision":t.get("updated_at"),"seed":seed}
            self.jobs[key]=job
            self.by_design[design]=key
        return self.submit(job)

    def submit(self,job):
        with self.lock:
            stage=job["stage"]
            if stage not in ("named_ready","template_ready") or not self.reserve():
                return self.public(job)
            job["stage"]="submitting"
        try:
            prints=job["prints"]
            payload={"variant_ids":[job["variant"]],"format":"jpg","width":2000}
            groups=[g for g in ("Flat","Ghost","Men's") if g in prints.get("option_groups",[])]
            options=[o for o in ("Front","Back") if o in prints.get("options",[])]
            if groups:payload["option_groups"]=groups
            if options:payload["options"]=options
            if stage=="template_ready":
                payload["product_template_id"]=TEMPLATE_ID
            else:
                refs=job["seed"]["refs"]
                expected=self.expected(job["variant"],prints)
                base=os.environ.get("PUBLIC_BASE_URL","").rstrip("/")
                if base!="https://steel-crown-printful-preview.onrender.com":
                    raise ApiError(503,"Print artwork hosting is not configured yet.")
                back=self.original_back_candidate(job)
                artwork_source="original_source_candidate"
                if back is None:
                    back=self.composer(self.downloader(refs["back"]),job["design"][1])
                    artwork_source="template_preview"
                with self.lock:
                    job["art"]={"back":back}
                    job["artwork_source"]=artwork_source
                payload["files"]=[]
                for placement,url in refs.items():
                    if placement not in expected or placement=="label_inside":
                        # Native inside label is left to Printful. This trial
                        # is a garment mockup, not a production print order.
                        continue
                    w,h=expected[placement]
                    if placement=="back":
                        url=f"{base}/art/{job['id']}/back.png"
                    payload["files"].append({"placement":placement,"image_url":url,
                        "position":{"area_width":w,"area_height":h,"width":w,"height":h,"left":0,"top":0}})
                payload["product_options"]={"stitch_color":"black"}
            result=self.remote("POST",f"/mockup-generator/create-task/{BOMBER_PRODUCT_ID}",payload)
            if not result.get("task_key"):
                raise ApiError(502,"Printful did not create a preview task.")
            with self.lock:
                job["task_key"]=result["task_key"]
                job["stage"]="template_pending" if stage=="template_ready" else "named_pending"
                job["last_poll"]=self.clock()
                return self.public(job)
        except ApiError as e:
            with self.lock:
                job["art"]={}
                if e.code==429:
                    self.cooldown=self.clock()+60
                    job["stage"]=stage
                    return self.public(job)
                job["status"]="failed"
                job["stage"]="failed"
            raise
        except (KeyError,ValueError,TypeError,OSError):
            with self.lock:
                job["art"]={}
                job["status"]="failed"
                job["stage"]="failed"
            raise ApiError(502,"Unable to prepare the jacket preview.") from None

    def public(self,job):
        return {"id":job["id"],"status":job["status"],"size":job["design"][0],
                "personalized":bool(job["design"][1]),"images":job["images"],
                "artwork_source":job.get("artwork_source"),
                "poll_after_seconds":POLL_INTERVAL,
                "phase":"preparing_artwork" if job["stage"] in ("template_ready","template_pending","named_ready","submitting") and job["design"][1] else "rendering"}

    def status(self,key):
        with self.lock:
            self.clean()
            job=self.jobs.get(key)
            if not job:
                raise ApiError(404,"Preview expired. Generate a new one.")
            if job["status"]!="pending":
                return self.public(job)
            stage=job["stage"]
            ready=stage in ("template_ready","named_ready")
            if not ready:
                if stage not in ("template_pending","named_pending") or self.clock()-job["last_poll"]<POLL_INTERVAL:
                    return self.public(job)
                job["last_poll"]=self.clock()
                task_key=job["task_key"]
        if ready:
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
        advance=False
        with self.lock:
            if job["stage"]!=stage:
                return self.public(job)
            remote_status=result.get("status")
            if remote_status=="completed":
                if stage=="template_pending" and job["revision"]==TEMPLATE_REVISION:
                    try:
                        refs=panel_refs(result,job["variant"])
                        seed={"refs":refs,"at":self.clock()}
                        self.seeds[(job["design"][0],job["revision"])]=seed
                        if job["design"][1]:
                            job["seed"]=seed
                            job["stage"]="named_ready"
                            advance=True
                    except ApiError:
                        if job["design"][1]:
                            job["status"]="failed"
                            job["stage"]="failed"
                            raise
                if not advance:
                    # Never present the unnamed seed as a personalized result.
                    if stage=="template_pending" and job["design"][1]:
                        job["status"]="failed"
                        job["stage"]="failed"
                        raise ApiError(409,"The saved template changed before rendering.")
                    job["images"]=mockup_images(result,job["variant"])
                    job["status"]="completed" if job["images"] else "failed"
                    job["stage"]=job["status"]
                    job["art"]={}
                    job["seed"]=None
                    LOG.info("Printful completed jacket preview with %d usable images",len(job["images"]))
            elif remote_status in ("failed","error"):
                job["status"]="failed"
                job["stage"]="failed"
                job["art"]={}
                job["seed"]=None
        if advance:
            return self.submit(job)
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
            if job.get("status") == "completed" and job.get("revision") == TEMPLATE_REVISION:
                return job["design"]
            return None

    def approved_preview(self,size,name,key):
        with self.lock:
            self.clean()
            job = self.jobs.get(key, {})
            return (job.get("status") == "completed" and job.get("design") == (size,name)
                    and job.get("revision") == TEMPLATE_REVISION)

def application_factory(renderer=None, checkout=None, shipping=None, owner=None, production=None):
    renderer = renderer or Renderer()
    checkout = checkout or Checkout(renderer)
    shipping = shipping or ShippingQuotes(renderer)
    owner = owner or OwnerReview(checkout, renderer)
    production = production or ProductionRuntime()
    pilot = LivePilot(owner, production, shipping)
    jacket_draft = JacketDraft(owner, production)
    public_hats = PublicHats(production, shipping, previews=getattr(renderer,"preview_design",None))
    checkout.automatic_review = owner.auto_process
    def application(environ, start_response):
        origin = environ.get("HTTP_ORIGIN")
        method = environ["REQUEST_METHOD"]
        path = environ.get("PATH_INFO","")
        if path in {CHECKOUT_PATH, STATUS_PATH, JACKET_PATH, JACKET_STATUS}:
            return public_hats.handle(environ,start_response)
        if path == LIVE_PILOT_PATH:
            return pilot.handle(environ, start_response)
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
                art = getattr(production, "art", None)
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
            if method == "GET" and path == CONFIG_PATH:
                return send(200,{"available":public_hats.ready(),"jacket":public_hats.jacket_ready(),"named_jacket":public_hats.named_ready()})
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
                return send(202,renderer.start(data.get("size"),data.get("name","")))
            match = re.fullmatch(r"/api/previews/([A-Za-z0-9_-]{32})",path)
            if method == "GET" and match:
                return send(200,renderer.status(match[1]))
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
