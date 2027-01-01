"""Try memberships on this computer only: python membership_local.py

With MEMBERSHIP_STRIPE_TEST_KEY in ~/.steelcrown/keys.env it uses Stripe's test
mode. Without it, a practice stand-in for Stripe with sample people is used.
Emails are never sent. They appear at http://localhost:8766/inbox.
"""
from html import escape
from pathlib import Path
import re
import sys
import time
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from membership import Membership
from membership_billing import MARKER
from membership_fake import FakeStripe, next_month
import membership_pages as pages

HOME = Path.home() / ".steelcrown"
SAMPLES = (("Rowan Hale", 16, "4242"), ("Mina Okafor", 2, "0341"), ("Theo Lindqvist", 25, "6789"), ("Priya Raman", 1, "5512"), ("Caleb Whitaker", 20, "1881"),
           ("Jun Park", 13, "7030"), ("Elena Marsh", 8, "3344"), ("Silas Boone", 18, "2205"), ("Noor Haddad", 23, "3320"), ("Dominic Reyes", 6, "6127"))


class Server(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def key():
    path = HOME / "keys.env"
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    return next((line.split("=", 1)[1].strip().strip("\"'") for line in lines if line.startswith("MEMBERSHIP_STRIPE_TEST_KEY=")), "")


def seed(app, fake):
    """Sample people who joined over the last few months."""
    now = int(time.time())
    for i, (name, days, card) in enumerate(SAMPLES):
        email = name.split()[0].lower() + "@example.com"
        customer = fake.add("customers", "cus", email=email, card=card)["id"]
        start = now - days * 86400
        months = 1 + i % 4
        for _ in range(months):
            start = next_month(start - 62 * 86400, pages.local(start).day)
        sub = fake.subscribe(customer, {MARKER: "monthly"}, created=start)
        while fake.db["subs"][sub]["end"] <= now:
            due = fake.db["subs"][sub]["end"]
            fake.renew(sub, ok=name != "Mina Okafor" or next_month(due, 28) <= now, at=due)
        if name == "Mina Okafor":
            fake.edit("invoices", fake.db["subs"][sub]["latest_invoice"], {"next_payment_attempt": now + 2 * 86400}) if fake.db["subs"][sub]["latest_invoice"] else None
        if name == "Jun Park":
            fake.change(sub, {"pause_collection": {"behavior": "void", "resumes_at": now + 20 * 86400}})
        if name == "Silas Boone":
            fake.change(sub, {"cancel_at_period_end": True})
        person = app.store.add_person(name, email, customer)
        app.store.update(person["id"], waiver=int(name != "Dominic Reyes"), spond=int(name != "Priya Raman"))
        app.store.run("UPDATE people SET created=? WHERE id=?", start, person["id"])
        app.billing.sync(person["id"])
    for name, card, days in (("Lena Fisk", "5150", (52, 17, 3)), ("Owen Pratt", "8080", (10,))):
        email = name.split()[0].lower() + "@example.com"
        customer = fake.add("customers", "cus", email=email, card=card)["id"]
        for d in days:
            fake.charge(customer, 2000, {MARKER: "drop_in"}, at=now - d * 86400)
        person = app.store.add_person(name, email, customer)
        app.store.update(person["id"], waiver=1, spond=1)
        app.store.run("UPDATE people SET created=? WHERE id=?", now - days[0] * 86400, person["id"])
        app.billing.sync(person["id"])
    app.store.new_link("join", "Harper Voss", "harper@example.com")
    app.store.new_link("drop-in", "Lena Fisk", "lena@example.com")


def build(directory, port, *, stripe_key="", samples=True):
    """(app, WSGI function, inbox)"""
    base, inbox = f"http://localhost:{port}", []
    directory.mkdir(parents=True, exist_ok=True)
    fake = None if stripe_key else FakeStripe(base=base + "/practice", path=directory / "practice.json")
    env = {"MEMBERSHIP_STRIPE_TEST_KEY": stripe_key, "MEMBERSHIP_DATA_DIR": str(directory), "MEMBERSHIP_BASE_URL": base, "SHOP_MAIL_USER": "practice@example.com", "SHOP_MAIL_PASSWORD": "practice", "MEMBERSHIP_HEMA_RATINGS": "on"}
    app = Membership(env, client=fake, send=lambda user, password, m: inbox.insert(0, (time.time(), m["To"], m["Subject"], m.get_body(("html",)).get_content())))
    new = not (directory / "members.sqlite3").exists()
    app.billing.set_up()
    if fake and new and samples:
        seed(app, fake)

    def practice(path, method, reply):
        kind, item = path.split("/")[2:4]
        if method == "GET":
            title = "Practice payment" if kind == "pay" else "Practice: change card"
            return reply(pages.page(title, f'<h1>{title}</h1><form class="panel gap" method="post"><p>Stripe\'s secure payment page opens here in the real version. Nothing is charged.</p><button class="main">Pretend to {"pay" if kind == "pay" else "save a new card"}</button></form>', narrow=True))
        if kind == "pay":
            session = fake.complete(item)
            return reply("", session["success_url"].replace("{CHECKOUT_SESSION_ID}", item))
        fake.edit("customers", item, {"card": "4242"})
        return reply("", base + "/account?notice=card")

    def serve(environ, start_response):
        path = environ["PATH_INFO"]
        def reply(body, to=None):
            data = body.replace(pages.BANNER, pages.TEST_BANNER).encode()
            start_response("303 See Other" if to else "200 OK", [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data)))] + ([("Location", to)] if to else []))
            return [data]
        if app.handles(path):
            return app.handle(environ, start_response)
        if fake and re.fullmatch(r"/practice/(pay|card)/\w+", path):
            return practice(path, environ["REQUEST_METHOD"], reply)
        if path == "/inbox":
            cards = "".join(f'<section class="panel gap"><p class="soft sm">To {escape(to)}, {time.strftime("%I:%M %p", time.localtime(at)).lstrip("0")}</p><h2>{escape(subject)}</h2>'
                            f'<iframe title="{escape(subject)}" sandbox="allow-top-navigation-by-user-activation" style="width:100%;height:560px;border:0;border-radius:8px" srcdoc="{escape(html.replace("<head>", "<head><base target=_top>", 1))}"></iframe></section>' for at, to, subject, html in inbox)
            return reply(pages.page("Practice inbox", '<div><h1>Practice inbox</h1><p class="soft" style="margin-top:8px">Emails the system would send. Nothing really goes out.</p></div>' + (cards or '<p class="soft">No emails yet.</p>'), narrow=True))
        return reply("", base + "/club")
    return app, serve, inbox


def main(port=8766):
    stripe_key = key()
    app, serve, _ = build(HOME / ("membership-test" if stripe_key else "membership-practice"), port, stripe_key=stripe_key)
    if "--new-admin" in sys.argv or not app.store.rows("SELECT id FROM admins"):
        print(f"Set up your login: {app.base}/club/setup/{app.store.new_token('admin', 'chris@example.com', 'Chris')}")
    app.start()
    with make_server("127.0.0.1", port, serve, server_class=Server, handler_class=Quiet) as server:
        print(f"{'Stripe test mode' if stripe_key else 'Practice mode'}. Dashboard: {app.base}/club  Emails: {app.base}/inbox", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
