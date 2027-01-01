"""Memberships end to end against a stand-in Stripe. Synthetic people, no network."""
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
import logging
from pathlib import Path
import re
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from PIL import Image
import stripe

from checkout import CheckoutError
from membership import WEBHOOK, Membership, PrivateLog
from membership_admin import main as admin_command
from membership_billing import live_problems, month_start
from membership_fake import FakeStripe
import membership_albums as google
import membership_ratings as hema
from membership_store import Store, open_backup

BASE, WHSEC = "https://shop.example", "whsec_fake"


def at(*parts):
    return int(datetime(*parts, tzinfo=timezone.utc).timestamp())


class Browser:
    def __init__(self, app):
        self.app, self.jar, self.html = app, {}, ""

    def __call__(self, path, fields=None, *, origin=BASE, raw=None, kind="application/x-www-form-urlencoded", headers=None):
        path = path.removeprefix(BASE)
        path, _, query = path.partition("?")
        body = raw if raw is not None else urlencode(fields).encode() if fields is not None else b""
        env = {"PATH_INFO": path, "QUERY_STRING": query, "REQUEST_METHOD": "GET" if fields is None and raw is None else "POST", "CONTENT_LENGTH": str(len(body)), "CONTENT_TYPE": kind,
               "HTTP_ORIGIN": origin, "HTTP_COOKIE": "; ".join(f"{k}={v}" for k, v in self.jar.items()), "wsgi.input": io.BytesIO(body), **(headers or {})}
        out = {}
        self.html = b"".join(self.app.handle(env, lambda s, h: out.update(status=int(s[:3]), headers=h))).decode("utf-8", "replace")
        self.headers, self.to = dict(out["headers"]), dict(out["headers"]).get("Location", "")
        for name, value in out["headers"]:
            if name == "Set-Cookie":
                self.cookie = value
                k, v = value.split(";")[0].split("=", 1)
                self.jar[k] = v
        return out["status"]

    def post(self, path, **fields):
        """Submit a form on the page currently open, using its security token."""
        token = re.search(r'name="csrf" value="([^"]+)"', self.html)
        return self(path, {"csrf": token[1] if token else "", **fields})


class MembershipTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.now, self.sent, self.dir = at(2027, 1, 12, 17), [], temp.name
        self.fake = FakeStripe(clock=lambda: self.now)
        self.env = {"MEMBERSHIP_DATA_DIR": temp.name, "MEMBERSHIP_BASE_URL": BASE, "MEMBERSHIP_STRIPE_TEST_WEBHOOK_SECRET": WHSEC, "SHOP_MAIL_USER": "club@example.com", "SHOP_MAIL_PASSWORD": "x"}
        self.app = Membership(self.env, client=self.fake, clock=lambda: self.now, background=False, send=self.keep)
        self.app.billing.set_up()
        self.store = self.app.store

    def keep(self, user, password, m):
        self.files = [part.get_content() for part in m.iter_attachments()]
        self.sent.append((m["To"], m["Subject"], m.get_body(("plain",)).get_content()))

    def invite(self, kind="join", name="Example Fencer", email="fencer@example.com", first=None):
        return self.app.link_url(self.store.new_link(kind, name, email, first))

    def buy(self, kind="join", **who):
        """(signed-in browser, person)"""
        first, email = who.pop("first", None), who.get("email", "fencer@example.com")
        known = self.store.person_by("email", email)
        name = who.get("name", "Example Fencer")
        b = Browser(self.app)
        self.assertEqual(b(self.invite(kind, first=first, **who), {"name": name}), 303, b.html)
        sid = b.to.rsplit("/", 1)[1]
        self.fake.complete(sid)
        self.assertEqual(b("/done?session=" + sid), 200 if known else 303, b.html)
        if known:  # Paying never opens an account that already existed.
            self.back(b, known)
        b(b.to or "/account")
        return b, self.store.person_by("email", email)

    def sub(self, person):
        return self.store.person(person["id"])["subscription"]

    def back(self, b, person):
        """Sign in again after time passes."""
        b.jar["__Host-sc_member"] = self.store.start_session("member", person["id"])

    GOOD = {"email": "admin@example.com", "password": "correct horse battery"}

    def admin(self):
        if not self.store.admin("admin@example.com", "email"):
            path = "/club/setup/" + self.store.new_token("admin", "admin@example.com", "Admin")
            self.assertEqual(Browser(self.app)(path, {"password": "correct horse battery"}), 303)
        b = Browser(self.app)
        self.assertEqual(b("/club/sign-in", self.GOOD), 200, b.html)
        self.assertEqual(b("/club/sign-in", {"email": "admin@example.com", "ticket": self.ticket(b), "code": self.code()}), 303, b.html)
        self.assertEqual(b("/club"), 200)
        return b

    def ticket(self, b):
        return re.search(r'name="ticket" value="([^"]+)"', b.html)[1]

    def code(self):
        return re.search(r"Your code is (\d{6})", next(s[2] for s in reversed(self.sent) if "Your code is" in s[2]))[1]

    def confirm(self, b, path, **fields):
        """Submit a protected action, then the emailed code. Returns the final status."""
        self.assertEqual(b.post(path, **fields), 200, b.html); self.assertIn("Confirm it's you", b.html)
        return b.post(path, **fields, ticket=self.ticket(b), code=self.code())

    # Joining
    def test_join_charges_today_and_every_month_on_that_day(self):
        b, p = self.buy()
        fields = next(iter(self.fake.db["sessions"].values()))
        self.assertNotIn("billing_cycle_anchor", fields["subscription_data"])
        self.assertEqual((p["status"], p["period_end"], p["card"]), ("active", at(2027, 2, 12, 17), "Visa ending 4242"))
        for text in ("Welcome to Steel Crown!", "February 12", "$60 paid", "Active member"):
            self.assertIn(text, b.html)
        self.assertEqual([s[0] for s in self.sent], ["fencer@example.com", "steelcrownhistoricalfencing@gmail.com"])
        self.app.billing.finish(fields["id"])
        self.assertEqual(len(self.sent), 2)

    def test_switching_from_spond_starts_later(self):
        first = at(2027, 1, 25, 17)
        b = Browser(self.app); b(self.invite(first=first))
        self.assertIn("Nothing today", b.html); self.assertIn("25th of each month, starting January 25", b.html)
        _, p = self.buy(first=first)
        data = next(iter(self.fake.db["sessions"].values()))["subscription_data"]
        self.assertEqual((data["billing_cycle_anchor"], data["proration_behavior"]), (first, "none"))
        self.assertEqual((p["period_end"], self.store.payments(p["id"])), (first, []))

    # Moving from Spond
    def test_this_month_now_then_the_first(self):
        link = self.store.new_link("join", "Example Fencer", "fencer@example.com", on_first=True)
        b = Browser(self.app); b(self.app.link_url(link))
        self.assertIn("$60 today</strong> for January, then $60 on the 1st of each month, starting February 1", b.html)
        self.assertEqual(b(self.app.link_url(link), {"name": "Example Fencer"}), 303, b.html)
        sid = b.to.rsplit("/", 1)[1]
        self.assertIn("starting February 1", self.fake.db["sessions"][sid]["custom_text"]["submit"]["message"])
        self.assertEqual(self.fake.db["subs"], {})  # Nothing starts until January is paid.
        b("/done?session=" + sid); self.assertEqual(self.fake.db["subs"], {})
        self.fake.complete(sid)
        for _ in range(3):  # The webhook and the page can both finish it.
            person, _link = self.app.billing.finish(sid)
        self.assertEqual(b("/done?session=" + sid), 303); b(b.to)
        self.assertEqual(len(self.fake.db["subs"]), 1)
        self.assertEqual((person["status"], person["period_end"], person["member_since"]), ("active", at(2027, 2, 1, 5), at(2027, 1, 1, 5)))
        self.assertEqual([p["amount"] for p in self.store.payments(person["id"])], [6000])
        for text in ("Your next payment is on February 1", "January membership", "Member since January 2027"):
            self.assertIn(text, b.html)
        self.assertIn("Your next payment is $60 on February 1.", self.sent[-2][2] + self.sent[-1][2])
        self.now = at(2027, 2, 1, 6); self.fake.renew(person["subscription"]); self.app.refresh(person["id"])
        self.assertEqual((self.store.person(person["id"])["period_end"], len(self.store.payments(person["id"]))), (at(2027, 3, 1, 5), 2))

    def test_first_of_month_edge_cases(self):
        self.assertEqual([month_start(at(2027, 1, 1, 4, 59)), month_start(at(2027, 1, 1, 5)), month_start(at(2027, 12, 31), 1)], [at(2026, 12, 1, 5), at(2027, 1, 1, 5), at(2028, 1, 1, 5)])
        # Paid for January seconds before February: February is charged when it starts, and only once.
        self.now = at(2027, 2, 1, 4, 50)
        link, b = self.store.new_link("join", "Example Fencer", "fencer@example.com", on_first=True), Browser(self.app)
        b(self.app.link_url(link), {"name": "Example Fencer"})
        sid = b.to.rsplit("/", 1)[1]; self.fake.complete(sid)
        self.now = at(2027, 2, 1, 5, 1)
        person = self.app.billing.finish(sid)[0]; self.app.billing.finish(sid)
        self.assertEqual((len(self.fake.db["subs"]), len(self.store.payments(person["id"])), person["period_end"]), (1, 2, at(2027, 3, 1, 5, 1)))

    def test_trouble_starting_the_membership_is_retried_without_paying_twice(self):
        link, b = self.store.new_link("join", "Example Fencer", "fencer@example.com", on_first=True), Browser(self.app)
        b(self.app.link_url(link), {"name": "Example Fencer"})
        sid = b.to.rsplit("/", 1)[1]; self.fake.complete(sid)
        with patch.object(self.fake.v1.subscriptions, "create", side_effect=stripe.APIConnectionError("down")):
            self.assertEqual(b("/done?session=" + sid), 503)
        self.assertEqual(b(self.app.link_url(link), {"name": "Example Fencer"}), 409)  # Already paid, so no second payment page.
        self.assertEqual(b("/done?session=" + sid), 303)
        self.assertEqual((len(self.fake.db["subs"]), len(self.fake.db["charges"])), (1, 1))

    HISTORY = {"people": [
        {"name": "Example Fencer", "email": "Fencer@example.com", "phone": "704 555 0100", "classes": [["2025-03-02", "Sunday class"], ["2026-12-27", "<b>Sunday</b>"]], "payments": [["2025-03-05", 6000, "membership"], ["2025-02-20", 2000, "drop_in"]]},
        {"name": "Other Fencer", "email": "other@example.com", "since": "2024-06-01"}]}

    def bring(self, b, data, **headers):
        token = re.search(r'name="csrf" value="([^"]+)"', b.html)
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        body = (f'--x\r\nContent-Disposition: form-data; name="csrf"\r\n\r\n{token[1] if token else ""}\r\n--x\r\nContent-Disposition: form-data; name="file"; filename="a.json"\r\n\r\n').encode() + raw + b"\r\n--x--\r\n"
        return b("/club/spond", raw=body, kind="multipart/form-data; boundary=x", **headers)

    def test_spond_history(self):
        a = self.admin(); a("/club/spond")
        self.assertEqual(self.bring(a, self.HISTORY), 200, a.html); self.assertIn("2 people, 2 classes and 2 payments", a.html)
        self.assertEqual(self.bring(a, self.HISTORY), 200)  # Repeating it changes nothing.
        p = self.store.person_by("email", "fencer@example.com")
        self.assertEqual((len(self.store.classes(p["id"])), len(self.store.payments(p["id"])), p["status"], p["spond"]), (2, 2, "none", 1))
        before = [s for s in self.sent if s[0] == "fencer@example.com"]; self.assertEqual(before, [])
        other = self.store.person_by("email", "other@example.com")
        a("/club/spond"); self.assertEqual(a.post("/club/spond/invite", **{"p_" + p["id"]: "1"}), 303, a.html)
        mail = [s for s in self.sent if s[1] == "[TEST] Set up your Steel Crown membership"]
        self.assertEqual([m[0] for m in mail], ["fencer@example.com"]); self.assertIn("$60 for January now", mail[0][2])
        # They can look around first, then pay.
        b = Browser(self.app); self.back(b, p); b("/account")
        for text in ("Set up your membership", "$60 today", "2 attended", "&lt;b&gt;Sunday&lt;/b&gt;", "Paid in Spond", "Training since February 2025"):
            self.assertIn(text, b.html)
        b(re.search(r'href="([^"]+/join/[^"]+)"', b.html)[1]); b.post(self.app.link_url(self.store.waiting()[0]), name="Example Fencer")
        sid = b.to.rsplit("/", 1)[1]; self.fake.complete(sid); b("/done?session=" + sid); b(b.to)
        for text in ("Member since February 2025", "January membership", "2 attended", "Active member"):
            self.assertIn(text, b.html)
        p = self.store.person(p["id"]); self.app.refresh(p["id"])
        self.assertEqual(self.store.person(p["id"])["member_since"], at(2025, 2, 20, 17))
        # Spond money can't be refunded here, and the history survives a second import.
        spond = next(x for x in self.store.payments(p["id"]) if x["id"].startswith("spond_"))
        a("/club/person/" + p["id"]); self.assertEqual(a.html.count("<button>Refund"), 1)
        with self.assertRaises(CheckoutError): self.app.billing.refund(p, spond["id"])
        a("/club/spond"); self.assertNotIn("p_" + p["id"], a.html); self.assertIn("p_" + other["id"], a.html)
        self.bring(a, self.HISTORY); self.assertEqual((len(self.store.payments(p["id"])), self.store.person(p["id"])["status"]), (3, "active"))
        a("/club/person/" + other["id"]); self.assertEqual(a.post(f"/club/person/{other['id']}/since", since="2024-05-04"), 303)
        self.assertEqual(self.store.person(other["id"])["member_since"], at(2024, 5, 4, 16))
        a("/club/person/" + other["id"]); self.assertEqual(a.post(f"/club/person/{other['id']}/since", since="2031-01-01"), 400)

    def test_bad_or_strange_spond_files_save_nothing(self):
        a = self.admin(); good = self.HISTORY["people"][0]
        for bad in (b"no", b"[]", {"people": []}, {"people": [good, good]}, {"people": [good, {"name": "X", "email": "nope"}]}, {"people": [{**good, "payments": [["2025-01-01", -5, "membership"]]}]},
                    {"people": [{**good, "classes": [["2040-01-01", "Later"]]}]}, {"people": [{**good, "classes": [["2025-01-01"]]}]}):
            a("/club/spond"); self.assertEqual(self.bring(a, bad), 400, bad)
        self.assertEqual(self.store.rows("SELECT * FROM people"), [])
        member, _ = self.buy()
        for b in (Browser(self.app), member):
            self.assertEqual(self.bring(b, self.HISTORY), 403)
        self.assertIsNone(self.store.person_by("email", "other@example.com"))

    def test_links_are_personal_single_use_and_expire(self):
        url, b = self.invite(), Browser(self.app)
        self.assertEqual(b(url), 200)
        for bad in ("/join", url[:-1] + ("0" if url[-1] != "0" else "1"), url.replace("/join/", "/drop-in/"), "/join/x.y", url + "/more"):
            b(bad); self.assertIn("Come try a class", b.html); self.assertNotIn("$60", b.html)
        again = self.invite()
        self.assertEqual((b(url), b(again)), (404, 200))
        self.now += 14 * 86400
        self.assertEqual(b(again), 404)
        self.now -= 14 * 86400
        self.store.setting("links", "off"); self.assertEqual(b(again), 404); self.store.setting("links", "on")
        self.buy()
        used = self.store.row("SELECT * FROM links WHERE state='used'")
        self.assertEqual(b(self.app.link_url(used)), 404)

    def test_no_double_membership_or_double_payment(self):
        self.buy()
        b = Browser(self.app)
        self.assertEqual(b(self.invite(), {"name": "Example Fencer"}), 409)
        url = self.invite("drop-in", email="other@example.com")
        b(url, {"name": "Other"}); first = b.to.rsplit("/", 1)[1]
        b(url, {"name": "Other"}); second = b.to.rsplit("/", 1)[1]
        self.assertEqual(self.fake.db["sessions"][first]["status"], "expired")
        self.fake.complete(second)
        self.assertEqual(b(url, {"name": "Other"}), 409)

    def test_replaced_and_canceled_links_leave_nothing_payable(self):
        b = Browser(self.app); old = self.invite(); b(old, {"name": "Example Fencer"}); first = b.to.rsplit("/", 1)[1]
        b(self.invite(), {"name": "Example Fencer"}); second = b.to.rsplit("/", 1)[1]
        self.assertEqual([self.fake.db["sessions"][s]["status"] for s in (first, second)], ["expired", "open"])
        stale = self.store.row("SELECT * FROM links WHERE state='replaced'")
        with self.assertRaises(CheckoutError): self.app.billing.checkout(stale, "Example Fencer", BASE)
        a = self.admin(); a("/club"); link = self.store.waiting()[0]; self.assertEqual(a.post(f"/club/link/{link['id']}/cancel"), 303)
        self.assertEqual(self.fake.db["sessions"][second]["status"], "expired")

    def test_two_clicks_at_once_open_one_payment_page(self):
        url = self.invite(); create = self.fake.v1.checkout.sessions.create
        self.fake.v1.checkout.sessions.create = lambda f: (time.sleep(.05), create(f))[1]
        def click(): Browser(self.app)(url, {"name": "Example Fencer"})
        both = [threading.Thread(target=click) for _ in range(2)]; [t.start() for t in both]; [t.join() for t in both]
        self.assertEqual(sorted(s["status"] for s in self.fake.db["sessions"].values()), ["expired", "open"])

    def test_failed_email_is_retried(self):
        with patch.object(self.app, "send", side_effect=OSError), self.assertRaises(OSError): self.app.mail_once("k", "a@example.com", "Hi", "Text")
        for _ in range(2): self.app.mail_once("k", "a@example.com", "Hi", "Text")
        self.assertEqual([s[1] for s in self.sent], ["[TEST] Hi"])

    def test_encrypted_backup(self):
        self.buy(); b = self.admin(); b("/club/settings"); b.post("/club/backup"); out = {}
        raw = urlencode({"csrf": re.search(r'name="csrf" value="([^"]+)"', b.html)[1], "ticket": self.ticket(b), "passphrase": "a long passphrase", "code": self.code()}).encode()
        data = b"".join(self.app.handle({"PATH_INFO": "/club/backup", "REQUEST_METHOD": "POST", "CONTENT_LENGTH": str(len(raw)), "HTTP_ORIGIN": BASE,
                                         "HTTP_COOKIE": "; ".join(f"{k}={v}" for k, v in b.jar.items()), "wsgi.input": io.BytesIO(raw)}, lambda s, h: out.update(s=s)))
        self.assertEqual(out["s"], "200 OK"); self.assertNotIn(b"fencer@example.com", data)
        self.assertIn(b"fencer@example.com", open_backup(data, "a long passphrase"))
        for bad in ((data, "another passphrase"), (data[:-1] + bytes([data[-1] ^ 1]), "a long passphrase")):
            with self.assertRaises(Exception): open_backup(*bad)

    def test_weekly_backup_email(self):
        self.buy(); self.sent.clear(); self.app.tick(); self.assertEqual(self.sent, [])
        self.env["MEMBERSHIP_BACKUP_PASSPHRASE"] = "sixteen letters or more"
        for days in (0, 1, 5): self.now += days * 86400; self.app.tick()
        self.assertEqual([s[1] for s in self.sent], ["[TEST] Weekly membership backup"])
        self.assertIn(b"fencer@example.com", open_backup(self.files[0], "sixteen letters or more"))
        with tempfile.TemporaryDirectory() as d:
            Path(d, "x.backup").write_bytes(self.files[0]); out = str(Path(d, "members.sqlite3"))
            command = ["open-backup", str(Path(d, "x.backup")), out]; ask = lambda _: "sixteen letters or more"
            self.assertIn("Opened", admin_command(command, {}, ask)); self.assertIn("already exists", admin_command(command, {}, ask))
            restored = Store(d, clock=lambda: self.now); self.assertEqual(restored.person_by("email", "fencer@example.com")["status"], "active")
        self.now += 2 * 86400; self.app.tick(); self.assertEqual(len(self.sent), 2)

    def test_real_payments_need_every_condition(self):
        live = {"MEMBERSHIP_MODE": "live", "MEMBERSHIP_LIVE_APPROVED": "yes", "MEMBERSHIP_SALES_TAX": "not_required", "MEMBERSHIP_STRIPE_LIVE_KEY": "rk_live_FAKEONLY123", "MEMBERSHIP_STRIPE_LIVE_WEBHOOK_SECRET": "whsec_x",
                "SHOP_MAIL_USER": "club@example.com", "SHOP_MAIL_PASSWORD": "x", "MEMBERSHIP_BACKUP_PASSPHRASE": "sixteen letters or more", "MEMBERSHIP_DATA_DIR": self.dir, "MEMBERSHIP_BASE_URL": BASE}
        self.assertEqual(live_problems(live), []); self.assertTrue(Membership(live).enabled())
        for name, value in (("MEMBERSHIP_LIVE_APPROVED", ""), ("MEMBERSHIP_SALES_TAX", ""), ("MEMBERSHIP_STRIPE_LIVE_KEY", "sk_live_FAKEONLY123"), ("MEMBERSHIP_STRIPE_LIVE_KEY", "rk_test_FAKEONLY123"), ("MEMBERSHIP_STRIPE_LIVE_WEBHOOK_SECRET", ""),
                            ("SHOP_MAIL_PASSWORD", ""), ("MEMBERSHIP_BACKUP_PASSPHRASE", "short"), ("MEMBERSHIP_BASE_URL", "http://shop.example"), ("MEMBERSHIP_MODE", "Live")):
            env = {**live, name: value}; self.assertFalse(Membership(env).handles("/club"), name)
        self.assertIn("Blocking", admin_command(["check"], {**live, "MEMBERSHIP_SALES_TAX": ""}))
        with self.assertRaises(RuntimeError): Membership(live, client=self.fake).billing  # a test database

    def test_live_mode_uses_live_payments_and_no_test_notice(self):
        with tempfile.TemporaryDirectory() as d:
            env = {**self.env, "MEMBERSHIP_MODE": "live", "MEMBERSHIP_DATA_DIR": d}; fake = FakeStripe(clock=lambda: self.now)
            app = Membership(env, client=fake, clock=lambda: self.now, background=False, send=self.keep)
            with self.assertRaises(CheckoutError): app.billing.set_up()  # test-mode prices are refused
            add = fake.add; fake.add = lambda t, p, **f: add(t, p, **{**f, "livemode": True}); fake.db["prices"].clear(); app.billing.set_up()
            link = app.store.new_link("join", "Example Fencer", "fencer@example.com"); b = Browser(app); b(app.link_url(link))
            self.assertNotIn("Test version", b.html); self.assertNotIn("banner", b.html)
            self.assertEqual(b(app.link_url(link), {"name": "Example Fencer"}), 503)  # a test-mode payment page is refused
            app.mail("a@example.com", "Hi", "Text"); self.assertEqual(self.sent[-1][1], "Hi")
        Browser(self.app)("/account/sign-in"); b = Browser(self.app); b("/account/sign-in"); self.assertIn("Test version", b.html)

    def test_only_the_paying_browser_is_signed_in(self):
        b, _ = self.buy()
        sid = next(iter(self.fake.db["sessions"]))
        stranger = Browser(self.app); stranger("/done?session=" + sid)
        self.assertEqual((stranger("/account"), stranger.to), (303, "/account/sign-in"))
        self.assertEqual(stranger("/done?session=cs_test_" + "a" * 20), 404)
        copy = Browser(self.app); copy.jar = {k: v for k, v in b.jar.items() if "pay" in k}
        copy("/done?session=" + sid); self.assertEqual(copy("/account"), 303)

    def test_a_forwarded_link_never_opens_an_older_account(self):
        owner, p = self.buy("drop-in")
        def pay(b):
            b(self.invite("drop-in"), {"name": "Friend"}); sid = b.to.rsplit("/", 1)[1]; self.fake.complete(sid)
            return b("/done?session=" + sid)
        friend = Browser(self.app)
        self.assertEqual(pay(friend), 200); self.assertIn("You&#x27;re paid", friend.html); self.assertNotIn("Example", friend.html)
        self.assertEqual((friend("/account"), friend.to), (303, "/account/sign-in"))
        self.assertEqual(pay(owner), 303); self.assertEqual(owner(owner.to), 200); self.assertIn("3 drop-ins", owner.html)
        # Two links sent before the account existed: only the first one used opens it.
        links = [self.app.link_url(self.store.new_link(k, "New Person", "new@example.com")) for k in ("drop-in", "join")]
        for link, done in zip(links, (303, 200)):
            b = Browser(self.app); b(link, {"name": "New Person"}); sid = b.to.rsplit("/", 1)[1]; self.fake.complete(sid)
            self.assertEqual(b("/done?session=" + sid), done, b.html)

    def test_one_stranger_cannot_block_sign_in(self):
        self.buy(); self.admin(); b = Browser(self.app)
        def member(ip, email="fencer@example.com"):
            self.sent.clear(); b("/account/sign-in", {"email": email}, headers={"HTTP_CF_CONNECTING_IP": ip}); return bool(self.sent)
        self.assertEqual([member("198.51.100.1") for _ in range(5)], [True] * 4 + [False]); self.assertTrue(member("198.51.100.2"))
        for i in range(60): member("198.51.100.3", f"x{i}@example.com")
        self.assertFalse(member("198.51.100.3")); self.assertTrue(member("203.0.113.9"))
        for i in range(8): b("/account/sign-in", {"email": "fencer@example.com"}, headers={"HTTP_CF_CONNECTING_IP": f"192.0.2.{i}"})
        self.assertFalse(member("203.0.113.77"), "there is a limit for everyone together too")
        self.now += 3601
        def admin(ip, password="wrong"):
            return b("/club/sign-in", {"email": "admin@example.com", "password": password}, headers={"HTTP_CF_CONNECTING_IP": ip})
        self.assertEqual([admin(f"2001:db8:0:1::{i}") for i in range(9)], [403] * 8 + [429], "one home network counts once")
        self.assertEqual(admin("203.0.113.9", "correct horse battery"), 200)

    def test_private_links_stay_out_of_the_request_log(self):
        log = logging.Logger("requests"); log.addFilter(PrivateLog())
        for path in ("/join/TOKEN", "/drop-in/TOKEN", "/account/sign-in/TOKEN", "/account/email/TOKEN", "/club/setup/TOKEN", "/done?session=TOKEN", "/shop/order?order=TOKEN"):
            with self.assertLogs(log) as seen:
                log.info('"%(r)s" %(s)s "%(f)s" %(q)s', {"r": f"GET {path} HTTP/1.1", "s": 200, "f": "https://shop.example" + path, "q": path.partition("?")[2]})
            self.assertNotIn("TOKEN", seen.output[0]); self.assertIn("HTTP/1.1", seen.output[0])
        with self.assertLogs(log) as seen:
            log.info("%(r)s", {"r": "GET /account/sign-in HTTP/1.1"})
        self.assertIn("GET /account/sign-in HTTP/1.1", seen.output[0])

    def test_photos_from_strangers_are_refused_unread(self):
        class Never(io.BytesIO):
            def read(self, *a): raise AssertionError("read")
        out = {}
        self.app.handle({"PATH_INFO": "/account/photo", "REQUEST_METHOD": "POST", "CONTENT_LENGTH": "8000000", "HTTP_ORIGIN": BASE, "wsgi.input": Never()}, lambda s, h: out.update(s=s))
        self.assertEqual(out["s"][:3], "403")

    def test_first_admin_gets_an_emailed_setup_link_once(self):
        self.env["MEMBERSHIP_FIRST_ADMIN"] = "First@example.com First Admin"; self.env["SHOP_MAIL_PASSWORD"] = ""
        self.app.tick(); self.assertEqual(self.store.rows("SELECT * FROM tokens"), [])
        self.env["SHOP_MAIL_PASSWORD"] = "x"; self.app.tick(); self.app.tick()
        self.assertEqual([s[:2] for s in self.sent], [("First@example.com", "[TEST] Set up your club dashboard login")])
        link = re.search(r"https://\S+", self.sent[0][2])[0]; b = Browser(self.app)
        self.assertEqual((b(link + "/%22%3E<b>"), b(link), b(link, {"password": "correct horse battery"})), (303, 200, 303))
        self.sent.clear(); self.now += 2 * 86400; self.app.tick(); self.assertEqual(self.sent, [])
        self.assertEqual(self.store.admin("first@example.com", "email")["name"], "First Admin")

    def test_drop_ins_keep_one_account_and_history(self):
        b, p = self.buy("drop-in")
        self.assertIn("1 drop-in", b.html); self.assertEqual(p["status"], "drop_in")
        self.invite("drop-in"); b("/account"); self.assertIn("Your $20 drop-in is ready to pay", b.html)
        self.buy("drop-in")
        b, same = self.buy()
        self.assertEqual((same["id"], same["status"]), (p["id"], "active"))
        self.assertIn("2 drop-ins, $40", b.html)

    # Member account
    def test_sign_in_link_works_once_for_15_minutes(self):
        self.buy(); b = Browser(self.app)
        def ask(email="fencer@example.com"):
            self.sent.clear(); self.assertEqual(b("/account/sign-in", {"email": email}), 200)
            return re.search(r"https://\S+", self.sent[0][2])[0] if self.sent else None
        same = lambda: re.sub(r'value="[\w-]{43}"', "", b.html).replace("nobody@", "fencer@")
        self.assertIsNone(ask("nobody@example.com")); unknown = same()
        link = ask(); self.assertEqual(same(), unknown)
        self.assertEqual(b(link), 200); self.assertEqual(b("/account"), 303)
        self.assertEqual(b(link, {}), 303); self.assertEqual(b("/account"), 200)
        self.assertRegex(b.cookie, r"^__Host-sc_member=.*HttpOnly; SameSite=Lax; Secure$")
        self.assertEqual(Browser(self.app)(link, {}), 404)
        late = ask(); self.now += 901; self.assertEqual(b(late, {}), 404)
        self.now += 3700
        self.assertTrue(all(ask() for _ in range(4))); self.assertIsNone(ask())

    def test_sign_in_code_works_where_the_link_cannot_open(self):
        self.buy(); b, me = Browser(self.app), {"email": "fencer@example.com"}
        def enter(code, ticket=None, **more):
            return b("/account/sign-in", {**me, "ticket": ticket or self.ticket(b), "code": code, **more})
        b("/account/sign-in", me); link, code = re.search(r"https://\S+", self.sent[-1][2])[0], self.code()
        ticket = self.ticket(b); wrong = f"{(int(code) + 1) % 10**6:06d}"
        self.assertEqual(enter(wrong), 403); self.assertIn("Check the newest email", b.html)
        self.assertEqual(enter(code, email="other@example.com"), 403)
        self.assertEqual((enter(code, ticket), b.to), (303, "/account")); self.assertEqual(b("/account"), 200)
        self.assertEqual((b("/account/sign-in"), b.to), (303, "/account"))
        # Signing in ends the link from the same email, and the code can't be used again.
        b = Browser(self.app); self.assertEqual(b(link, {}), 404); self.assertEqual(enter(code, ticket), 403)
        b("/account/sign-in", me); code, ticket = self.code(), self.ticket(b); self.now += 901
        self.assertEqual(enter(code, ticket), 403); self.assertIn("expired", b.html)
        # Five wrong guesses end the code.
        self.now += 3700; b("/account/sign-in", me); code, ticket = self.code(), self.ticket(b)
        for i in range(1, 6):
            self.assertEqual(enter(f"{(int(code) + i) % 10**6:06d}", ticket), 403)
        self.assertEqual(enter(code, ticket), 403); self.assertEqual(b("/account"), 303)
        # A member's code never opens the club dashboard.
        self.admin(); self.now += 3700; b("/account/sign-in", me)
        self.assertEqual(b("/club/sign-in", {"email": "admin@example.com", "ticket": self.ticket(b), "code": self.code()}), 403)

    def test_changing_email_ends_older_links(self):
        b, p = self.buy(); old = self.store.new_token("signin", p["id"]); other = self.store.new_token("email", p["id"], "stranger@example.com")
        self.store.new_code("member:fencer@example.com")
        self.assertEqual(b("/account/email/" + self.store.new_token("email", p["id"], "new@example.com"), {}), 200)
        self.assertEqual(self.store.person(p["id"])["email"], "new@example.com"); self.assertEqual(self.store.rows("SELECT * FROM tokens"), [])
        self.assertEqual([Browser(self.app)(u, {}) for u in ("/account/sign-in/" + old, "/account/email/" + other)], [404, 404])

    def test_go_back_and_return_after_signing_in(self):
        b, p = self.buy(); page = "/club/person/" + p["id"]
        b("/account/profile"); self.assertEqual(b.post("/account/profile", name="Fencer", phone="call me"), 400); self.assertIn('href="/account/profile">Go back', b.html)
        a = self.admin(); a("/club/new/join"); self.assertEqual(a.post("/club/new/join", name="X", email="nope"), 400); self.assertIn('href="/club/new/join">Go back', a.html)
        a(page); self.assertEqual(a.post(page + "/pause", until="soon"), 400); self.assertIn(f'href="{page}">Go back', a.html)
        self.assertEqual(a("/club/person/0000000000000000"), 404); self.assertIn('href="/club">Go back', a.html)
        self.assertEqual(a('/club/person/"><b>'), 404); self.assertNotIn('"><b>', a.html)
        for wanted, lands in ((page, page), ("/club/people.csv", "/club")):
            c = Browser(self.app); self.assertEqual((c(wanted), c.to), (303, "/club/sign-in")); c("/club/sign-in", self.GOOD)
            c("/club/sign-in", {"email": "admin@example.com", "ticket": self.ticket(c), "code": self.code()}); self.assertEqual(c.to, lands)

    def test_past_due_notices_say_what_happens_next(self):
        b, p = self.buy(); self.fake.renew(self.sub(p), ok=False); self.app.tick()
        b("/account?notice=card"); self.assertIn("Now tap Try payment again", b.html)
        self.fake.edit("customers", p["customer"], {"card": "4242"}); b("/account"); b.post("/account/pay-now"); self.assertEqual(b.to, "/account?notice=paid")

    def test_cancel_undo_and_end(self):
        b, p = self.buy()
        b("/account/cancel"); self.assertIn("until February 12", b.html)
        self.assertEqual(b.post("/account/cancel"), 303); b(b.to)
        self.assertIn("You can train until February 12", b.html)
        self.assertEqual(sum("is canceled" in s[1] for s in self.sent), 1)
        self.assertEqual(b.post("/account/undo"), 303)
        self.assertEqual(self.store.person(p["id"])["status"], "active")
        b("/account/cancel"); b.post("/account/cancel")
        self.assertEqual(sum("is canceled" in s[1] for s in self.sent), 2)
        self.now = at(2027, 2, 12, 18); self.fake.renew(self.sub(p)); self.app.tick()
        self.assertEqual((self.store.person(p["id"])["status"], len(self.store.payments(p["id"]))), ("ended", 1))

    def test_failed_card_never_cuts_anyone_off(self):
        b, p = self.buy(); self.sent.clear()
        self.now = at(2027, 2, 12, 18); self.fake.renew(self.sub(p), ok=False); self.app.tick(); self.app.tick()
        self.assertEqual([s[1] for s in self.sent], ["[TEST] Your Steel Crown payment didn't go through", "[TEST] Payment failed: Example Fencer"])
        self.assertEqual(b("/account"), 303); self.back(b, p)
        b("/account"); self.assertIn("You can keep training", b.html)
        self.fake.edit("customers", p["customer"], {"card": "0341"})
        self.assertEqual(b.post("/account/pay-now"), 409)
        b("/account"); b.post("/account/card"); self.assertTrue(b.to.startswith("https://checkout.stripe.com/card/"))
        self.fake.edit("customers", p["customer"], {"card": "4242"})
        b("/account"); self.assertEqual(b.post("/account/pay-now"), 303)
        self.assertEqual(self.store.person(p["id"])["status"], "active")

    def test_canceling_an_unpaid_month_stops_every_charge(self):
        b, p = self.buy()
        self.now = at(2027, 2, 12, 18); self.fake.renew(self.sub(p), ok=False); self.app.tick(); self.back(b, p)
        b("/account/cancel"); self.assertIn("won't be charged", b.html); b.post("/account/cancel")
        self.assertEqual(self.store.person(p["id"])["status"], "ended")
        self.assertEqual([i["status"] for i in self.fake.db["invoices"].values()], ["void"])

    def test_profile_photo_and_email(self):
        b, p = self.buy(); b("/account/profile")
        self.assertEqual(b.post("/account/profile", name="New <b>Name</b>", phone="704-555-0100", emergency_name="Pat", emergency_phone="704-555-0101"), 303)
        b("/account"); self.assertIn("New &lt;b&gt;Name", b.html); self.assertNotIn("<b>Name", b.html); self.assertNotIn("Add an emergency contact", b.html)
        self.assertEqual(self.store.person(p["id"])["reminders"], 0)
        b("/account/profile"); self.assertEqual(b.post("/account/profile", name="X", phone="<script>"), 400)
        b("/account/profile"); token = re.search(r'name="csrf" value="([^"]+)"', b.html)[1]
        def upload(data):
            raw = (f'--B\r\nContent-Disposition: form-data; name="csrf"\r\n\r\n{token}\r\n--B\r\nContent-Disposition: form-data; name="photo"; filename="x.jpg"\r\nContent-Type: image/jpeg\r\n\r\n').encode() + data + b"\r\n--B--\r\n"
            return b("/account/photo", raw=raw, kind="multipart/form-data; boundary=B")
        picture = io.BytesIO(); image = Image.new("RGB", (900, 600), "red"); exif = image.getexif(); exif[0x010E] = "SECRET-PLACE"; image.save(picture, "JPEG", exif=exif)
        self.assertEqual(upload(picture.getvalue()), 303, b.html)
        saved = self.store.person(p["id"])["photo"]
        self.assertEqual(Image.open(io.BytesIO(saved)).size, (400, 400)); self.assertNotIn(b"SECRET-PLACE", saved)
        self.assertEqual(upload(b"<svg onload=alert(1)>"), 400)
        b("/account/profile"); self.sent.clear(); b.post("/account/email", email="new@example.com")
        self.assertEqual(self.store.person(p["id"])["email"], "fencer@example.com")
        link = re.search(r"https://\S+", self.sent[0][2])[0]
        self.assertEqual((self.sent[0][0], b(link), b(link, {})), ("new@example.com", 200, 200))
        self.assertEqual((self.store.person(p["id"])["email"], self.sent[1][0], b("/account")), ("new@example.com", "fencer@example.com", 303))

    # Keeping people apart
    def test_members_cannot_reach_others_or_the_club(self):
        a, _ = self.buy(); _, other = self.buy(name="Other Person", email="other@example.com")
        self.store.update(other["id"], photo=b"private", notes="secret note")
        for path in ("/club", f"/club/person/{other['id']}", f"/club/person/{other['id']}/photo", "/club/people.csv", "/club/settings"):
            self.assertEqual((a(path), a.to), (303, "/club/sign-in"), path)
        a("/account")
        for path in ("/club/new/join", f"/club/person/{other['id']}/refund", "/club/lockdown", "/club/admins"):
            a("/account"); a.post(path, code="000000"); self.assertEqual(a.to, "/club/sign-in", path)
        a("/account"); self.assertNotIn("Other", a.html); self.assertNotIn("secret note", a.html)
        a.jar["__Host-sc_admin"] = a.jar["__Host-sc_member"]; self.assertEqual(a("/club"), 303)

    def test_forged_forms_are_refused(self):
        b, p = self.buy(); b("/account"); token = re.search(r'name="csrf" value="([^"]+)"', b.html)[1]
        self.assertEqual(b("/account/cancel", {"csrf": "wrong"}), 403)
        self.assertEqual(b("/account/cancel", {"csrf": token}, origin="https://evil.example"), 403)
        self.assertEqual(b("/account/cancel", {"csrf": token}, origin="null"), 403)
        self.assertEqual(self.store.person(p["id"])["status"], "active")
        b("/account"); csp = b.headers["Content-Security-Policy"]
        self.assertIn("frame-ancestors 'none'", csp); self.assertNotIn("script-src 'unsafe", csp); self.assertEqual(b.headers["Cache-Control"], "no-store, private")

    # Admins
    def test_admin_sign_in_needs_password_and_emailed_code(self):
        self.admin(); b = Browser(self.app); self.sent.clear()
        self.assertEqual(b("/club/sign-in", {**self.GOOD, "password": "wrong"}), 403); self.assertEqual(self.sent, [])
        b("/club/sign-in", self.GOOD); ticket, code = self.ticket(b), self.code()
        self.assertNotIn(code, self.sent[0][1]); self.assertNotIn(code, b.html); self.assertEqual(b("/club"), 303)
        wrong = "000000" if code != "000000" else "111111"
        finish = lambda c, t=ticket, who=b: who("/club/sign-in", {"email": "admin@example.com", "ticket": t, "code": c})
        self.assertEqual((finish(wrong), finish(code, "x" * 43), finish(code)), (403, 403, 303))
        self.assertEqual(finish(code, who=Browser(self.app)), 403)
        b("/club/sign-in", self.GOOD); ticket = self.ticket(b)
        self.assertEqual([finish(wrong, ticket) for _ in range(5)] + [finish(self.code(), ticket)], [403] * 6)
        b("/club/sign-in", self.GOOD); ticket = self.ticket(b); self.now += 601; self.assertEqual(finish(self.code(), ticket), 403)
        for _ in range(8): b("/club/sign-in", {**self.GOOD, "password": "wrong"})
        self.assertEqual(b("/club/sign-in", self.GOOD), 429)
        b = Browser(self.app); self.now += 1000; b = self.admin(); self.now += 13 * 3600; self.assertEqual(b("/club"), 303)
        saved = Path(self.dir, "members.sqlite3").read_bytes()
        for secret in ("correct horse battery", b.jar["__Host-sc_admin"]): self.assertNotIn(secret.encode(), saved)

    def test_no_admin_sign_in_when_email_is_broken(self):
        self.admin(); self.app.send = lambda *a: (_ for _ in ()).throw(OSError())
        b = Browser(self.app); self.assertEqual(b("/club/sign-in", self.GOOD), 503); self.assertEqual(b("/club"), 303)

    def test_admin_sends_and_cancels_links(self):
        b = self.admin(); b("/club/new/join"); self.sent.clear()
        self.assertEqual(b.post("/club/new/join", name="New Person", email="new@example.com", first_payment="2027-01-20"), 303, b.html)
        b(b.to); url = re.search(r'value="(https://[^"]+/join/[^"]+)"', b.html)[1]
        self.assertIn(url, self.sent[0][2]); self.assertEqual(Browser(self.app)(url), 200)
        for bad in ("2027-01-12", "2027-03-20", "soon"):
            b("/club/new/join"); self.assertEqual(b.post("/club/new/join", name="N", email="n@example.com", first_payment=bad), 400, bad)
        link = self.store.waiting()[0]; b("/club"); self.assertIn("first payment January 20", b.html)
        self.assertEqual(b.post(f"/club/link/{link['id']}/cancel"), 303); self.assertEqual(Browser(self.app)(url), 404)

    def test_admin_manages_a_member(self):
        _, p = self.buy(name="=HYPERLINK(1)"); b = self.admin(); page = "/club/person/" + p["id"]
        b("/club"); self.assertIn("Waiver missing, Add to Spond", b.html); self.assertIn("$60", b.html)
        b(page); b.post(page + "/notes", waiver="1", notes="Left <handed>"); b(page); self.assertIn("Left &lt;handed&gt;", b.html)
        b.post(page + "/pause", until="2027-03-01"); self.assertEqual(self.store.person(p["id"])["status"], "paused")
        self.now = at(2027, 2, 12, 18); self.fake.renew(self.sub(p)); self.assertEqual(len(self.store.payments(p["id"])), 1)
        b = self.admin(); b(page); b.post(page + "/resume"); self.assertEqual(self.store.person(p["id"])["status"], "active")
        self.now = at(2027, 3, 12, 18); self.fake.renew(self.sub(p), ok=False); self.app.tick()
        b = self.admin(); b("/club"); self.assertIn("1 payment needs a look", b.html); b(page); b.post(page + "/waive"); b("/club"); self.assertIn("Everyone is up to date", b.html)
        b("/club/people.csv"); self.assertIn("'=HYPERLINK", b.html)

    def test_refund_and_delete_need_a_code_for_that_action(self):
        _, p = self.buy(); _, other = self.buy(name="Other", email="other@example.com"); b = self.admin(); page = "/club/person/" + p["id"]
        charge = self.store.payments(p["id"])[0]["id"]; refunded = lambda: self.store.payments(p["id"])[0]["refunded"]
        b(page); self.assertEqual(b.post(page + "/refund", payment=charge), 200); self.assertIn("Refund $60 to Example Fencer", b.html); self.assertEqual(refunded(), 0)
        ticket, code, form = self.ticket(b), self.code(), b.html
        self.assertEqual(b.post(page + "/refund", payment=charge, ticket=ticket, code="000000" if code != "000000" else "1"), 403); self.assertEqual(refunded(), 0)
        for path in (page + "/delete", f"/club/person/{other['id']}/delete", "/club/lockdown"):
            b.html = form; self.assertEqual(b.post(path, ticket=ticket, code=code), 403, path)
        self.assertTrue(self.store.person(p["id"]) and self.store.person(other["id"]))
        b.html = form; self.assertEqual(b.post(page + "/refund", payment=charge, ticket=ticket, code=code), 303, b.html); self.assertEqual(refunded(), 6000)
        b(page); self.assertEqual(self.confirm(b, page + "/delete"), 303)
        self.assertIsNone(self.store.person(p["id"])); self.assertEqual(len(self.store.rows("SELECT * FROM payments")), 1)
        self.assertEqual(next(iter(self.fake.db["subs"].values()))["status"], "canceled")
        self.assertNotIn(b"fencer@example.com", Path(self.dir, "members.sqlite3").read_bytes())
        said = [r["action"] for r in self.store.rows("SELECT action FROM audit")]
        self.assertIn("refunded a payment for a deleted person", said); self.assertNotIn("Example Fencer", " ".join(said))

    def test_second_admin_and_lockdown(self):
        member, _ = self.buy(); b = self.admin(); b("/club/settings")
        self.assertEqual(self.confirm(b, "/club/admins", name="Cofounder", email="co@example.com"), 200, b.html)
        path = re.search(r"/club/setup/[\w-]+", b.html)[0]; self.assertEqual(Browser(self.app)(path), 200); setup = path
        b("/club/settings"); self.assertEqual(self.confirm(b, "/club/lockdown"), 303)
        self.assertEqual((b("/club"), member("/account")), (303, 303)); self.assertEqual((Browser(self.app)(self.invite()), Browser(self.app)(setup)), (404, 404))

    def test_paying_works_when_email_is_broken(self):
        self.app.send = lambda *a: (_ for _ in ()).throw(OSError())
        b, p = self.buy(); self.assertIn("all set", b.html); self.assertEqual(self.sent, [])
        self.assertEqual(b.post("/account/cancel"), 303); b("/account"); self.assertEqual(b.post("/account/undo"), 303)
        self.app.send = self.keep; self.app.tick(); self.app.tick()
        self.assertEqual(sorted(s[1] for s in self.sent), ["[TEST] New member: Example Fencer", "[TEST] Welcome to Steel Crown"])

    def test_designed_emails(self):
        self.app.send = lambda user, password, m: self.sent.append(m)
        self.buy(name="A <b>Fencer</b>"); html = self.sent[0].get_body(("html",)).get_content()
        self.assertIn(f'href="{BASE}/account"', html); self.assertIn("Open my account", html); self.assertIn("Open the waiver", html)
        club = self.sent[1].get_body(("html",)).get_content(); self.assertIn("&lt;b&gt;Fencer", club); self.assertNotIn("<b>Fencer", club)
        for m in self.sent: self.assertIn("Hi A" if m is self.sent[0] else "Fencer", m.get_body(("plain",)).get_content())

    def test_deleting_closes_open_payment_pages(self):
        _, p = self.buy("drop-in"); b = Browser(self.app); b(self.invite("drop-in"), {"name": "Example Fencer"}); sid = b.to.rsplit("/", 1)[1]
        a = self.admin(); page = "/club/person/" + p["id"]; a(page); self.assertEqual(self.confirm(a, page + "/delete"), 303)
        self.assertEqual(self.fake.db["sessions"][sid]["status"], "expired")

    def test_invite_follows_a_changed_email(self):
        b, p = self.buy("drop-in"); url = self.invite(); b("/account/profile"); self.sent.clear(); b.post("/account/email", email="new@example.com")
        b(re.search(r"https://\S+", self.sent[0][2])[0], {}); self.assertEqual(b(url, {"name": "Example Fencer"}), 303)
        sid = b.to.rsplit("/", 1)[1]; self.fake.complete(sid); b("/done?session=" + sid)
        self.assertEqual([(x["id"], x["email"], x["status"]) for x in self.store.rows("SELECT * FROM people")], [(p["id"], "new@example.com", "active")])

    def test_admin_undo_lets_the_next_cancellation_be_announced(self):
        _, p = self.buy(); a = self.admin(); page = "/club/person/" + p["id"]; self.sent.clear()
        for action in ("cancel", "undo", "cancel"): a(page); self.assertEqual(a.post(f"{page}/{action}"), 303)
        self.assertEqual([s[1] for s in self.sent].count("[TEST] Your Steel Crown membership is canceled"), 2)

    def test_admins_can_be_removed_and_change_passwords(self):
        b = self.admin(); path = "/club/setup/" + self.store.new_token("admin", "co@example.com", "Cofounder"); Browser(self.app)(path, {"password": "another good password"})
        co, me = self.store.admin("co@example.com", "email"), self.store.admin("admin@example.com", "email")
        other = Browser(self.app); other.jar["__Host-sc_admin"] = self.store.start_session("admin", co["id"]); self.assertEqual(other("/club"), 200)
        spare = "/club/setup/" + self.store.new_token("admin", "spare@example.com", "Spare")
        b("/club/settings"); self.assertEqual(b.post("/club/remove-admin", admin=me["id"]), 409)
        b("/club/settings"); self.assertEqual(self.confirm(b, "/club/remove-admin", admin=co["id"]), 303)
        self.assertEqual((other("/club"), Browser(self.app)(spare), self.store.admin(co["id"])), (303, 404, None))
        b("/club/settings"); self.assertEqual(self.confirm(b, "/club/password"), 303); setup = b.to
        self.assertEqual(b(setup, {"password": "a brand new password"}), 303); self.assertEqual(b("/club"), 303)
        self.assertEqual(b("/club/sign-in", self.GOOD), 403); self.assertEqual(b("/club/sign-in", {**self.GOOD, "password": "a brand new password"}), 200)

    def test_test_email(self):
        b = self.admin(); b("/club/settings"); self.sent.clear(); self.assertEqual(b.post("/club/test-email"), 303); self.assertEqual(self.sent[0][0], "admin@example.com")
        self.app.send = lambda *a: (_ for _ in ()).throw(OSError()); b("/club/settings"); self.assertEqual(b.post("/club/test-email"), 503)

    # HEMA Ratings
    FIGHTER = """<title>Ratings</title><h2>Ex &amp; <i>Fencer</i></h2><table><tbody><tr><td colspan="6"><strong>Longsword</strong></td></tr>
      <tr><td><a href="/periods/details/?ratingsetid=1">Mixed</a></td><td>December 2026</td><td> 7710
 (top 89.5%) </td><td>801.4</td><td>7000 (May 2026)</td><td>1,1</td></tr>
      <tr><td><a href="/periods/details/?ratingsetid=2">Women</a></td><td>December 2026</td><td>308</td><td>1169.8</td><td>308</td><td>1169.8</td></tr>
      <tr><td><a href="/periods/details/?ratingsetid=22">URG</a></td><td>May 2024</td><td></td><td>1180.7</td><td>579 (May 2024)</td><td>1240.2 (May 2024)</td></tr>
      <tr><td><a href="/periods/details/?ratingsetid=3">Sabre</a></td><td>May 2024</td><td>5</td><td>1999.9</td><td>5</td><td>1999.9</td></tr></tbody></table>"""

    def test_hema_ratings_card(self):
        found = hema.parse(self.FIGHTER); self.assertEqual(found["name"], "Ex & Fencer")
        self.assertEqual([(r["rating"], r["rank"], r["top"], r["best"]) for r in found["ratings"]], [("801.4", "7710", "89.5", "1"), ("1180.7", "", "", "1240.2")])
        with self.assertRaises(ValueError): hema.parse("<p>Down for maintenance</p>")
        b, p = self.buy(); b("/account"); self.assertNotIn("HEMA Ratings", b.html); b("/account/profile"); self.assertEqual(b.post("/account/ratings", link="hemaratings.com/fighters/details/12/"), 404)
        self.env["MEMBERSHIP_HEMA_RATINGS"] = "on"; asked = []; self.app.ratings = lambda n: (asked.append(n), {**found, "name": "<b>Ex"})[1]
        for bad in ("https://evil.example/fighters/details/12/", "https://hemaratings.com.evil.example/fighters/details/12", "https://hemaratings.com/clubs/details/12/", "http://hemaratings.com@evil.example/fighters/details/1"):
            b("/account/profile"); self.assertEqual(b.post("/account/ratings", link=bad), 400, bad)
        self.assertEqual(asked, []); b("/account/profile"); self.assertEqual(b.post("/account/ratings", link="https://hemaratings.com/fighters/details/12/"), 303)
        b(b.to); self.assertEqual(asked, [12])
        for text in ("801", "Rank 7,710, top 89.5%", "1,181", "Not ranked right now", "Best 1,240", "&lt;b&gt;Ex", 'href="https://hemaratings.com/fighters/details/12/"'): self.assertIn(text, b.html)
        a = self.admin(); page = "/club/person/" + p["id"]; a(page); self.assertIn("&lt;b&gt;Ex", a.html)
        self.assertEqual(a.post(page + "/ratings-remove"), 303); self.assertIsNone(self.store.person(p["id"])["hema_id"]); a(page); self.assertEqual(a.post(page + "/ratings", link="https://evil.example/12"), 400)
        a(page); self.assertEqual(a.post(page + "/ratings", link="hemaratings.com/fighters/details/12"), 303); self.assertEqual(self.store.person(p["id"])["hema_id"], 12); asked.pop()
        b("/account"); b.post(page + "/ratings", link="hemaratings.com/fighters/details/13"); self.assertEqual((b.to, asked), ("/club/sign-in", [12]))
        self.app.tick(); self.now += 6 * 86400; self.app.tick(); self.assertEqual(asked, [12]); self.now += 86400; self.app.tick(); self.app.tick(); self.assertEqual(asked, [12, 12])
        self.app.ratings = lambda n: (_ for _ in ()).throw(OSError()); self.now += 7 * 86400; self.app.tick(); self.assertEqual(self.store.person(p["id"])["hema_id"], 12)
        self.app.ratings = lambda n: (_ for _ in ()).throw(hema.Gone()); self.now += 86400; self.app.tick(); self.assertEqual((self.store.person(p["id"])["hema_id"], self.store.person(p["id"])["hema"]), (None, ""))
        self.app.ratings = lambda n: {"name": "Ex", "ratings": []}; b("/account/profile"); b.post("/account/ratings", link="hemaratings.com/fighters/details/12"); b(b.to); self.assertIn("No longsword rating yet", b.html)
        b("/account/profile"); self.assertEqual(b.post("/account/ratings-remove"), 303); b("/account"); self.assertNotIn("Longsword rating", b.html)

    def test_coaching_notes(self):
        b, p = self.buy(); other, q = self.buy(name="Other", email="other@example.com"); a = self.admin(); page = "/club/person/" + p["id"]
        b("/account"); self.assertNotIn("Coaching notes", b.html)
        for note, share in (("Great <b>footwork</b>\r\nNext: parries", "yes"), ("Watch the old knee injury", "no")): a(page); self.assertEqual(a.post(page + "/coaching", note=note, share=share), 303, a.html)
        a(page); self.assertIn("Watch the old knee injury", a.html); self.assertIn("Admins only", a.html)
        b("/account"); self.assertIn("Great &lt;b&gt;footwork&lt;/b&gt;\nNext: parries", b.html); self.assertNotIn("knee", b.html); other("/account"); self.assertNotIn("footwork", other.html)
        for bad in ({"note": "  ", "share": "yes"}, {"note": "x" * 2001, "share": "yes"}, {"note": "No choice made"}): a(page); self.assertEqual(a.post(page + "/coaching", **bad), 400)
        b("/account"); b.post(page + "/coaching", note="Fake", share="yes"); self.assertEqual(b.to, "/club/sign-in")
        private = next(n["id"] for n in self.store.coaching(p["id"], shared_only=False) if not n["shared"]); a(page)
        self.assertEqual(a.post(f"/club/person/{q['id']}/coaching-share", id=private), 404); b("/account"); self.assertNotIn("knee", b.html)
        a(page); a.post(page + "/coaching-share", id=private); b("/account"); self.assertIn("knee", b.html)
        a(page); a.post(page + "/coaching-hide", id=private); b("/account"); self.assertNotIn("knee", b.html)
        a(page); self.assertEqual(a.post(page + "/coaching-delete", id=private), 303); self.assertEqual(len(self.store.coaching(p["id"], shared_only=False)), 1)
        a(page); self.confirm(a, page + "/delete"); self.assertEqual(self.store.rows("SELECT * FROM coaching"), [])

    def test_photo_albums(self):
        b, p = self.buy(); other, q = self.buy(name="Other", email="other@example.com"); a = self.admin(); page, asked = "/club/person/" + p["id"], []
        self.app.albums = lambda url: (asked.append(url), {"title": "Fall <b>Open</b>", "cover": b"jpeg-bytes"})[1]
        for bad in ("http://photos.app.goo.gl/abcdefgh1", "https://photos.app.goo.gl.evil.example/abcdefgh1", "https://evil.example/https://photos.app.goo.gl/abcdefgh1", "https://photos.google.com/album/abcdefghijkl", "javascript:alert(1)", "https://photos.app.goo.gl/abc@evil.example"):
            for path in (page + "/album", "/club/albums"): a(page); self.assertEqual(a.post(path, link=bad), 400, bad)
        self.assertEqual(asked, []); good = "https://photos.app.goo.gl/abcdefgh1"; a(page); self.assertEqual(a.post(page + "/album", link=good), 303, a.html)
        b("/account"); self.assertIn("Fall &lt;b&gt;Open", b.html); self.assertIn(good, b.html)
        cover = re.search(r"/account/album\?id=\w+", b.html)[0]; self.assertEqual((b(cover), b.html, b.headers["Content-Type"]), (200, "jpeg-bytes", "image/jpeg"))
        self.assertEqual((other(cover), Browser(self.app)(cover)), (404, 303)); other("/account"); self.assertNotIn(good, other.html)
        a(page); self.assertEqual(a.post(page + "/album-remove", id=self.store.albums()[0]["id"]), 303); b("/account"); self.assertNotIn(good, b.html); self.assertEqual(b(cover), 404); self.assertEqual(len(self.store.albums()), 1)
        self.app.albums = lambda url: (_ for _ in ()).throw(OSError()); a(page); self.assertEqual(a.post(page + "/album", link=good + "2", title="Summer"), 303); b("/account"); self.assertIn("Summer", b.html)
        self.app.albums = lambda url: (_ for _ in ()).throw(google.Gone()); a(page); self.assertEqual(a.post(page + "/album", link=good + "3"), 404)
        a(page); self.confirm(a, page + "/delete"); self.assertEqual((len(self.store.albums()), self.store.album_people()), (2, {}))

    def test_album_list_and_who_was_there(self):
        people = [self.buy(name=n, email=n.lower() + "@example.com") for n in ("Ana", "Ben", "Cam")]; a = self.admin(); good = "https://photos.app.goo.gl/abcdefgh1"
        self.app.albums = lambda url: {"title": "Fall Open", "cover": b"jpeg-bytes"}; sees = lambda: [(b("/account"), good in b.html)[1] for b, _ in people]
        (_, ana), (_, ben), (_, cam) = people; a("/club/albums"); self.assertIn("No albums yet", a.html)
        self.assertEqual(a.post("/club/albums", link=good, **{"p_" + ana["id"]: "1", "p_" + ben["id"]: "1", "p_nobody": "1"}), 303, a.html); self.assertEqual(sees(), [True, True, False])
        a("/club/albums"); self.assertIn("Ana, Ben", a.html); album = "/club/albums/" + self.store.albums()[0]["id"]; self.assertEqual(a(album + "/cover"), 200)
        a(album); self.assertEqual(a.html.count("checked"), 2); self.assertEqual(a.post(album + "/save", title="Fall Open 2026", **{"p_" + cam["id"]: "1"}), 303); self.assertEqual(sees(), [False, False, True])
        page = "/club/person/" + ana["id"]; a(page); self.assertIn("Choose from your albums", a.html); self.assertEqual(a.post(page + "/album", album=album.split("/")[-1]), 303); self.assertEqual(sees(), [True, False, True])
        a("/club/albums"); a.post("/club/albums", link=good, **{"p_" + ben["id"]: "1"}); self.assertEqual((sees(), len(self.store.albums())), ([True, True, True], 1))
        b = people[1][0]
        for path in ("/club/albums", album, album + "/cover"): self.assertEqual((b(path), b.to), (303, "/club/sign-in"))
        for path in ("/club/albums", album + "/save", album + "/delete"): b("/account"); b.post(path, link=good + "9", title="x"); self.assertEqual(b.to, "/club/sign-in")
        a(album); self.assertEqual(a.post(album + "/delete"), 303); self.assertEqual((sees(), self.store.album_people()), ([False] * 3, {}))

    def test_album_previews_only_use_google(self):
        meta = '<meta property="og:title" content="Fall Open · Dec 5"><meta property="og:image" content="%s">'; cover = "https://lh3.googleusercontent.com/pw/abcDEF_123=w600-h315-p-k"
        self.assertEqual(google.details(meta % cover), ("Fall Open", cover)); self.assertEqual(google.details("<p>Hi</p>"), ("", ""))
        for bad in ("http://169.254.169.254/latest/meta-data", "https://lh3.googleusercontent.com.evil.example/pw/abcdefghijk", "https://lh3.googleusercontent.com@evil.example/abcdefghijk"): self.assertEqual(google.details(meta % bad)[1], "", bad)
        with self.assertRaises(google.Gone): google._Shared().redirect_request(None, None, 302, "", {}, "http://127.0.0.1/admin")
        picture = io.BytesIO(); Image.new("RGB", (600, 315), "red").save(picture, "JPEG"); self.assertEqual(Image.open(io.BytesIO(google.small(picture.getvalue()))).size, (480, 252))

    # Stripe messages and schedule
    def test_webhooks(self):
        b = Browser(self.app); b(self.invite(), {"name": "Example Fencer"}); sid = b.to.rsplit("/", 1)[1]; self.fake.complete(sid)
        def event(kind, thing, live=False, secret=WHSEC):
            raw = json.dumps({"id": "evt_1", "type": kind, "livemode": live, "data": {"object": thing}}).encode(); stamp = int(time.time())
            sig = hmac.new(secret.encode(), f"{stamp}.".encode() + raw, hashlib.sha256).hexdigest()
            return b(WEBHOOK, raw=raw, headers={"HTTP_STRIPE_SIGNATURE": f"t={stamp},v1={sig}"}, origin="")
        self.assertEqual((event("checkout.session.completed", {"id": sid}, secret="whsec_other"), event("checkout.session.completed", {"id": sid}, live=True)), (400, 400))
        self.assertIsNone(self.store.person_by("email", "fencer@example.com"))
        self.assertEqual([event("checkout.session.completed", {"id": sid}) for _ in range(2)], [200, 200])
        p = self.store.person_by("email", "fencer@example.com"); self.assertEqual(p["status"], "active")
        self.fake.renew(self.sub(p), ok=False); event("invoice.payment_failed", {"customer": p["customer"]}); self.assertEqual(self.store.person(p["id"])["status"], "past_due")
        self.assertEqual(event("customer.subscription.updated", {"customer": "cus_shop"}), 200)

    def test_reminders_and_backup(self):
        _, p = self.buy(); self.sent.clear(); self.now = at(2027, 2, 10); self.app.tick(); self.app.tick()
        self.assertEqual([s[1] for s in self.sent], ["[TEST] Your Steel Crown payment is coming up"])
        self.assertEqual(len(list(Path(self.dir, "backups").iterdir())), 1)
        self.fake.renew(self.sub(p)); self.store.update(p["id"], reminders=0); self.sent.clear(); self.now = at(2027, 3, 10); self.app.tick(); self.assertEqual(self.sent, [])

    def test_stripe_trouble_and_wrong_prices(self):
        next(iter(self.fake.db["prices"].values()))["unit_amount"] = 100; self.app.billing._prices = None
        b = Browser(self.app); self.assertEqual(b(self.invite(), {"name": "Example Fencer"}), 503)
        self.fake.v1.customers.create = lambda *a: (_ for _ in ()).throw(stripe.APIConnectionError("secret detail"))
        self.assertEqual(b(self.invite(email="x@example.com"), {"name": "X"}), 503); self.assertNotIn("secret detail", b.html)

    def test_off_until_configured_and_live_keys_refused(self):
        from server import application_factory
        for key in ("", "sk_live_FAKEONLY123", "rk_live_FAKEONLY123"):
            off = Membership({"MEMBERSHIP_STRIPE_TEST_KEY": key, "MEMBERSHIP_DATA_DIR": self.dir}); self.assertFalse(off.handles("/club"))
        for app, status in ((off, "404"), (self.app, "303")):
            seen = []; application_factory(membership=app)({"REQUEST_METHOD": "GET", "PATH_INFO": "/club", "wsgi.input": io.BytesIO()}, lambda s, h: seen.append(s[:3])); self.assertEqual(seen, [status])


if __name__ == "__main__":
    unittest.main()
