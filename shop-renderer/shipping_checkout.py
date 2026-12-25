"""Sandbox-only shipping authorization; no order API calls or live Stripe keys."""
import hashlib
import hmac
import json
import re

from checkout import CheckoutError, MARKER, cart_quote, digest, valid_token, ACCESS, session_price_version
from shipping import full_destination, METHOD

FORM_MARKER = "steel_crown_shipping_test_v1"
FORM_IDENTIFIER = "shipping_form_pazkqmdr"


def lines_from(session):
    metadata = session.get("metadata") or {}
    return [json.loads(metadata[key]) for key in sorted(metadata)
            if re.fullmatch(r"sc_line_[0-9]", key)]


def merchandise_total(session):
    """Re-derive prices from the server-owned cart, not the client or Stripe total."""
    meta = session.get("metadata") or {}
    total = cart_quote(lines_from(session), session_price_version(session))["total"]
    if (meta.get("sc_mode") != MARKER or meta.get("sc_total") != str(total)
            or session.get("currency") != "usd" or session.get("amount_subtotal") != total
            or session.get("livemode") is not False):
        raise CheckoutError(409, "Test merchandise amount mismatch.")
    return total


def address_hash(secret, sid, address):
    canonical = {k: v.casefold() for k, v in full_destination(address).items()}
    body = json.dumps([sid, canonical], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def rate_option(name, cents):
    return {"shipping_rate_data": {"type": "fixed_amount",
            "display_name": name[:100],
            "fixed_amount": {"amount": cents, "currency": "usd"}}}


def form_fields():
    return {"ui_mode": "form", "integration_identifier": FORM_IDENTIFIER,
            "shipping_address_collection": {"allowed_countries": ["US"]},
            # Required placeholder, NOT an authorized rate. Never record a
            # completed payment until a real shipping quote has been verified.
            "shipping_options": [rate_option("Shipping awaiting address", 0)]}


def is_form(session):
    return (session.get("metadata") or {}).get("sc_shipping_mode") == FORM_MARKER


def verify_form(session, secret, paid=False):
    """Unpaid status may include the placeholder; paid sessions never may."""
    try:
        total = merchandise_total(session)
        meta = session["metadata"]
        if not is_form(session) or session.get("ui_mode") != "form":
            return False
        details = session.get("total_details") or {}
        if details.get("amount_discount") != 0 or details.get("amount_tax") != 0:
            return False
        cents = details.get("amount_shipping")
        if type(cents) is not int or cents < 0 or session.get("amount_total") != total + cents:
            return False
        if not paid:
            return True
        if (meta.get("sc_shipping_cents") != str(cents)
                or not valid_token(METHOD, meta.get("sc_shipping_method"))):
            return False
        cost = session.get("shipping_cost") or {}
        if cost.get("amount_total") != cents or cost.get("amount_tax") != 0:
            return False
        collected = (session.get("collected_information") or {}).get("shipping_details") or {}
        if not isinstance(collected.get("name"), str) or not collected["name"].strip():
            return False
        return hmac.compare_digest(meta.get("sc_shipping_hash", ""),
                                 address_hash(secret, session["id"], collected.get("address")))
    except (CheckoutError, ValueError, TypeError, KeyError, AttributeError):
        return False


def update_quote(checkout, shipping, data):
    if (not isinstance(data, dict) or set(data) != {"session_id", "access_token", "shipping_details"}
            or not valid_token(ACCESS, data.get("access_token"))):
        raise CheckoutError(400, "Invalid shipping checkout request.")
    # Avoid parallel updates overwriting quotes on this single-worker test service.
    # Stripe verifies the final address independently again on the signed webhook.
    checkout.limit(status=True)
    if not checkout.shipping_lock.acquire(blocking=False):
        raise CheckoutError(429, "Shipping is being updated. Try again shortly.")
    try:
        session = checkout.verified(data["session_id"])
        metadata = session.get("metadata") or {}
        if (not is_form(session) or session.get("ui_mode") != "form"
                or session.get("status") != "open" or session.get("payment_status") != "unpaid"
                or not hmac.compare_digest(str(metadata.get("sc_access", "")), digest(data["access_token"]))):
            raise CheckoutError(403, "This shipping checkout is not available.")
        total = merchandise_total(session)
        details = data["shipping_details"]
        if not isinstance(details, dict):
            raise CheckoutError(400, "Enter a complete US shipping address.")
        address = details.get("address")
        fingerprint = address_hash(checkout.stripe.webhook, session["id"], address)
        # User-selected policy: exact Printful shipping, no markup. For this
        # pilot choose the lowest eligible USD quote, deterministically.
        rate = shipping.full_quote(lines_from(session), address, session_price_version(session))[0]
        fields = {"shipping_options": [rate_option(rate["name"], rate["amount"])],
                  "metadata": {"sc_shipping_cents": str(rate["amount"]),
                               "sc_shipping_method": rate["id"],
                               "sc_shipping_hash": fingerprint}}
        # Do not send collected_information: Stripe's form saves the address at
        # confirmation. The same request binds the authorized rate to the hash.
        updated = checkout.stripe.call("POST", "/v1/checkout/sessions/" + session["id"], fields)
        if (updated.get("id") != session["id"] or updated.get("status") != "open"
                or any((updated.get("metadata") or {}).get(k) != v for k, v in fields["metadata"].items())
                or not updated.get("shipping_options")):
            raise CheckoutError(409, "The shipping rate could not be confirmed. Try again.")
        return {"shipping_amount": rate["amount"], "total": total + rate["amount"],
                "method": rate["name"], "mode": "test_only"}
    finally:
        checkout.shipping_lock.release()
