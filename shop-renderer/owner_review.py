"""Private sandbox order queue. No live payments, emails, or Printful order writes.

Stripe's existing test Checkout Session records are the durable source of truth.
No customer contact or street address is copied into review metadata. The
actual Printful draft request is built in memory only, and never transmitted.
"""
import base64
import binascii
import hashlib
import hmac
import html
import json
import os
import re
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from urllib.parse import parse_qs, urlencode

from checkout import CheckoutError, MARKER, SESSION, digest, valid_token, session_price_version
from fulfillment import draft_review
from cost_review import estimate, read_cost, needs_attention
from shipping_checkout import is_form, lines_from, verify_form
from artwork_store import LIMIT as ARTWORK_LIMIT, FrontArtworkStore
from draft_ledger import LedgerError, LookupUnavailable
from sandbox_drafts import SandboxDrafts

PATH = "/owner/orders"
ARTWORK_PATH = "/owner/artwork"
FRONT_ARTWORK_PATH = "/owner/jacket-front"
LIVE_READINESS_PATH = "/owner/live-readiness"
ORIGIN = "https://steel-crown-printful-preview.onrender.com"
USERS = {"chris": "SHOP_OWNER_CHRIS_PASSWORD", "jennifer": "SHOP_OWNER_JENNIFER_PASSWORD"}
# Sandbox only; require stronger authentication before accepting live orders.
PASSWORD = re.compile(r"[\x21-\x7e]{12,128}")
STATES = {"queued", "draft_ready", "held", "approved", "shipped", "auto_ready", "auto_error"}
LABELS = {
    "queued": "Awaiting sandbox processing",
    "auto_ready": "Automatically processed (sandbox)",
    "auto_error": "Needs attention",
    "draft_ready": "Sandbox draft prepared",
    "held": "On hold",
    "approved": "Sandbox approval recorded",
    "shipped": "Shipment simulated",
    "blocked": "Jacket production artwork required",
    "unverified": "Payment requires reconciliation",
}
ACTIONS = {
    "prepare": ({"queued", "held"}, "draft_ready", "Prepare sandbox draft"),
    "hold": ({"queued", "draft_ready", "auto_error"}, "held", "Place on hold"),
    "auto": ({"queued", "draft_ready", "approved", "held", "auto_error"}, "auto_ready", "Run sandbox processing"),
    "approve": ({"draft_ready"}, "approved", "Simulate owner approval"),
    "ship": ({"approved"}, "shipped", "Simulate shipment"),
    "recheck_cost": ({"auto_ready"}, "auto_ready", "Refresh cost estimate"),
}
NOTICES = {"auto_ready": "Sandbox processing completed automatically. Nothing was sent to Printful.",
           "auto_error": "Sandbox processing needs attention. No order was sent.",
           "draft_ready": "Sandbox draft prepared. Nothing was sent to Printful.",
           "held": "Sandbox order placed on hold.",
           "approved": "Sandbox approval recorded. Production remains disabled.",
           "shipped": "Sandbox shipment simulated. No shipment or email was created."}
NOTICES.update(cost_checked="Printful estimate refreshed. No order was sent.",
               cost_unavailable="Printful estimate unavailable. No order was sent.")


def esc(value):
    return html.escape(str(value), quote=True)


def money(cents):
    return f"${cents // 100:,}.{cents % 100:02d}" if type(cents) is int and cents >= 0 else "—"


def signed_money(cents):
    return money(cents) if cents >= 0 else "-" + money(-cents)


def verified_state(session, secret):
    """Only the provider-verified, recorded paid shipping flow can enter review."""
    meta = session.get("metadata") or {}
    sid = session.get("id")
    if (not valid_token(SESSION, sid) or session.get("livemode") is not False
            or session.get("status") != "complete" or session.get("payment_status") != "paid"
            or meta.get("sc_test_recorded") != "1" or meta.get("sc_fulfillment") != "sandbox_review_only"
            or meta.get("sc_draft_ref") != "sc-" + digest(sid)[:24]
            or not verify_form(session, secret, paid=True)):
        return "unverified"
    if any(line["product"] == "team-jacket" and line["name"] for line in lines_from(session)):
        return "blocked"
    state = meta.get("sc_review_state", "queued")
    if state not in STATES:
        return "unverified"
    # A previously saved stage cannot be reconstructed from a mere draft flag.
    if state in {"draft_ready", "approved", "shipped", "auto_ready"} and not re.fullmatch(
            r"[a-f0-9]{64}", str(meta.get("sc_review_hash", ""))):
        return "unverified"
    return state


def draft_request(plan):
    """Construct the exact unconfirmed Printful v1 request, never dispatch it."""
    payload = plan.get("payload")
    if (plan.get("sandbox_only") is not True or plan.get("state") not in {"hat_art_review_required","template_art_review_required"}
            or not isinstance(payload, dict) or payload.get("external_id") != plan.get("reference")):
        raise CheckoutError(409, "Production artwork or product synchronization requires review.")
    # Explicitly disable both confirmation and update-existing. The future
    # production transport must reconcile external IDs after ambiguous writes.
    return {"method": "POST", "path": "/orders?confirm=false&update_existing=false", "payload": payload}


