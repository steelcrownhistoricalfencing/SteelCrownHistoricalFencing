"""Order emails: customer confirmation and tracking, owner alerts for stuck orders.

Off until SHOP_MAIL_USER and SHOP_MAIL_PASSWORD (a Gmail app password) are set.
Runs on the order queue's thread, after order work. A mail failure never affects
an order. Names, addresses and emails are read from Stripe when sending; only
the Stripe session ID and which messages were sent are stored.
"""
from email.message import EmailMessage
import logging
import re
import smtplib
import time
from urllib.parse import urlsplit

from checkout import digest
from public_hats import CONTACT, JACKET_STATUS, STATUS_PATH, PublicHats
from owner_review import ORIGIN

EMAIL = re.compile(r"[^\s@<>,;\x00-\x1f\x7f]+@[^\s@<>,;\x00-\x1f\x7f]+\.[^\s@<>,;\x00-\x1f\x7f]+")
STUCK = ("review_required", "reconcile_required")
TRACK_EVERY = 3600
TRACK_FOR = 60 * 86400
RETRY = 600


def gmail(user, password, message):
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
        server.login(user, password)
        server.send_message(message)


def money(cents):
    return f"${cents / 100:,.2f}"


def describe(line):
    if line["product"] == "team-jacket":
        name = f', "{line["name"]}" on the back' if line.get("name") else ""
        return f'{line["quantity"]} x Steel Crown Team Jacket, size {line["size"]}{name}'
    return f'{line["quantity"]} x Steel Crown Dad Hat, {line["color"]}'


def tracking_links(order):
    """(shipment ID, https tracking URL) for each shipment Printful reports."""
    links = []
    for shipment in (order.get("shipments") or [])[:10]:
        url = shipment.get("tracking_url") or ""
        parsed = urlsplit(url)
        if shipment.get("id") and parsed.scheme == "https" and parsed.hostname and not re.search(r"\s", url):
            links.append((str(shipment["id"]), url))
    return links


