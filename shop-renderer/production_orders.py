"""Opt-in Printful v1 production transport and hat-only fulfillment worker.

Not imported by the public sandbox application. A future private live worker
must supply an independently retrieved and authenticated Stripe order plan,
approved physical-sample manifests and a separate production disk/credential.
No automatic retries of provider writes. Never use the sandbox token or ledger.
"""
from collections import Counter
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler

from checkout import cart_quote, digest
from shipping import full_destination, HAT_EXTERNAL_ID, HAT_VARIANTS, METHOD
from draft_ledger import DraftLedger, DraftObservation, LookupUnavailable
from confirmation_ledger import ConfirmationLedger
from production_preflight import ProductionHold, verify_production_contribution
from standard_jacket import PRODUCT_ID as JACKET_PRODUCT_ID, FILES as JACKET_FILES, is_jacket, approved_jacket_items, order_item_matches, jacket_quote
from named_jacket import FLAG as NAMED_FLAG, files_pending, is_named, is_named_item, named_item_matches, named_items

CREATE = "/orders?confirm=false&update_existing=false"
ORDER_ACCESS = "/orders?limit=1"
REF = re.compile(r"sc-[a-f0-9]{24}")
LIVE_SESSION = re.compile(r"cs_live_[A-Za-z0-9]{10,200}")
ID = re.compile(r"[1-9][0-9]{0,14}")
FIELDS = ("name", "address1", "address2", "city", "state_code", "country_code", "zip")
MAX_BODY = 2 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def hold(message="Production order needs review."):
    raise ProductionHold(message)


def positive(value):
    return type(value) is int and 0 < value < 10**15


def normalized(value):
    return " ".join(value.split()).casefold() if isinstance(value, str) else "" if value is None else None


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
                    "options": sorted((o["id"], o["value"]) for o in options)}
        return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError, KeyError, AttributeError):
        hold("Print files or embroidery options are unverified.")


@dataclass(frozen=True)
class ApprovedHat:
    sync_id: int
    catalog_id: int
    design_hash: str


@dataclass(frozen=True)
class VerifiedPlan:
    """From the future signed live checkout verifier (never browser input)."""
    session: dict
    lines: list
    shipping: str
    shipping_cents: int


