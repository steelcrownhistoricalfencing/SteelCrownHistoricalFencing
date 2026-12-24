"""Read-only Printful estimate for verified sandbox draft candidates.

Never dispatch the draft request or submit an order. Only estimates, not a
guarantee of actual Printful charges or net profit. No customer contact fields
are passed to the estimator or stored in the resulting metadata.
"""
import re
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json

AMOUNT = re.compile(r"[0-9]{1,7}(?:\.[0-9]{1,2})?")
FIELDS = ("sc_cost_state", "sc_cost_total", "sc_cost_shipping", "sc_cost_at")


def cents(value):
    if type(value) not in (str, int, float) or not AMOUNT.fullmatch(str(value)):
        raise ValueError("Invalid USD amount")
    try:
        return int(Decimal(str(value)) * 100)
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid USD amount") from None


def signature(session_id, fields, secret):
    body = json.dumps([session_id, *(fields.get(field, "") for field in FIELDS)],
                      separators=(",", ":"))
    return hmac.new(secret.encode(), ("cost:v1:" + body).encode(), hashlib.sha256).hexdigest()


def estimate(session, draft, remote, secret, stamp):
    """Use the exact checked items and shipping method; never send contacts."""
    fields = {"sc_cost_state": "unavailable", "sc_cost_total": "",
              "sc_cost_shipping": "", "sc_cost_at": str(stamp)}
    try:
        payload = draft["payload"]
        # This is a cost quote, not an order. Substitute a generic recipient;
        # address fields were already validated for the Printful shipping rate.
        recipient = {key: value for key, value in payload["recipient"].items()
                     if key in {"country_code", "state_code", "zip", "city", "address1", "address2"}}
        recipient["name"] = "Sandbox estimate"
        result = remote("POST", "/orders/estimate-costs", {
            "recipient": recipient, "shipping": payload["shipping"],
            "items": payload["items"]})
        costs = result["costs"]
        if costs["currency"] != "USD":
            raise ValueError("Unexpected currency")
        total, shipping = cents(costs["total"]), cents(costs["shipping"])
        if total <= 0 or shipping > total:
            raise ValueError("Unexpected costs")
        if total >= session["amount_total"]:
            state = "no_margin"
        elif shipping != session["total_details"]["amount_shipping"]:
            state = "shipping_mismatch"
        else:
            state = "positive"
        fields.update(sc_cost_state=state, sc_cost_total=str(total),
                      sc_cost_shipping=str(shipping))
    except Exception:
        # Scope missing, transient provider error or invalid response. Never
        # invent costs, leak provider content or block the sandbox simulation.
        pass
    fields["sc_cost_sig"] = signature(session["id"], fields, secret)
    return fields


def read_cost(session, secret):
    """Return only a verified, bounded estimate or an explicit unknown state."""
    meta = session.get("metadata") or {}
    sig = meta.get("sc_cost_sig", "")
    if not isinstance(sig, str) or not hmac.compare_digest(sig, signature(session["id"], meta, secret)):
        return {"state": "not_checked"}
    state = meta.get("sc_cost_state")
    if state == "unavailable":
        return {"state": state}
    try:
        if state not in {"positive", "shipping_mismatch", "no_margin"}:
            raise ValueError()
        total, shipping = (meta[field] for field in ("sc_cost_total", "sc_cost_shipping"))
        if not all(isinstance(x, str) and re.fullmatch(r"[0-9]{1,9}", x) for x in (total, shipping)):
            raise ValueError()
        total, shipping = int(total), int(shipping)
        if total <= 0 or shipping > total:
            raise ValueError()
        return {"state": state, "total": total, "shipping": shipping,
                "remaining": session["amount_total"] - total}
    except (KeyError, TypeError, ValueError):
        return {"state": "not_checked"}
