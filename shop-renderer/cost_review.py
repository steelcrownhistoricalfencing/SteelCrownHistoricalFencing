"""Read-only Printful estimate for verified sandbox draft candidates.

Never dispatch the draft request or submit an order. Only estimates, not a
guarantee of actual Printful charges or net profit. No customer contact fields
are passed to the estimator or stored in the resulting metadata.
"""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import hmac
import json

AMOUNT = re.compile(r"[0-9]{1,7}(?:\.[0-9]{1,2})?")
FIELDS = ("sc_cost_state", "sc_cost_total", "sc_cost_shipping", "sc_cost_at")
BREAKDOWN = ("subtotal", "digitization", "tax")


def card_fee_estimate(total):
    """Illustrative standard US domestic online card pricing, not actual fees."""
    return (total * 29 + 500) // 1000 + 30


def cents(value):
    if type(value) not in (str, int, float):
        raise ValueError("Invalid USD amount")
    try:
        if type(value) is float:
            # Printful sometimes returns binary floating-point artifacts such
            # as 4.690000000000001. Accept only tiny deviations from a cent,
            # never ordinary sub-cent values, nonfinite or excessive amounts.
            amount = Decimal(str(value))
            if not amount.is_finite() or not 0 <= amount < 10000000:
                raise ValueError("Invalid USD amount")
            nearest = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if abs(amount - nearest) > Decimal("0.0000001") or nearest >= 10000000:
                raise ValueError("Invalid USD amount")
            return int(nearest * 100)
        if not AMOUNT.fullmatch(str(value)):
            raise ValueError("Invalid USD amount")
        return int(Decimal(str(value)) * 100)
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid USD amount") from None


def signature(session_id, fields, secret):
    values = [session_id, *(fields.get(field, "") for field in FIELDS)]
    # Preserve earlier signed estimates. New breakdowns are bound to a
    # versioned signature; deleting or altering the breakdown fails validation.
    details = fields.get("sc_cost_breakdown", "")
    version = "v2" if details else "v1"
    if details:
        values.append(details)
    body = json.dumps(values, separators=(",", ":"))
    return hmac.new(secret.encode(), ("cost:" + version + ":" + body).encode(), hashlib.sha256).hexdigest()


def estimate(session, draft, remote, secret, stamp):
    """Use the exact checked items and shipping method; never send contacts."""
    fields = {"sc_cost_state": "unavailable", "sc_cost_total": "",
              "sc_cost_shipping": "", "sc_cost_at": str(stamp), "sc_cost_breakdown": ""}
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
        breakdown = {key: cents(costs[key]) for key in BREAKDOWN if costs.get(key) is not None}
        if any(value > total for value in breakdown.values()):
            raise ValueError("Unexpected cost breakdown")
        fields.update(sc_cost_state=state, sc_cost_total=str(total),
                      sc_cost_shipping=str(shipping),
                      sc_cost_breakdown=json.dumps(breakdown, separators=(",", ":"), sort_keys=True))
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
        breakdown = json.loads(meta.get("sc_cost_breakdown") or "{}")
        if (not isinstance(breakdown, dict) or set(breakdown) - set(BREAKDOWN)
                or any(type(value) is not int or not 0 <= value <= total for value in breakdown.values())):
            raise ValueError()
        remaining = session["amount_total"] - total
        fee = card_fee_estimate(session["amount_total"])
        return {"state": state, "total": total, "shipping": shipping,
                "remaining": remaining, "breakdown": breakdown,
                "card_fee_estimate": fee, "after_card_fee": remaining - fee,
                "shipping_difference": shipping - session["total_details"]["amount_shipping"]}
    except (KeyError, TypeError, ValueError):
        return {"state": "not_checked"}


def needs_attention(cost):
    # The sandbox receipt may be complete while a future real order would
    # need intervention. Require verified matching shipping and cost coverage.
    return cost.get("state") != "positive" or cost.get("after_card_fee", -1) <= 0