class PrintfulProduction:
    """Private adapter with exact endpoint allowlist, no redirects or retries."""
    def __init__(self, env=None, opener=None):
        self.env = os.environ if env is None else env
        self.store = self.env.get("PRINTFUL_PRODUCTION_STORE_ID", "")
        self.token = self.env.get("PRINTFUL_PRODUCTION_TOKEN", "")
        if (self.env.get("SHOP_LIVE_FULFILLMENT") != "enabled"
                or not ID.fullmatch(self.store)
                or not isinstance(self.token, str) or len(self.token) < 20
                or self.token in {self.env.get("PRINTFUL_TOKEN"), self.env.get("PRINTFUL_ESTIMATE_TOKEN")}):
            hold("Isolated production credentials and explicit release are required.")
        self.opener = opener or build_opener(NoRedirect())

    def _enabled(self):
        # Check each call, including immediately before an irreversible write.
        if self.env.get("SHOP_LIVE_FULFILLMENT") != "enabled":
            hold("Production fulfillment is paused.")

    def _call(self, method, path, payload=None):
        self._enabled()
        # No arbitrary paths, destinations or order modifications.
        allowed = ((method == "GET" and (path in {"/store/products/@" + HAT_EXTERNAL_ID, ORDER_ACCESS, f"/store/products/{JACKET_PRODUCT_ID}"}
                    or re.fullmatch(r"/orders/@sc-[0-9a-f]{24}", path)))
                   or (method == "POST" and path in {CREATE, "/orders/estimate-costs"})
                   or (method == "POST" and re.fullmatch(r"/orders/[1-9][0-9]{0,14}/confirm",path)))
        if not allowed:
            hold("Unexpected fulfillment operation.")
        req = Request("https://api.printful.com" + path,
                      data=json.dumps(payload, allow_nan=False).encode() if payload is not None else None,
                      headers={"Content-Type":"application/json", "Accept":"application/json",
                               "X-PF-Store-Id":self.store}, method=method)
        req.add_unredirected_header("Authorization", "Bearer " + self.token)
        try:
            with self.opener.open(req, timeout=15) as response:
                raw = response.read(MAX_BODY + 1)
                if len(raw) > MAX_BODY:
                    raise ValueError()
                result = json.loads(raw)
                if (response.status != 200 or result.get("code") != 200
                        or not isinstance(result.get("result"),list if path == ORDER_ACCESS else dict)):
                    raise ValueError()
                return result["result"]
        except HTTPError as exc:
            # Only a validated order-specific 404 from the fixed provider
            # endpoint is absence. Store access is rechecked via approved
            # product GET beforehand. Other errors never authorize a write.
            if method == "GET" and path.startswith("/orders/@") and exc.code == 404:
                try:
                    body = json.loads(exc.read(8192))
                    if (body.get("code") == 404 and isinstance(body.get("error"),dict)
                            and body["error"].get("reason") == "NotFound"
                            and isinstance(body["error"].get("message"),str)
                            and (body["error"]["message"].casefold() == "order not found"
                                 or (body["error"]["message"] == "Not Found"
                                     and body.get("result") == "Not Found"))):
                        # Printful v1 returns its documented generic 404 for
                        # an absent external ID. Verify order-list access on
                        # precisely the same store/token before trusting it.
                        self.verify_order_access()
                        return None
                except (OSError, ValueError, TypeError, AttributeError):
                    pass
            raise LookupUnavailable("Provider result not verified.") from None
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            raise LookupUnavailable("Provider result not verified.") from None

    def product(self):
        return self._call("GET","/store/products/@" + HAT_EXTERNAL_ID)

    def jacket_product(self):
        return self._call("GET",f"/store/products/{JACKET_PRODUCT_ID}")

    def verify_order_access(self):
        rows = self._call("GET", ORDER_ACCESS)
        if (len(rows) > 1 or any(not isinstance(row,dict) or not positive(row.get("id"))
                                or str(row.get("store")) != self.store for row in rows)):
            hold("Production order access could not be verified.")
        return True

    def lookup(self, reference):
        if not isinstance(reference,str) or not REF.fullmatch(reference):
            hold("Invalid fulfillment reference.")
        return self._call("GET","/orders/@" + reference)

    def estimate(self, payload):
        # Cost request is not an order. Omit the reference and substitute
        # a generic name; address is required for accurate tax and shipping.
        return self._call("POST","/orders/estimate-costs",{
            "recipient":{**payload["recipient"],"name":"Steel Crown estimate"},
            "shipping":payload["shipping"],"items":payload["items"]})

    def create(self, payload):
        return self._call("POST",CREATE,payload)

    def confirm(self, provider_id):
        if not positive(provider_id):
            hold("Invalid provider order.")
        return self._call("POST",f"/orders/{provider_id}/confirm")


def approved_items(quote, catalog, approved):
    """Reject changed art, stock flags, unsynchronized variants, or any jacket."""
    if catalog.get("sync_product",{}).get("external_id") != HAT_EXTERNAL_ID:
        hold("Catalog mapping changed.")
    current = {}
    for item in catalog.get("sync_variants",[]):
        color = HAT_VARIANTS.get(item.get("external_id"))
        if color is None:
            continue
        if color in current:
            hold("Duplicate catalog mapping.")
        current[color] = item
    result = []
    for line in quote["lines"]:
        if line["product"] != "dad-hat":
            hold("Jacket production artwork is not released.")
        color = line["color"]
        item, manifest = current.get(color), approved.get(color)
        if not isinstance(manifest,ApprovedHat) or item is None:
            hold("Hat sample approval is missing.")
        if (item.get("synced") is not True or item.get("is_ignored") is not False
                or item.get("availability_status") != "active"
                or not positive(manifest.sync_id) or not positive(manifest.catalog_id)
                or item.get("id") != manifest.sync_id or item.get("variant_id") != manifest.catalog_id
                or not hmac.compare_digest(design_signature(item),manifest.design_hash)):
            hold("Hat stock, variant or artwork changed.")
        result.append({"sync_variant_id":manifest.sync_id,"quantity":line["quantity"]})
    return result


