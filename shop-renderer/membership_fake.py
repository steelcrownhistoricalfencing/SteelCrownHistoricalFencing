"""A stand-in for Stripe, for tests and for trying memberships without a key. Never used by the server."""
import calendar
from datetime import datetime, timezone
import json
import secrets
import time
from types import SimpleNamespace as NS

import stripe as stripe_sdk


def next_month(stamp, day):
    d = datetime.fromtimestamp(stamp, timezone.utc)
    year, month = d.year + d.month // 12, d.month % 12 + 1
    return int(d.replace(year=year, month=month, day=min(day, calendar.monthrange(year, month)[1])).timestamp())


class Thing(dict):
    def __getattr__(self, name):
        if name in self:
            return self[name]
        raise AttributeError(name)


class FakeStripe:
    def __init__(self, *, base="https://checkout.stripe.com", clock=time.time, path=None):
        self.base, self.clock, self.path = base, clock, path
        self.db = {k: {} for k in ("customers", "sessions", "subs", "invoices", "charges", "prices", "portals")}
        if path and path.exists():
            self.db = json.loads(path.read_text(encoding="utf-8"))
        table = lambda **calls: NS(**calls)
        self.v1 = table(
            prices=table(list=lambda f: self.listed("prices"), create=self.price),
            customers=table(create=lambda f, o=None: self.add("customers", "cus", card="4242", **f), update=lambda i, f: self.edit("customers", i, f)),
            checkout=NS(sessions=table(create=self.session, retrieve=lambda i: self.get("sessions", i), expire=lambda i: self.edit("sessions", i, {"status": "expired"}))),
            subscriptions=table(list=self.subs, create=self.start, update=self.change, cancel=lambda i, f=None: self.edit("subs", i, {"status": "canceled"})),
            charges=table(list=lambda f: self.listed("charges", customer=f["customer"])),
            invoices=table(list=lambda f: self.listed("invoices", subscription=f["subscription"], status=f["status"]), pay=self.pay_invoice, void_invoice=self.void),
            refunds=table(create=self.refund),
            billing_portal=NS(configurations=table(list=lambda f: self.listed("portals"), create=lambda f: self.add("portals", "bpc", **f)),
                              sessions=table(create=lambda f: Thing(url=f"{self.base}/card/{f['customer']}"))))

    def save(self):
        if self.path:
            self.path.write_text(json.dumps(self.db), encoding="utf-8")

    def add(self, table, prefix, **fields):
        thing = {"id": f"{prefix}_{secrets.token_hex(12)}", "created": int(self.clock()), "livemode": False, **fields}
        self.db[table][thing["id"]] = thing
        self.save()
        return Thing(thing)

    def get(self, table, i):
        if i not in self.db[table]:
            raise stripe_sdk.InvalidRequestError("No such object", "id")
        return Thing(self.db[table][i])

    def edit(self, table, i, fields):
        self.db[table][i].update(fields)
        self.save()
        return self.get(table, i)

    def listed(self, table, **match):
        return NS(data=[Thing(x) for x in self.db[table].values() if all(x.get(k) == v for k, v in match.items())])

    def price(self, f):
        return self.add("prices", "price", lookup_key=f["lookup_key"], unit_amount=f["unit_amount"], currency=f["currency"],
                        recurring={"interval": "month", "interval_count": 1} if "recurring" in f else None)

    def session(self, f):
        sid = "cs_test_" + secrets.token_hex(16)
        self.db["sessions"][sid] = {"id": sid, "livemode": False, "status": "open", "url": f"{self.base}/pay/{sid}", **json.loads(json.dumps(f))}
        self.save()
        return self.get("sessions", sid)

    def charge(self, customer, amount, metadata, ok=True, at=None, intent=None):
        card = self.db["customers"][customer]["card"]
        return self.add("charges", "ch", customer=customer, amount=amount, amount_refunded=0, status="succeeded" if ok else "failed", metadata=metadata, payment_intent=intent, payment_method="pm_card",
                        receipt_url="https://pay.stripe.com/receipts/example", payment_method_details={"type": "card", "card": {"brand": "visa", "last4": card}}, **({"created": int(at)} if at else {}))

    def complete(self, sid, card="4242"):
        """What happens when someone pays on Stripe's page."""
        s = self.db["sessions"][sid]
        if s["status"] != "open":
            return s
        self.db["customers"][s["customer"]]["card"] = card
        if s["mode"] == "payment":
            self.charge(s["customer"], s["line_items"][0].get("price_data", {}).get("unit_amount", 2000), s["payment_intent_data"]["metadata"], intent="pi_" + sid)
        else:
            data = s["subscription_data"]
            self.subscribe(s["customer"], data["metadata"], data.get("billing_cycle_anchor"))
        return self.edit("sessions", sid, {"status": "complete", "payment_intent": "pi_" + sid})

    def subscribe(self, customer, metadata, anchor=None, created=None):
        now = int(created or self.clock())
        day = datetime.fromtimestamp(anchor or now, timezone.utc).day
        sub = self.add("subs", "sub", customer=customer, status="active", metadata=metadata, day=day, cancel_at_period_end=False, cancel_at=None, pause_collection=None, latest_invoice=None)
        self.edit("subs", sub["id"], {"created": now, "end": anchor or next_month(now, day)})
        if not anchor:
            self.charge(customer, 6000, {}, at=now)
        return sub["id"]

    def start(self, f, options=None):
        sub = self.subscribe(f["customer"], f["metadata"], f.get("billing_cycle_anchor"))
        return self.edit("subs", sub, {"start_date": f["backdate_start_date"]} if "backdate_start_date" in f else {})

    def renew(self, sub, ok=True, at=None):
        """The next monthly charge."""
        s = self.db["subs"][sub]
        at = at or s["end"]
        if s["cancel_at_period_end"]:
            return self.edit("subs", sub, {"status": "canceled"})
        s["end"] = next_month(s["end"], s["day"])
        if not s["pause_collection"]:
            self.charge(s["customer"], 6000, {}, ok, at)
            invoice = self.add("invoices", "in", subscription=sub, status="paid" if ok else "open", next_payment_attempt=None if ok else int(at) + 4 * 86400)
            s.update(status="active" if ok else "past_due", latest_invoice=invoice["id"])
        self.save()

    def subs(self, f):
        out = []
        for s in self.db["subs"].values():
            if s["customer"] == f["customer"]:
                card = {"type": "card", "card": {"brand": "visa", "last4": self.db["customers"][s["customer"]]["card"]}}
                out.append(Thing({**s, "items": {"data": [{"current_period_end": s["end"]}]}, "default_payment_method": card, "latest_invoice": self.db["invoices"].get(s["latest_invoice"])}))
        return NS(data=out)

    def change(self, i, f):
        return self.edit("subs", i, {k: v or None if k == "pause_collection" else v for k, v in f.items()})

    def pay_invoice(self, i):
        sub = self.db["subs"][self.db["invoices"][i]["subscription"]]
        ok = self.db["customers"][sub["customer"]]["card"] != "0341"
        self.charge(sub["customer"], 6000, {}, ok)
        if not ok:
            raise stripe_sdk.CardError("Declined", None, "card_declined")
        sub["status"] = "active"
        return self.edit("invoices", i, {"status": "paid"})

    def void(self, i):
        self.db["subs"][self.db["invoices"][i]["subscription"]]["status"] = "active"
        return self.edit("invoices", i, {"status": "void"})

    def refund(self, f, options=None):
        return self.edit("charges", f["charge"], {"amount_refunded": self.db["charges"][f["charge"]]["amount"]})
