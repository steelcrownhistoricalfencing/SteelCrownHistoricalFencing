"""Pure, fail-closed payment/cost gate for a future live fulfillment adapter.

No API access, no order submission, no refund. This is not wired to sandbox or
live HTTP routes. Inputs must be independently retrieved server-side using
the intended Stripe account and verified Printful draft, not browser payloads.
Only USD, exclusive-tax, single paid card Checkout Sessions are contemplated.
"""
from dataclasses import dataclass

from cost_review import cents


class ProductionHold(ValueError):
    """Generic safe reason; never logs a customer or payment identifier."""


@dataclass(frozen=True)
class Contribution:
    collected: int
    customer_tax: int
    actual_payment_fee: int
    printful_total: int
    remaining: int


def _require(condition, reason):
    if condition is not True:
        raise ProductionHold(reason)


def _money(value):
    _require(type(value) is int and 0 <= value < 10**9, "Invalid payment amount.")
    return value


def _identifier(value, prefix):
    return isinstance(value, str) and value.startswith(prefix) and value[len(prefix):].isalnum()


def verify_production_contribution(session, draft_costs, *, expected_merchandise,
                                   expected_shipping, registration_verified,
                                   min_contribution=1):
    """Validate actual captured Stripe funds vs tax, fees, exact draft cost.

    Expected amounts are derived from the server-owned immutable order plan;
    the caller must verify the signed session, exact recipient/mapping,
    availability, taxes/registration, and draft costs immediately before any
    provider confirmation. A positive result alone never authorizes an order.
    Pending balance transactions may establish a calculated fee, but are not
    cash in the bank; maintain sufficient available working capital separately.
    """
    try:
        _require(registration_verified is True, "Tax registration not verified.")
        _require(session["livemode"] is True and _identifier(session["id"],"cs_live_")
                 and session["status"] == "complete" and session["payment_status"] == "paid"
                 and session["mode"] == "payment" and session["currency"] == "usd",
                 "Live payment not verified.")
        automatic_tax = session["automatic_tax"]
        _require(automatic_tax["enabled"] is True and automatic_tax["status"] == "complete",
                 "Tax calculation not verified.")
        total = _money(session["amount_total"])
        subtotal = _money(session["amount_subtotal"])
        details = session["total_details"]
        tax = _money(details["amount_tax"])
        shipping = _money(details["amount_shipping"])
        _require(_money(details["amount_discount"]) == 0
                 and subtotal == _money(expected_merchandise)
                 and shipping == _money(expected_shipping)
                 and total == subtotal + shipping + tax and subtotal > 0,
                 "Order totals do not reconcile.")
        intent = session["payment_intent"]
        _require(intent["livemode"] is True and intent["object"] == "payment_intent"
                 and _identifier(intent["id"],"pi_") and intent["status"] == "succeeded"
                 and intent["currency"] == "usd" and _money(intent["amount"]) == total
                 and _money(intent["amount_received"]) == total,
                 "Captured payment does not reconcile.")
        charge = intent["latest_charge"]
        _require(charge["livemode"] is True and charge["object"] == "charge"
                 and _identifier(charge["id"],"ch_") and charge["payment_intent"] == intent["id"]
                 and charge["currency"] == "usd" and charge["status"] == "succeeded"
                 and charge["paid"] is True and charge["captured"] is True
                 and charge["disputed"] is False and charge["refunded"] is False
                 and _money(charge["amount_refunded"]) == 0
                 and _money(charge["amount"]) == total and _money(charge["amount_captured"]) == total
                 and charge["payment_method_details"]["type"] == "card",
                 "Charge is not an eligible undisputed captured card payment.")
        balance = charge["balance_transaction"]
        _require(balance["object"] == "balance_transaction" and _identifier(balance["id"],"txn_")
                 and balance["type"] in {"charge", "payment"} and balance["currency"] == "usd"
                 and balance["source"] == charge["id"] and balance["status"] in {"pending","available"}
                 and _money(balance["amount"]) == total,
                 "Actual payment fee has not reconciled.")
        fee, net = _money(balance["fee"]), _money(balance["net"])
        _require(net == total - fee, "Actual payment fee has not reconciled.")
        _require(draft_costs["currency"] == "USD", "Unexpected fulfillment currency.")
        pf_total, pf_shipping = cents(draft_costs["total"]), cents(draft_costs["shipping"])
        _require(pf_total > 0 and pf_shipping <= pf_total and pf_shipping == shipping,
                 "Final shipping cost does not reconcile.")
        remaining = net - tax - pf_total
        # No negative margin, even if a caller attempts to reduce the floor.
        _require(min_contribution == _money(min_contribution) and min_contribution >= 1
                 and remaining >= min_contribution, "Final costs exceed allowed contribution.")
        return Contribution(total,tax,fee,pf_total,remaining)
    except ProductionHold:
        raise
    except (KeyError, TypeError, AttributeError, ValueError):
        raise ProductionHold("Payment or final fulfillment cost is incomplete.") from None