def build_payload(plan, catalog, approved, art=None):
    session = plan.session
    sid = session.get("id")
    if (session.get("livemode") is not True or not isinstance(sid,str) or not LIVE_SESSION.fullmatch(sid)
            or not isinstance(plan.shipping,str) or not METHOD.fullmatch(plan.shipping)
            or type(plan.shipping_cents) is not int or plan.shipping_cents <= 0):
        hold("Live signed checkout or shipping method is invalid.")
    jacket = is_jacket(plan.lines)
    quote = jacket_quote(plan.lines) if jacket else cart_quote(plan.lines)
    if jacket:
        items = named_items(quote,catalog,art) if is_named(quote["lines"]) else approved_jacket_items(quote,catalog)
    else:
        items = approved_items(quote,catalog,approved)
    details = session["collected_information"]["shipping_details"]
    name = details["name"]
    if not isinstance(name,str) or not 1 <= len(name.strip()) <= 160 or any(ord(c)<32 for c in name):
        hold("Recipient needs review.")
    recipient = {**full_destination(details["address"]),"name":name.strip()}
    reference = "sc-" + digest("live:" + sid)[:24]
    # No customer contact fields unless needed for provider delivery. Stripe
    # remains the source of the customer's email for future notifications.
    return {"external_id":reference,"recipient":recipient,"shipping":plan.shipping,
            "items":items},quote


def order_matches(order, payload, approved, store_id, *, check_stock=True, art=None):
    """Compare provider GET against immutable plan and exact artwork manifest."""
    try:
        if (not positive(order["id"]) or order["external_id"] != payload["external_id"]
                or str(order["store"]) != str(store_id) or order["shipping"] != payload["shipping"]
                or order["is_sample"] is not False or order["not_synced"] is not False
                or order["has_discontinued_items"] is not False
                or (check_stock and order.get("needs_approval") is not False)):
            return False
        if any(normalized(order["recipient"].get(key)) != normalized(payload["recipient"].get(key))
               for key in FIELDS):
            return False
        if any(order["recipient"].get(key) for key in ("company","email","phone")):
            return False
        if any(is_named_item(line) for line in payload["items"]):
            return (art is not None and len(payload["items"])==len(order["items"])==1
                    and named_item_matches(order["items"][0],payload["items"][0],art,check_stock))
        # The jacket uses Printful-generated immutable six-panel file IDs,
        # never the hat's embroidery manifest or a browser-supplied URL.
        from standard_jacket import VARIANTS
        jacket_ids={sid for _,sid in VARIANTS.values()}
        if any(line.get("sync_variant_id") in jacket_ids for line in payload["items"]):
            return (len(payload["items"])==len(order["items"])==1
                    and order_item_matches(order["items"][0],payload["items"][0],check_stock))
        expected = Counter()
        for line in payload["items"]:
            expected[line["sync_variant_id"]] += line["quantity"]
        actual = Counter()
        manifests = {item.sync_id:item for item in approved.values()}
        for item in order["items"]:
            manifest = manifests.get(item["sync_variant_id"])
            if (manifest is None or item["variant_id"] != manifest.catalog_id
                    or not positive(item["quantity"])
                    or (check_stock and (item["out_of_stock"] is not False or item["discontinued"] is not False))
                    or design_signature(item) != manifest.design_hash):
                return False
            actual[manifest.sync_id] += item["quantity"]
        return expected == actual
    except (KeyError,TypeError,ValueError,AttributeError):
        return False


def observation(order,payload,approved,store_id,art=None):
    if order is None:
        return None
    if any(is_named_item(line) for line in payload["items"]) and files_pending(order):
        # The queue retries later; never judge or confirm half-processed art.
        hold("Print files are still processing.")
    status = order.get("status")
    return DraftObservation(order.get("external_id"),order.get("id"),status if isinstance(status,str) else "unknown",
                            order_matches(order,payload,approved,store_id,check_stock=status=="draft",art=art))


