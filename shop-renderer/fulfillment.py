"""Build an in-memory sandbox review plan. This module cannot submit an order."""
import re
from checkout import CheckoutError, digest
from shipping import HAT_EXTERNAL_ID, HAT_VARIANTS, full_destination, positive_id
from shipping_checkout import lines_from, verify_form


def draft_review(session, stripe_webhook_secret, renderer):
    """Prepare a candidate payload from a verified paid *test* session.

    No order, file upload, confirmation, local persistence or customer email
    is performed. Caller must retrieve the session through trusted Stripe API,
    not accept a browser-supplied object. Never log or expose this payload.
    """
    if (session.get("livemode") is not False or session.get("status") != "complete"
            or session.get("payment_status") != "paid"
            or not verify_form(session, stripe_webhook_secret, paid=True)):
        raise CheckoutError(409, "Only verified paid sandbox shipping sessions qualify for draft review.")
    lines = lines_from(session)
    reference = "sc-" + digest(session["id"])[:24]
    if any(line["product"] == "team-jacket" and line["name"] for line in lines):
        # Block the entire mixed order. Temporary render panels and preview
        # IDs are never production art; no partial fulfillment of hats.
        return {"reference": reference, "state": "blocked_jacket_production_art",
                "payload": None, "sandbox_only": True}
    hats = [line for line in lines if line["product"] == "dad-hat"]
    jackets = [line for line in lines if line["product"] == "team-jacket"]
    ids = {}
    if hats:
        synced = renderer.remote("GET", "/store/products/@" + HAT_EXTERNAL_ID)
        if synced.get("sync_product", {}).get("external_id") != HAT_EXTERNAL_ID:
            raise CheckoutError(409, "Hat synchronization needs review.")
        for variant in synced.get("sync_variants", []):
            color = HAT_VARIANTS.get(variant.get("external_id"))
            if (color and variant.get("synced") is True and not variant.get("is_ignored")
                    and positive_id(variant.get("id")) and positive_id(variant.get("variant_id"))):
                if color in ids:
                    raise CheckoutError(409, "Duplicate synchronized hat variant.")
                ids[color] = variant["id"]
        if any(line["color"] not in ids for line in hats):
            raise CheckoutError(409, "Selected hat is not synchronized for review.")
    template_id, variants = None, {}
    if jackets:
        # For an unnamed jacket only, use Printful's saved template directly.
        # Never substitute this template for a customer's personalized name.
        template_id, variants = renderer.review_template()
        if not positive_id(template_id) or any(not positive_id(variants.get(line["size"])) for line in jackets):
            raise CheckoutError(409, "Selected jacket template or size needs review.")
    items = []
    for line in lines:
        if line["product"] == "dad-hat":
            items.append({"sync_variant_id":ids[line["color"]], "quantity":line["quantity"]})
        else:
            items.append({"product_template_id":template_id, "variant_id":variants[line["size"]],
                          "quantity":line["quantity"]})
    details = session["collected_information"]["shipping_details"]
    recipient = full_destination(details["address"])
    recipient["name"] = details["name"].strip()
    if not 1 <= len(recipient["name"]) <= 160:
        raise CheckoutError(409, "Shipping recipient needs review.")
    email = (session.get("customer_details") or {}).get("email")
    if isinstance(email, str) and len(email) <= 254 and re.fullmatch(r"[^\s@]+@[^\s@]+", email):
        recipient["email"] = email
    return {"reference": reference, "state": "template_art_review_required" if jackets else "hat_art_review_required", "sandbox_only": True,
            "payload": {"external_id": reference, "recipient": recipient,
                        "shipping": session["metadata"]["sc_shipping_method"],
                        "items": items}}