class OwnerReview:
    def __init__(self, checkout, renderer, env=None, clock=time.time, sandbox_drafts=None):
        env = os.environ if env is None else env
        self.checkout, self.renderer, self.clock = checkout, renderer, clock
        self.env = env
        self.sandbox_directory = env.get("SHOP_SANDBOX_LEDGER_DIR", "")
        self.sandbox_drafts = sandbox_drafts
        self.passwords = {user: env.get(key, "") for user, key in USERS.items()}
        self.passwords = {user: pw for user, pw in self.passwords.items() if PASSWORD.fullmatch(pw)}
        # Require distinct accounts when both are configured.
        if len(set(self.passwords.values())) != len(self.passwords):
            self.passwords = {}
        self.lock = threading.Lock()
        self.auth_lock = threading.Lock()
        self.failed = deque()

    def local_drafts(self):
        if self.sandbox_drafts is not None:
            return self.sandbox_drafts
        if self.sandbox_directory:
            # Do not silently fall back to ephemeral storage if the disk is
            # missing. Recheck the mount on every operation.
            return SandboxDrafts.open_mounted(self.sandbox_directory)
        return None

    def durable_status(self, session, state):
        meta = session.get("metadata") or {}
        if state != "auto_ready" or meta.get("sc_review_ledger") not in {"simulated_v1","simulated_v2"}:
            return None
        try:
            drafts = self.local_drafts()
            if drafts:
                verify = (drafts.confirmation_verified if meta.get("sc_review_ledger") == "simulated_v2"
                          else drafts.verified)
                if verify(meta["sc_draft_ref"],meta["sc_review_hash"]):
                    return "verified"
        except (LedgerError, LookupUnavailable, OSError, sqlite3.Error):
            pass
        return "missing"

    def authenticate(self, header):
        if not self.passwords:
            raise CheckoutError(404, "Not found.")
        with self.auth_lock:
            now = self.clock()
            while self.failed and now - self.failed[0] >= 60:
                self.failed.popleft()
            if len(self.failed) >= 12:
                raise CheckoutError(429, "Too many sign-in attempts. Wait a minute.")
            try:
                if not isinstance(header, str) or not header.startswith("Basic ") or len(header) > 512:
                    raise ValueError()
                user, password = base64.b64decode(header[6:], validate=True).decode("utf-8").split(":", 1)
                expected = self.passwords.get(user, "0" * 32)
                equal = hmac.compare_digest(password.encode(), expected.encode())
                if user in self.passwords and equal:
                    return user
            except (ValueError, UnicodeError, binascii.Error):
                pass
            # Initial browser challenge is not a failed password attempt.
            if header:
                self.failed.append(now)
            raise CheckoutError(401, "Owner sign-in required.")

    def csrf(self, user, sid, action):
        return hmac.new(self.passwords[user].encode(), f"review:v1:{user}:{sid}:{action}".encode(),
                        hashlib.sha256).hexdigest()

    def plan_hash(self, session, with_request=False):
        try:
            plan = draft_review(session, self.checkout.stripe.webhook, self.renderer)
            request = draft_request(plan)
        except CheckoutError:
            raise
        except Exception:
            # The renderer's provider-specific exception must not expose raw
            # provider details or produce a traceback in the owner UI.
            raise CheckoutError(502, "Printful product details are temporarily unavailable. No draft was prepared.") from None
        # Includes exact validated recipient, rate method and synchronized IDs
        # without persisting the underlying private address or payload.
        body = json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        fingerprint = hmac.new(self.checkout.stripe.webhook.encode(), ("review:v1:" + body).encode(),
                               hashlib.sha256).hexdigest()
        return (fingerprint, request) if with_request else fingerprint

    def write_review(self, session, fields, target):
        sid = session["id"]
        key = "sc-owner-" + digest(sid + json.dumps(fields, sort_keys=True))
        updated = self.checkout.stripe.call("POST", "/v1/checkout/sessions/" + sid, {"metadata": fields}, key)
        if (updated.get("id") != sid or verified_state(updated, self.checkout.stripe.webhook) != target
                or any((updated.get("metadata") or {}).get(k, "") != v for k, v in fields.items())):
            raise CheckoutError(409, "Review update could not be verified. Refresh before retrying.")
        return target

    def auto_process(self, sid, user=None):
        """Paid sandbox webhook or explicitly authenticated recovery action.

        Never submits a Printful order or pretends a real shipment occurred.
        Re-read Stripe under the same lock used for manual actions. A duplicate
        event does not overwrite an owner hold, a completed order or an error
        requiring review. Only transient provider errors retry via Stripe.
        """
        with self.lock:
            session = self.checkout.verified(sid)
            state = verified_state(session, self.checkout.stripe.webhook)
            meta = session.get("metadata") or {}
            if state == "auto_ready":
                return state
            if user is None:
                if state != "queued" and not (state == "auto_error" and meta.get("sc_review_auto_error") in {"provider","storage"}):
                    return state
            elif state not in ACTIONS["auto"][0]:
                raise CheckoutError(409, "This order is not eligible for sandbox processing.")
            stamp = str(int(self.clock()))
            fields = {"sc_review_auto_by": user or "automatic",
                      "sc_review_auto_at": stamp}
            try:
                fingerprint, request = self.plan_hash(session, with_request=True)
                if state in {"draft_ready", "approved"} and not hmac.compare_digest(
                        meta.get("sc_review_hash", ""), fingerprint):
                    raise CheckoutError(409, "Draft details changed.")
            except CheckoutError as exc:
                reason = "provider" if exc.code >= 500 else "mapping"
                # No raw provider messages or private order data in Stripe.
                fields.update(sc_review_state="auto_error", sc_review_auto_error=reason)
                if state != "auto_error" or meta.get("sc_review_auto_error") != reason:
                    self.write_review(session, fields, "auto_error")
                if user is None and reason == "provider":
                    # A non-2xx response invites Stripe to retry the signed event.
                    raise CheckoutError(502, "Sandbox processing will be retried.") from None
                return "auto_error"
            # Read-only provider estimate. Even a favorable estimate is not
            # production approval; no draft or confirmation request is sent.
            fields.update(estimate(session, request, self.renderer.remote,
                                   self.checkout.stripe.webhook, stamp))
            # New price schedules must cover provider costs and estimated card
            # fees at the second, post-payment check too. Keep historical v1
            # simulation receipts compatible; they never send actual orders.
            # The provider quote can change between checkout and processing.
            if session_price_version(session) != "v1":
                checked = {**session, "metadata": {**meta, **fields}}
                if needs_attention(read_cost(checked, self.checkout.stripe.webhook)):
                    fields.update(sc_review_state="auto_error", sc_review_auto_error="cost")
                    return self.write_review(session, fields, "auto_error")
            # This adapter stores LOCAL SYNTHETIC receipts only. No Printful
            # draft transport is wired, even if a cost estimate is positive.
            if self.sandbox_directory or self.sandbox_drafts is not None:
                reason = None
                try:
                    drafts = self.local_drafts()
                    record = drafts.process(meta["sc_draft_ref"],fingerprint)
                    if record.state == "draft_verified" and drafts.verified(meta["sc_draft_ref"],fingerprint):
                        confirmation = drafts.process_confirmation(meta["sc_draft_ref"],fingerprint,record.provider_id)
                        if (confirmation.state == "submitted_verified" and
                                drafts.confirmation_verified(meta["sc_draft_ref"],fingerprint)):
                            fields["sc_review_ledger"] = "simulated_v2"
                        else:
                            reason = "storage" if confirmation.state == "queued" else "reconciliation"
                    else:
                        reason = "storage" if record.state == "queued" else "reconciliation"
                except LedgerError:
                    reason = "reconciliation"
                except (LookupUnavailable, OSError, sqlite3.Error):
                    reason = "storage"
                if reason:
                    fields.update(sc_review_state="auto_error",sc_review_auto_error=reason)
                    if state != "auto_error" or meta.get("sc_review_auto_error") != reason:
                        self.write_review(session,fields,"auto_error")
                    if user is None and reason == "storage":
                        raise CheckoutError(502,"Sandbox storage is unavailable; processing will be retried.") from None
                    return "auto_error"
            fields.update(sc_review_state="auto_ready", sc_review_hash=fingerprint,
                          sc_review_auto_error="resolved")
            return self.write_review(session, fields, "auto_ready")

    def action(self, user, sid, action, csrf):
        if (not valid_token(SESSION, sid) or action not in ACTIONS or not isinstance(csrf, str)
                or not hmac.compare_digest(csrf, self.csrf(user, sid, action))):
            raise CheckoutError(403, "Invalid owner review request.")
        if action == "auto":
            return self.auto_process(sid, user)
        if action == "recheck_cost":
            # The owner can retry a read-only estimate on an existing
            # verified sandbox receipt without creating another payment or
            # rerunning the fulfillment simulation.
            with self.lock:
                session = self.checkout.verified(sid)
                if (verified_state(session, self.checkout.stripe.webhook) != "auto_ready"
                        or self.durable_status(session, "auto_ready") == "missing"):
                    raise CheckoutError(409, "A verified sandbox draft is required to refresh costs.")
                fingerprint, request = self.plan_hash(session, with_request=True)
                if not hmac.compare_digest(session["metadata"].get("sc_review_hash", ""), fingerprint):
                    raise CheckoutError(409, "Draft details changed. No cost estimate was requested.")
                stamp = str(int(self.clock()))
                fields = estimate(session, request, self.renderer.remote,
                                  self.checkout.stripe.webhook, stamp)
                fields.update(sc_review_recheck_cost_by=user, sc_review_recheck_cost_at=stamp)
                self.write_review(session, fields, "auto_ready")
                return "cost_unavailable" if fields["sc_cost_state"] == "unavailable" else "cost_checked"
        allowed, target, _ = ACTIONS[action]
        # The deployed sandbox intentionally has one worker. All owner actions
        # are serialized here, and their states persist in Stripe across restarts.
        with self.lock:
            session = self.checkout.verified(sid)
            state = verified_state(session, self.checkout.stripe.webhook)
            if session_price_version(session) != "v1" and action in {"prepare", "approve", "ship"}:
                raise CheckoutError(409, "Use automated sandbox processing so costs are checked first.")
            if state == target:
                return target  # double-click or retried request
            if state not in allowed:
                raise CheckoutError(409, "This order is not eligible for that review action. Refresh and check its status.")
            meta = session["metadata"]
            fields = {"sc_review_state": target,
                      "sc_review_" + action + "_by": user,
                      "sc_review_" + action + "_at": str(int(self.clock()))}
            if action != "hold":
                fingerprint = self.plan_hash(session)
                if action == "prepare":
                    fields["sc_review_hash"] = fingerprint
                elif not hmac.compare_digest(meta.get("sc_review_hash", ""), fingerprint):
                    raise CheckoutError(409, "Draft details changed. Do not approve or ship this order.")
            # Metadata-only update. This cannot submit an order or charge.
            return self.write_review(session, fields, target)

    def card(self, user, session, durable=None):
        state = verified_state(session, self.checkout.stripe.webhook)
        sid = session["id"]
        reference = "sc-" + digest(sid)[:24]
        # Do not display customer details, payment credentials, client secrets,
        # or raw Stripe metadata, even within the authenticated dashboard.
        created = session.get("created")
        date = datetime.fromtimestamp(created, timezone.utc).strftime("%b %d, %Y · %H:%M UTC") if (
            type(created) is int and 0 <= created <= 4102444800) else "Date unavailable"
        badge_state = "auto_error" if durable == "missing" else state
        badge_label = LABELS[badge_state]
        if state == "auto_ready" and durable != "missing" and needs_attention(read_cost(session, self.checkout.stripe.webhook)):
            badge_state, badge_label = "auto_error", "Sandbox processed · cost review required"
        badge = f'<span class="status {esc(badge_state)}">{esc(badge_label)}</span>'
        if state == "unverified":
            return f'<article><header><div><h2>{esc(reference)}</h2><p>{esc(date)}</p></div>{badge}</header><p>Payment, shipping, or webhook verification is incomplete. Inspect this session in the Stripe sandbox. No review actions are available.</p></article>'
        items, summaries = [], []
        for item in lines_from(session):
            if item["product"] == "team-jacket":
                name = item["name"] or "No lettering"
                desc = f'Team Jacket · Black · {item["size"]} · {name}'
            else:
                desc = f'Dad Hat · {item["color"]} · Adjustable'
            label = f'{item["quantity"]} × {desc}'
            items.append(f'<li>{esc(label)}</li>')
            summaries.append(label)
        totals = session["total_details"]
        meta = session["metadata"]
        cost_html = ""
        if state == "auto_ready" or (state == "auto_error" and meta.get("sc_review_auto_error") == "cost"):
            cost = read_cost(session, self.checkout.stripe.webhook)
            if cost["state"] in {"positive", "shipping_mismatch", "no_margin"}:
                warnings = []
                if cost["shipping_difference"]:
                    warnings.append("Shipping estimate differs from the customer quote; reconcile before launch.")
                if cost["after_card_fee"] <= 0:
                    warnings.append("No positive estimated contribution after card fees; review pricing before launch.")
                components = [f'Shipping: {money(cost["shipping"])}']
                for field, label in (("subtotal", "Product subtotal"), ("digitization", "Digitization"), ("tax", "Printful tax")):
                    if field in cost["breakdown"]:
                        components.append(f'{label}: {money(cost["breakdown"][field])}')
                cost_html = (f'<div class="cost-review"><h3>Estimated fulfillment costs</h3>'
                    f'<p>Printful total: <strong>{money(cost["total"])}</strong><br>{esc(" · ".join(components))}'
                    f'<br>Remaining before Stripe fees and overhead: <strong>{signed_money(cost["remaining"])}</strong>'
                    f'<br>Estimated domestic card fee: {money(cost["card_fee_estimate"])}'
                    f'<br>Estimated contribution after card fee: <strong>{signed_money(cost["after_card_fee"])}</strong></p>'
                    f'<p>Illustrative 2.9% + $0.30 card fee; excludes other fees and overhead. Estimate only, not actual profit. {esc(" ".join(warnings))}</p></div>')
            else:
                cost_html = '<p class="cost-review">Printful fulfillment cost has not been verified. Review costs before live fulfillment.</p>'
        if state == "blocked":
            detail = ("This order contains a personalized jacket. The entire order is blocked until full-resolution "
                      "production panels are reviewed; no preview artwork may be sent for printing.")
        elif state == "auto_ready":
            detail = ("Payment, shipping and product mapping checks passed. A fulfillment request was prepared "
                      "automatically in sandbox; no order was sent and no shipment has occurred.")
            if durable == "verified":
                detail += " Local sandbox draft verified on persistent storage; duplicate creation is blocked."
                if meta.get("sc_review_ledger") == "simulated_v2":
                    detail += " Simulated submission independently verified; duplicate confirmation is blocked."
            elif durable == "missing":
                detail = ("The payment was recorded, but the local sandbox draft could not be reverified. "
                          "Investigate storage before proceeding; no draft will be recreated automatically.")
        elif state == "auto_error":
            if meta.get("sc_review_auto_error") == "cost":
                detail = ("Fulfillment simulation stopped because the latest estimated costs, card fee, "
                          "or shipping could not be covered and verified. Retry only after resolving the cost exception. "
                          "No draft or order was sent.")
            elif meta.get("sc_review_auto_error") in {"storage","reconciliation"}:
                detail = ("The local sandbox draft or submission needs reconciliation. Retry only after checking persistent storage; "
                          "an ambiguous creation or confirmation will not be repeated. No order was sent.")
            else:
                detail = ("The product mapping or provider response needs attention. Check the saved Printful product "
                          "or template, then retry. No order was sent.")
        elif state == "shipped":
            detail = "Previously completed manual shipment simulation. No order or shipment was sent."
        else:
            detail = ("Standard paid orders normally process automatically. This earlier or held order can be "
                      "processed in one step after its product mappings are rechecked.")
        actions = []
        # Keep old manual actions valid for already-open pages, but only expose
        # the single recovery action (and hold) in the new dashboard.
        for action in ("auto", "hold", "recheck_cost"):
            allowed, _, label = ACTIONS[action]
            if state in allowed and not (action == "recheck_cost" and durable == "missing"):
                if action == "auto" and state == "auto_error":
                    label = "Retry sandbox processing"
                actions.append(f'<form method="post" action="{PATH}"><input type="hidden" name="sid" value="{esc(sid)}"><input type="hidden" name="action" value="{esc(action)}"><input type="hidden" name="csrf" value="{esc(self.csrf(user, sid, action))}"><button class="{"secondary" if action in {"hold","recheck_cost"} else "primary"}">{esc(label)}</button></form>')
        history = []
        meta = session["metadata"]
        for action, (_, _, label) in ACTIONS.items():
            who, when = meta.get("sc_review_" + action + "_by"), meta.get("sc_review_" + action + "_at")
            if (who in USERS or (action == "auto" and who == "automatic")) and isinstance(when, str) and when.isdecimal() and int(when) <= 4102444800:
                stamp = datetime.fromtimestamp(int(when), timezone.utc).strftime("%b %d · %H:%M UTC")
                history.append(f'<li>{esc("Automatic sandbox processing" if action == "auto" else label)} — {esc(who.capitalize())}, {esc(stamp)}</li>')
        history_html = "<h3>Review activity</h3><ul>" + "".join(history) + "</ul>" if history else ""
        email = ("Subject: Steel Crown order received\n\n"
                 + "\n".join(summaries) + "\nMerchandise: " + money(session["amount_subtotal"])
                 + "\nShipping: " + money(totals["amount_shipping"])
                 + "\nTotal: " + money(session["amount_total"])
                 + ("\n\nYour order is ready for fulfillment." if state == "auto_ready" else "\n\nYour order is awaiting review.")
                 + " We'll send tracking when it ships."
                 + "\n\nSANDBOX PREVIEW — no email sent.")
        tracking = ("<details><summary>Shipping notification preview</summary><pre>"
                    + esc("Subject: Steel Crown order shipped\n\nReference: " + reference
                          + "\nTracking: SIMULATED-" + reference[-8:].upper()
                          + "\n\nSANDBOX PREVIEW — no shipment or email sent.") + "</pre></details>"
                    if state == "shipped" else "")
        return (f'<article><header><div><h2>{esc(reference)}</h2><p>{esc(date)}</p></div>{badge}</header>'
                f'<ul class="items">{"".join(items)}</ul><div class="totals"><div><span>Merchandise</span><strong>{money(session["amount_subtotal"])}</strong></div>'
                f'<div><span>Shipping</span><strong>{money(totals["amount_shipping"])}</strong></div>'
                f'<div><span>Test total</span><strong>{money(session["amount_total"])}</strong></div></div>'
                f'<p>{esc(detail)}</p>{cost_html}<div class="actions">{"".join(actions)}</div>{history_html}'
                f'<details><summary>Order confirmation preview</summary><pre>{esc(email)}</pre></details>{tracking}</article>')

    def page(self, user, after=None, notice=None):
        sessions, has_more = self.checkout.stripe.review_page(after)
        relevant = [s for s in sessions if (s.get("metadata") or {}).get("sc_mode") == MARKER and is_form(s)]
        attention, processed = [], []
        for session in relevant:
            state = verified_state(session, self.checkout.stripe.webhook)
            durable = self.durable_status(session,state)
            cost_exception = state == "auto_ready" and needs_attention(read_cost(session, self.checkout.stripe.webhook))
            (processed if state in {"auto_ready", "shipped"} and durable != "missing" and not cost_exception else attention).append(self.card(user, session, durable))
        cards = (('<h2>Needs attention</h2>' + "".join(attention)) if attention else "")
        cards += (('<h2>Processed</h2>' + "".join(processed)) if processed else "")
        if not cards:
            cards = '<article><h2>No shipping-aware sandbox orders on this page</h2><p>Paid orders will appear after checkout and webhook verification.</p></article>'
        pagination = '<nav><a href="' + PATH + '">Newest orders</a>'
        if has_more and sessions:
            pagination += ' <a href="' + PATH + '?' + esc(urlencode({"after": sessions[-1]["id"]})) + '">Older orders →</a>'
        pagination += '</nav>'
        msg = '<p role="status" class="notice">' + esc(NOTICES[notice]) + '</p>' if notice in NOTICES else ""
        return document("Order review", f'<header class="top"><div><p class="brand">STEEL CROWN</p><h1>Order review</h1></div><p>Signed in as {esc(user.capitalize())}</p></header>'
                        '<p class="banner"><strong>Sandbox only.</strong> Standard orders are processed automatically after verified test payment. Only exceptions need attention. No Printful orders, shipments or customer emails are sent.</p>'
                        f'<nav><a href="{ARTWORK_PATH}">Jacket artwork</a> <a href="{LIVE_READINESS_PATH}">Live store readiness</a></nav><p>Verified Stripe shipping checkouts · newest first</p>' + msg + cards + pagination)

    def live_readiness_page(self, user):
        """Read-only configuration summary; never present configuration as approval."""
        from production_runtime import approved_manifest
        from production_preflight import ProductionHold
        env = self.env
        flags = ("SHOP_LIVE_CHECKOUT", "SHOP_LIVE_WEBHOOK",
                 "SHOP_LIVE_PAYMENT_VERIFICATION", "SHOP_LIVE_FULFILLMENT")
        stripe_keys = (
            ("Restricted Stripe secret", "STRIPE_LIVE_SECRET_KEY", r"rk_live_[A-Za-z0-9_]{16,}"),
            ("Stripe publishable key", "STRIPE_LIVE_PUBLISHABLE_KEY", r"pk_live_[A-Za-z0-9_]{16,}"),
            ("Stripe account", "STRIPE_LIVE_ACCOUNT_ID", r"acct_[A-Za-z0-9]+"),
            ("Hat price", "STRIPE_LIVE_HAT_PRICE_ID", r"price_[A-Za-z0-9]+"),
            ("Hat tax classification", "STRIPE_LIVE_HAT_TAX_CODE", r"txcd_[0-9]{8}"),
            ("Webhook signing secret", "STRIPE_LIVE_WEBHOOK_SECRET", r"whsec_[A-Za-z0-9_]{12,}"),
            ("Order signing secret", "SHOP_LIVE_PLAN_SECRET", r"[a-f0-9]{64}"),
        )
        def row(label, present):
            return f'<li>{esc(label)} — <strong>{"Configured" if present else "Missing or invalid"}</strong></li>'
        stripe_rows = "".join(row(label, re.fullmatch(pattern, env.get(key, "")) is not None)
                              for label, key, pattern in stripe_keys)
        token = env.get("PRINTFUL_PRODUCTION_TOKEN", "")
        isolated = len(token) >= 20 and token not in {env.get("PRINTFUL_TOKEN"), env.get("PRINTFUL_ESTIMATE_TOKEN")}
        printful_rows = row("Separate production token", isolated) + row(
            "Production store", re.fullmatch(r"[1-9][0-9]{0,14}", env.get("PRINTFUL_PRODUCTION_STORE_ID", "")) is not None)
        try:
            colors = approved_manifest(env)
            manifest = ", ".join(sorted(colors))
        except ProductionHold:
            manifest = "None configured"
        disk = env.get("SHOP_LIVE_LEDGER_DIR", "")
        disk_ok = bool(disk and os.path.isdir(disk)
                       and os.path.ismount(os.path.dirname(os.path.realpath(disk))))
        flag_rows = "".join(f'<li>{esc(flag.removeprefix("SHOP_LIVE_").replace("_", " ").title())} — <strong>{"Enabled" if env.get(flag) == "enabled" else "Off"}</strong></li>'
                            for flag in flags)
        return document("Live store readiness",
            f'<header class="top"><div><p class="brand">STEEL CROWN</p><h1>Live store readiness</h1></div><p>Signed in as {esc(user.capitalize())}</p></header>'
            '<p class="banner"><strong>Read-only configuration check.</strong> This page cannot enable checkout, authorize payments or submit Printful orders. Configured values have not been verified by this page.</p>'
            f'<article><h2>Stripe configuration</h2><ul>{stripe_rows}</ul><p>Verify the live account, active sales tax registration, product price and restricted key permissions before the pilot.</p></article>'
            f'<article><h2>Printful and storage</h2><ul>{printful_rows}{row("Mounted production ledger directory", disk_ok)}</ul>'
            f'<p>Physical sample manifest: <strong>{esc(manifest)}</strong>. Only a physically inspected, matching sample may be approved.</p></article>'
            f'<article><h2>Live release switches</h2><ul>{flag_rows}</ul><p>The public shop remains sandbox-only. No switch can be changed here.</p></article>'
            '<article><h2>Before opening orders</h2><ol><li>Verify restricted production credentials and an active webhook.</li>'
            '<li>Inspect the hat samples and approve their exact designs.</li><li>Complete the private live checkout pilot and verify tax, actual shipping, payment, cost and fulfillment.</li>'
            '<li>Verify customer notifications, policies and exception monitoring before public release.</li></ol>'
            '<p>Personalized jackets remain blocked until production artwork and a physical sample are approved.</p></article>'
            f'<nav><a href="{PATH}">Return to orders</a> <a href="/owner/live-pilot">Live hat pilot</a></nav>')

    def artwork_page(self, user):
        verified = self.renderer.artwork_store.read() is not None
        status = "Original artwork verified and available for sandbox rendering." if verified else "Original artwork not currently stored."
        front = FrontArtworkStore(self.renderer.artwork_store.directory)
        front_status = "Original crown verified." if front.read() is not None else "Original crown not currently stored."
        persistent = os.path.ismount(self.renderer.artwork_store.directory.parent)
        storage = ("Persistent disk attached; the verified original is retained across deployments. Keep a separate backup."
                   if persistent else "Temporary storage may clear the original after a deploy or restart.")
        return document("Jacket artwork",
            f'<header class="top"><div><p class="brand">STEEL CROWN</p><h1>Jacket artwork</h1></div><p>Signed in as {esc(user.capitalize())}</p></header>'
            '<p class="banner"><strong>Sandbox only.</strong> This installs the exact reviewed back logo for Printful mockups. It does not approve production or send any orders.</p>'
            f'<article><h2>{esc(status)}</h2><p>Upload the original 3000 × 3000 PNG, Steel_Crown_Logo_150DPI.png. Only the pre-reviewed file fingerprint is accepted. {esc(storage)}</p>'
            f'<form method="post" action="{ARTWORK_PATH}" enctype="multipart/form-data"><input type="hidden" name="csrf" value="{esc(self.csrf(user,"artwork","upload"))}"><p><label for="original">Original back artwork</label></p><input id="original" type="file" name="artwork" accept="image/png,.png" required><p><button class="primary">Verify and store artwork</button></p></form></article>'
            f'<article><h2>{esc(front_status)}</h2><p>Upload the exact original 3000 × 2143 crown PNG, Steel_Crown_Crown_Only_150DPI.png. This is for full-resolution proof generation only.</p>'
            f'<form method="post" action="{FRONT_ARTWORK_PATH}" enctype="multipart/form-data"><input type="hidden" name="csrf" value="{esc(self.csrf(user,"front-artwork","upload"))}"><p><label for="front-original">Original front crown artwork</label></p><input id="front-original" type="file" name="artwork" accept="image/png,.png" required><p><button class="primary">Verify and store crown</button></p></form></article>'
            f'<nav><a href="{PATH}">Return to orders</a></nav>')

    def upload_artwork(self, user, environ, *, front=False):
        if environ.get("HTTP_ORIGIN") != ORIGIN:
            raise CheckoutError(403, "Invalid request origin.")
        length = int(environ.get("CONTENT_LENGTH") or 0)
        media = environ.get("CONTENT_TYPE", "")
        if (not 0 < length <= ARTWORK_LIMIT + 8192 or len(media) > 200
                or "\r" in media or "\n" in media
                or not media.startswith("multipart/form-data;")):
            raise CheckoutError(400, "Invalid artwork upload.")
        raw = environ["wsgi.input"].read(length)
        if len(raw) != length:
            raise CheckoutError(400, "Incomplete artwork upload.")
        # Browser-generated multipart form, bounded before parsing. No user
        # filename is ever used for storage or displayed in logs/UI.
        form = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + media.encode("ascii") + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw)
        if not form.is_multipart() or form.defects:
            raise CheckoutError(400, "Invalid artwork upload.")
        fields = {}
        for part in form.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if (part.is_multipart() or part.defects or part.get_content_disposition() != "form-data"
                    or name not in {"csrf", "artwork"} or name in fields
                    or part.get("Content-Transfer-Encoding") is not None):
                raise CheckoutError(400, "Invalid artwork upload.")
            fields[name] = part.get_payload(decode=True)
        if set(fields) != {"csrf","artwork"} or not isinstance(fields["csrf"],bytes) or not hmac.compare_digest(
                fields["csrf"], self.csrf(user,"front-artwork" if front else "artwork","upload").encode()):
            raise CheckoutError(403, "Invalid artwork upload token.")
        try:
            store = FrontArtworkStore(self.renderer.artwork_store.directory) if front else self.renderer.artwork_store
            store.save(fields["artwork"])
        except OSError:
            raise CheckoutError(503, "Private artwork storage is unavailable.") from None

    def handle(self, environ, start_response):
        headers = [("Cache-Control", "no-store, private"), ("X-Content-Type-Options", "nosniff"),
                   ("X-Frame-Options", "DENY"), ("X-Robots-Tag", "noindex, nofollow"),
                   ("Referrer-Policy", "same-origin"),
                   ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")]
        def respond(code, body, extra=()):
            data = body.encode("utf-8")
            phrases = {200:"OK",303:"See Other",400:"Bad Request",401:"Unauthorized",403:"Forbidden",
                       404:"Not Found",409:"Conflict",429:"Too Many Requests",502:"Bad Gateway",503:"Service Unavailable"}
            start_response(f"{code} {phrases.get(code, 'Error')}", headers + list(extra) +
                           [("Content-Type","text/html; charset=utf-8"), ("Content-Length",str(len(data)))])
            return [data]
        try:
            user = self.authenticate(environ.get("HTTP_AUTHORIZATION"))
            method = environ.get("REQUEST_METHOD")
            if environ.get("PATH_INFO") == LIVE_READINESS_PATH:
                if method != "GET":
                    raise CheckoutError(404, "Not found.")
                return respond(200, self.live_readiness_page(user))
            if environ.get("PATH_INFO") in {ARTWORK_PATH, FRONT_ARTWORK_PATH}:
                if method == "GET":
                    return respond(200, self.artwork_page(user))
                if method != "POST":
                    raise CheckoutError(404, "Not found.")
                self.upload_artwork(user, environ, front=environ.get("PATH_INFO")==FRONT_ARTWORK_PATH)
                return respond(303, self.artwork_page(user), [("Location",ARTWORK_PATH)])
            if method == "GET":
                raw_query = environ.get("QUERY_STRING", "")
                if len(raw_query) > 2048:
                    raise CheckoutError(400, "Invalid review page.")
                query = parse_qs(raw_query, max_num_fields=3, keep_blank_values=True)
                if set(query) - {"after", "notice", "utm_source"} or any(len(v) != 1 for v in query.values()):
                    raise CheckoutError(400, "Invalid review page.")
                # Chat clients can append a source parameter to a shared link.
                # Ignore it entirely; do not reflect, store or propagate it.
                return respond(200, self.page(user, query.get("after", [None])[0] or None,
                                              query.get("notice", [None])[0] or None))
            if method != "POST":
                raise CheckoutError(404, "Not found.")
            # Same-origin POST + keyed request token. This route never emits
            # CORS headers and is not embedded by the public storefront.
            if environ.get("HTTP_ORIGIN") != ORIGIN:
                raise CheckoutError(403, "Invalid request origin.")
            length = int(environ.get("CONTENT_LENGTH") or 0)
            if not 0 < length <= 2048 or environ.get("CONTENT_TYPE", "").split(";")[0] != "application/x-www-form-urlencoded":
                raise CheckoutError(400, "Invalid review request.")
            fields = parse_qs(environ["wsgi.input"].read(length).decode("utf-8"), max_num_fields=3, strict_parsing=True)
            if set(fields) != {"sid", "action", "csrf"} or any(len(v) != 1 for v in fields.values()):
                raise CheckoutError(400, "Invalid review request.")
            notice = self.action(user, fields["sid"][0], fields["action"][0], fields["csrf"][0])
            return respond(303, document("Review updated", '<p>Review updated.</p><a href="' + PATH + '">Return to orders</a>'),
                           [("Location", PATH + "?" + urlencode({"notice": notice}))])
        except CheckoutError as exc:
            extra = [("WWW-Authenticate", 'Basic realm="Steel Crown sandbox owner review", charset="UTF-8"')] if exc.code == 401 else []
            return respond(exc.code, document("Order review", f'<h1>Order review</h1><p>{esc(exc.message)}</p><a href="{PATH}">Return to orders</a>'), extra)
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            return respond(400, document("Order review", '<h1>Order review</h1><p>Invalid or incomplete review request.</p>'))


def document(title, body):
    # No JS, third-party assets, tracking, cookies or public-shop links.
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)} · Steel Crown</title><style>
*{{box-sizing:border-box}} :root{{color-scheme:light dark;font-family:system-ui,-apple-system,sans-serif}}
body{{margin:0;background:#f3f1ef;color:#201e1e}} main{{max-width:960px;margin:0 auto;padding:40px 24px}}
h1{{font-size:clamp(2rem,5vw,3rem);margin:3px 0}} h2{{font-size:1.05rem;margin:0;overflow-wrap:anywhere}} h3{{font-size:.95rem}}
p{{line-height:1.5}} .brand{{font-size:.75rem;font-weight:800;letter-spacing:.15em;color:#862d3c;margin:0}}
.top,article header{{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;flex-wrap:wrap}}
.banner{{padding:15px 18px;border-left:4px solid #862d3c;background:#f3e1e2;border-radius:4px}}
article{{background:#fff;border:1px solid #dcd6d2;border-radius:12px;padding:24px;margin:16px 0;box-shadow:0 2px 4px #00000009}}
article header p{{color:#68605d;margin:4px 0;font-size:.8rem}} .status{{font-size:.8rem;font-weight:700;padding:5px 10px;border-radius:6px;background:#eee8e2;color:#504536}}
.status.blocked,.status.unverified,.status.auto_error{{background:#fbe6e2;color:#8b312a}} .status.approved,.status.shipped,.status.auto_ready{{background:#ddede5;color:#245b3e}}
.cost-review{{margin:14px 0;padding:12px 14px;border:1px solid #a9a0a0;border-radius:6px}} .cost-review h3,.cost-review p{{margin:4px 0}}
.items{{padding-left:20px;line-height:1.6}} .totals{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));border-top:1px solid #dcd6d2;border-bottom:1px solid #dcd6d2;padding:12px 0;gap:8px}}
.totals span{{display:block;color:#68605d;font-size:.8rem}} .totals strong{{font-variant-numeric:tabular-nums;font-size:1.1rem}}
.actions{{display:flex;flex-wrap:wrap;gap:10px;margin:16px 0}} button{{font:inherit;font-weight:650;border-radius:6px;padding:10px 14px;cursor:pointer}}
.primary{{background:#862d3c;border:1px solid #862d3c;color:white}} .secondary{{background:transparent;border:1px solid #9d8c87;color:inherit}}
.notice{{padding:12px 16px;background:#e1ede5;color:#245b3e;border-radius:6px}}
details{{margin-top:12px}} summary{{cursor:pointer;font-weight:650}} pre{{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;font-size:.9rem;padding:12px;border:1px solid #c9c4c1;border-radius:6px}}
nav{{display:flex;justify-content:space-between;margin:24px 0}} a{{color:#862d3c;font-weight:650}}
@media(max-width:480px){{main{{padding:24px 12px}}article{{padding:16px}}.actions form,.actions button{{width:100%}}}}
@media(prefers-color-scheme:dark){{body{{background:#151417;color:#f2eeee}}article{{background:#222126;border-color:#49434a}}article header p,.totals span{{color:#bdb6bd}}.totals{{border-color:#49434a}}.banner{{background:#462a33}}.brand,a{{color:#e29da9}}.primary{{background:#a0394a;border-color:#a0394a}}.status{{background:#403b40;color:#ddd4ce}}}}
</style></head><body><main>{body}</main></body></html>"""