class OrderMail:
    def __init__(self, env, ledger, reader, provider, *, send=gmail, clock=time.time):
        self.env, self.ledger, self.reader, self.provider = env, ledger, reader, provider
        self.send, self.clock = send, clock
        self.next = {}
        with ledger.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS order_mail(session_id TEXT NOT NULL,
                kind TEXT NOT NULL, sent_at INTEGER NOT NULL, PRIMARY KEY(session_id, kind))""")

    def enabled(self):
        return bool(EMAIL.fullmatch(self.env.get("SHOP_MAIL_USER", "")) and self.env.get("SHOP_MAIL_PASSWORD"))

    def _message(self, to, subject, body):
        message = EmailMessage()
        message["From"] = f'Steel Crown Historical Fencing <{self.env["SHOP_MAIL_USER"]}>'
        message["To"], message["Subject"] = to, subject
        message["Reply-To"] = CONTACT
        message.set_content(body)
        self.send(self.env["SHOP_MAIL_USER"], self.env["SHOP_MAIL_PASSWORD"], message)

    def _sent(self, sid, kind):
        with self.ledger.transaction() as db:
            db.execute("INSERT OR IGNORE INTO order_mail VALUES (?,?,?)", (sid, kind, int(self.clock())))

    def _status_link(self, sid, jacket):
        with self.ledger.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS public_hat_checkouts(
                nonce TEXT PRIMARY KEY, created_at INTEGER NOT NULL, session_id TEXT UNIQUE)""")
            row = db.execute("SELECT nonce FROM public_hat_checkouts WHERE session_id=?", (sid,)).fetchone()
        if not row:
            return ""
        path = JACKET_STATUS if jacket else STATUS_PATH
        return f"{ORIGIN}{path}?token={PublicHats.status_token(self.reader.secret, row[0])}"

    def _owner(self, sid, stuck):
        order = self.reader.mail_details(sid)
        reference = "sc-" + digest("live:" + sid)[:24]
        items = "\n".join(describe(line) for line in order["lines"])
        if stuck:
            subject = "ACTION NEEDED: a paid order is stuck"
            intro = ("A customer has paid, but the store could not finish sending the order to Printful. "
                     "The store has stopped taking new orders until this is fixed.\n\n"
                     "Check the order in Printful and the payment in Stripe before doing anything. "
                     "Do not create a second order by hand unless Printful has none with this reference.")
        else:
            subject = "New Steel Crown order"
            intro = "A customer has paid. The store sends the order to Printful by itself, so you don't need to do anything."
        self._message(CONTACT, subject, f"{intro}\n\n{items}\nPaid: {money(order['total'])}\n"
                      f"Printful reference: {reference}\nStripe checkout: {sid}\n")

    def _customer(self, sid):
        order = self.reader.mail_details(sid)
        if not EMAIL.fullmatch(order["email"]):
            return
        link = self._status_link(sid, order["jacket"])
        self._message(order["email"], "Your Steel Crown order", (
            "Thank you for your order!\n\n" + "\n".join(describe(line) for line in order["lines"])
            + f"\nTotal paid: {money(order['total'])}\n\n"
            "Everything is made to order, so it takes a little time before it ships. "
            "We'll email you a tracking link when it's on its way.\n\n"
            + (f"Check your order here at any time:\n{link}\n\n" if link else "")
            + f"Questions, or something not right? Reply to this email.\n\nSteel Crown Historical Fencing\n"))

    def _tracking(self, sid, already):
        """True when every shipment is mailed and Printful has finished the order."""
        reference = "sc-" + digest("live:" + sid)[:24]
        order = self.provider.lookup(reference)
        if not order or order.get("external_id") != reference:
            return False
        new = [(i, url) for i, url in tracking_links(order) if "shipped:" + i not in already]
        if new:
            details = self.reader.mail_details(sid)
            link = self._status_link(sid, details["jacket"])
            for shipment, url in new:
                if EMAIL.fullmatch(details["email"]):
                    self._message(details["email"], "Your Steel Crown order has shipped",
                        f"Good news, your order is on its way!\n\nTrack it here:\n{url}\n\n"
                        + (f"Order details:\n{link}\n\n" if link else "")
                        + "It can take a day before the carrier shows any updates.\n\nSteel Crown Historical Fencing\n")
                self._sent(sid, "shipped:" + shipment)
        return order.get("status") == "fulfilled" and bool(tracking_links(order))

    def _due(self):
        now = int(self.clock())
        with self.ledger.transaction() as db:
            orders = db.execute("SELECT session_id, state FROM live_payment_queue").fetchall()
            sent = {}
            for sid, kind, at in db.execute("SELECT session_id, kind, sent_at FROM order_mail"):
                sent.setdefault(sid, {})[kind] = at
        for sid, state in orders:
            done = sent.get(sid, {})
            wanted = []
            if state in STUCK and "stuck" not in done:
                wanted.append("stuck")
            wanted += [k for k in ("customer", "owner") if k not in done]
            if (state == "submitted_verified" and "customer" in done and "finished" not in done
                    and now - done["customer"] < TRACK_FOR):
                wanted.append("tracking")
            for kind in wanted:
                if self.next.get((sid, kind), 0) <= now:
                    return sid, kind, done
        return None

    def run_one(self):
        due = self._due() if self.enabled() else None
        if due is None:
            return False
        sid, kind, done = due
        try:
            if kind == "tracking":
                self.next[sid, kind] = int(self.clock()) + TRACK_EVERY
                if self._tracking(sid, done):
                    self._sent(sid, "finished")
                return True
            if kind == "customer":
                self._customer(sid)
            else:
                self._owner(sid, kind == "stuck")
            self._sent(sid, kind)
        except Exception as error:
            # Never log addresses, order content or credentials.
            self.next[sid, kind] = int(self.clock()) + RETRY
            logging.getLogger(__name__).warning("Order email will be retried (%s).", type(error).__name__)
        return True