class ProductionWorker:
    """At most one draft creation and one confirmation per verified live payment.

    trusted_plan is a private callback retrieving the signed order metadata,
    exact price mapping, shipping and expanded live Stripe payment afresh.
    This worker is not a webhook handler; its caller must authenticate the
    event and enforce account ownership, registrations and order identity.
    """
    def __init__(self, provider, ledger, approved, secret, trusted_plan, *, registration_verified, art=None):
        self.art = art
        self.provider, self.ledger, self.approved = provider, ledger, approved
        self.confirmations = ConfirmationLedger(ledger)
        self.secret, self.trusted_plan = secret, trusted_plan
        self.registration_verified = registration_verified
        if not isinstance(secret,bytes) or len(secret)<32 or registration_verified is not True:
            hold("Dedicated ledger signing key and verified tax configuration are required.")

    @classmethod
    def open_mounted(cls,provider,directory,approved,secret,trusted_plan,*,registration_verified,art=None):
        path=Path(directory)
        if (not path.is_absolute() or path.name != "production-orders" or path.is_symlink()
                or path.parent.is_symlink() or not os.path.ismount(path.parent)):
            hold("A separate mounted production ledger is required.")
        path.mkdir(mode=0o700,exist_ok=True)
        return cls(provider,DraftLedger(path),approved,secret,trusted_plan,
                   registration_verified=registration_verified,art=art)

    def _fresh(self,sid):
        plan=self.trusted_plan(sid)
        if not isinstance(plan,VerifiedPlan) or plan.session.get("id") != sid:
            hold("Live session identity changed.")
        jacket=is_jacket(plan.lines)
        if jacket and not getattr(self.provider,"env",{}).get("SHOP_LIVE_PUBLIC_JACKETS")=="enabled":
            hold("Standard jacket fulfillment is not released.")
        named=jacket and is_named(plan.lines)
        if named and self.provider.env.get(NAMED_FLAG)!="enabled":
            hold("Personalized jacket fulfillment is not released.")
        catalog=self.provider.jacket_product() if jacket else self.provider.product()
        payload,quote=build_payload(plan,catalog,self.approved,self.art)
        data={"payload":payload,"subtotal":quote["total"],"shipping":plan.shipping_cents,
              "approval":JACKET_FILES if jacket else {k:vars(v) for k,v in self.approved.items()}}
        fingerprint=hmac.new(self.secret,json.dumps(data,sort_keys=True,separators=(",",":")).encode(),
                             hashlib.sha256).hexdigest()
        return plan,payload,quote,fingerprint

    def _financial(self,plan,quote,costs):
        return verify_production_contribution(plan.session,costs,expected_merchandise=quote["total"],
                   expected_shipping=plan.shipping_cents,registration_verified=self.registration_verified)

    def process(self,sid):
        if not isinstance(sid,str) or not LIVE_SESSION.fullmatch(sid):
            hold("Sandbox or invalid Checkout Session.")
        plan,payload,quote,fp=self._fresh(sid)
        ref=payload["external_id"]
        row=self.ledger.enqueue(ref,fp)
        if row.state=="review_required":
            return row.state
        # Once draft identity is established never run the creation state
        # machine again: later provider status may be pending or fulfilled.
        if row.state!="draft_verified":
            order=self.provider.lookup(ref)
            if order is None and row.state=="queued":
                # Costs/actual fee and tax must pass BEFORE creating a draft.
                self._financial(plan,quote,self.provider.estimate(payload)["costs"])
                if not self.ledger.claim_creation(ref,fp,authoritative_absence=True):
                    return "reconcile_required"
                row=self.ledger.get(ref,fp)
                try:
                    self.provider.create(payload)
                except (LookupUnavailable,ProductionHold):
                    pass
                order=self.provider.lookup(ref)
            # Another worker may have established the draft while our
            # lookup was in flight. Never regress its state on stale data.
            row=self.ledger.get(ref,fp)
            if row.state!="draft_verified":
                if order is None:
                    return self.ledger.reconcile_missing(ref,fp).state
                observed=observation(order,payload,self.approved,self.provider.store,self.art)
                # A pre-existing unclaimed order is not ours to approve.
                row=self.ledger.reconcile_found(ref,fp,provider_id=observed.provider_id,
                        observed_reference=observed.reference,status=observed.status,
                        verified_plan_match=observed.plan_match and row.state!="queued")
                if row.state!="draft_verified":
                    return row.state
        # Reconcile independently before claiming confirmation. Recheck
        # payment and catalog at this point; no stale address or margin.
        plan2,payload2,quote2,fp2=self._fresh(sid)
        if not hmac.compare_digest(fp,fp2):
            hold("Order plan changed.")
        before=self.confirmations.get(ref,fp,row.provider_id)
        order=self.provider.lookup(ref)
        observed=observation(order,payload2,self.approved,self.provider.store,self.art)
        reconciled=self.confirmations.observe(ref,fp,row.provider_id,observed,expected_state=before.state)
        if reconciled.state!="queued":
            return reconciled.state
        if observed is None or observed.status!="draft" or not observed.plan_match:
            return "review_required"
        self._financial(plan2,quote2,order["costs"])
        if not self.confirmations.claim(ref,fp,row.provider_id):
            return "reconcile_required"
        try:
            self.provider.confirm(row.provider_id)
        except (LookupUnavailable,ProductionHold):
            pass
        order=self.provider.lookup(ref)
        return self.confirmations.observe(ref,fp,row.provider_id,
               observation(order,payload2,self.approved,self.provider.store,self.art)).state
