"""Steel Crown memberships: personal links, member accounts and the club dashboard.

Off unless MEMBERSHIP_DATA_DIR and a Stripe key are set. Test mode by default;
real payments need every condition in membership_billing.live_problems. See the README section "Memberships and drop-ins".
"""
from datetime import datetime, time as clock_time, timedelta
from email.message import EmailMessage
from email.parser import BytesParser
from http.cookies import SimpleCookie, CookieError
import csv
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from urllib.parse import parse_qs

from PIL import Image, ImageOps
import stripe as stripe_sdk

from checkout import CheckoutError
from membership_billing import CURRENT, Billing, is_live, month_start, stripe_key, webhook_secret
import membership_albums as google
import membership_pages as pages
import membership_ratings as hema
from membership_store import TOKEN_SECONDS, Store, check_password, digest, hash_password
from order_mail import EMAIL, gmail
from owner_review import esc
from storefront import CONTACT, ORIGIN, SITE

LOG = logging.getLogger(__name__)
WEBHOOK = "/api/membership/webhook"
ROUTES = re.compile(r"/(join|drop-in|done|account|club)(/.*)?")
PHONE = re.compile(r"[0-9+().\- x]{0,30}")
PHOTO_BYTES = 8 * 1024 * 1024
NOTICES = {"set-up": "You're all set. Thank you for moving over!", "since": "Their start date is saved.", "invited": "The invites are on their way. If one doesn't send, it's listed under Recent changes in Settings.",
           "card": "Your card is up to date.", "card-due": "Your card is saved. Now tap Try payment again.", "saved": "Saved.", "photo": "Your photo is saved.", "photo-removed": "Your photo is removed.", "album": "The album is added.", "album-plain": "The album is added, but Google didn't give us a preview picture.", "album-removed": "The album is off their account. It's still in your album list.",
           "album-saved": "Saved. Everyone you ticked can see the album.", "album-deleted": "The album is off everyone's account. It's still in your Google Photos.",
           "coaching-shared": "Saved. They can see this note on their account.", "coaching-private": "Saved. Only admins can see this note.", "coaching-deleted": "The note is deleted.",
           "their-ratings": "Their HEMA Ratings are linked. Check that the name matches.", "their-ratings-removed": "Their HEMA Ratings are removed.", "ratings": "Your HEMA Ratings are linked.", "ratings-removed": "Your HEMA Ratings are removed.",
           "email-sent": "Check your new email for a confirmation link.", "email": "Your email is changed.", "undo": "Welcome back! Your membership continues as before.",
           "canceled": "Your membership is canceled. You won't be charged again.", "paid": "Payment received. Thank you!", "welcome": "Welcome to Steel Crown! Your membership is set up.",
           "drop-in": "You're paid. See you in class!", "processing": "Your bank payment is processing, which can take a few days. Please don't pay again.",
           "paused": "Payments are paused.", "resumed": "Payments are back on.", "waived": "That payment is waived.", "refunded": "The refund is on its way.",
           "deleted": "Their details are deleted.", "link-canceled": "That link no longer works.", "refreshed": "Everything matches Stripe.",
           "links": "Links updated.", "undone": "The cancellation is undone.", "stopped": "Their membership is canceled.",
           "admin-removed": "They can no longer open the dashboard.", "test-email": "Test email sent. Check your inbox."}
# A fixed hash keeps sign-in equally slow when the email is unknown.
DUMMY = hash_password("not a real password")
# Pages worth returning to after signing in, such as one linked from an email.
RETURN = re.compile(r"/club/(person/[0-9a-f]{16}|albums|settings)")
# One photo at a time, because opening a big one takes a lot of memory.
PHOTOS = threading.Lock()


class PrivateLog(logging.Filter):
    """Keeps personal links, sign-in links and queries out of the web server's request log."""
    SECRET = re.compile(r"(/(?:join|drop-in|account/sign-in|account/email|club/setup)/|\?)[^\s\"]+")

    def filter(self, record):
        if isinstance(record.args, dict):
            record.args.update({k: self.SECRET.sub(r"\1[private]", v) for k, v in record.args.items() if isinstance(v, str) and k in {"r", "U", "f"}})
            record.args.update({"q": "[private]"} if record.args.get("q") else {})
        return True


class Membership:
    def __init__(self, env=None, *, client=None, send=gmail, clock=time.time, background=True, extra_form_hosts="", ratings=hema.fetch, albums=google.fetch):
        self.env, self.send, self.clock = os.environ if env is None else env, send, clock
        self.background, self.form_hosts, self.ratings, self.albums = background, extra_form_hosts, ratings, albums
        self._client, self._ready, self._lock, self._ticker = client, None, threading.Lock(), None

    def enabled(self):
        return bool(self.env.get("MEMBERSHIP_DATA_DIR")) and (self._client is not None or bool(stripe_key(self.env)))

    def handles(self, path):
        return self.enabled() and (path == WEBHOOK or bool(ROUTES.fullmatch(path)))

    def _load(self):
        with self._lock:
            if self._ready is None:
                store = Store(self.env["MEMBERSHIP_DATA_DIR"], clock=self.clock)
                self._ready = store, Billing(self.env, store, client=self._client)
            return self._ready

    store = property(lambda self: self._load()[0])
    billing = property(lambda self: self._load()[1])

    @property
    def base(self):
        return self.env.get("MEMBERSHIP_BASE_URL", ORIGIN).rstrip("/")

    # Email -----------------------------------------------------------------
    def mail_on(self):
        return bool(EMAIL.fullmatch(self.env.get("SHOP_MAIL_USER", "")) and self.env.get("SHOP_MAIL_PASSWORD"))

    def mail(self, to, subject, text, attachment=None):
        if not self.mail_on():
            return False
        message = EmailMessage()
        message["From"], message["To"] = f'Steel Crown Historical Fencing <{self.env["SHOP_MAIL_USER"]}>', to
        message["Subject"], message["Reply-To"] = ("" if is_live(self.env) else "[TEST] ") + " ".join(subject.split()), CONTACT
        message.set_content(text + "\n\nSteel Crown Historical Fencing\n")
        message.add_alternative(pages.email(subject, text), subtype="html")
        if attachment:
            message.add_attachment(attachment[1], maintype="application", subtype="octet-stream", filename=attachment[0])
        self.send(self.env["SHOP_MAIL_USER"], self.env["SHOP_MAIL_PASSWORD"], message)
        return True

    def mail_once(self, key, to, subject, text):
        """Claimed before sending, so two messages at once can't both send. Released if sending fails."""
        if self.store.once(key):
            try:
                self.mail(to, subject, text)
            except Exception:
                self.store.run("DELETE FROM sent WHERE key=?", key)
                raise

    @staticmethod
    def _safely(work, *args):
        """One failure must not stop everything after it. The hourly check tries again."""
        try:
            work(*args)
        except Exception as error:
            LOG.warning("Membership work needs a retry (%s).", type(error).__name__)

    def _later(self, work, *args):
        """Runs after the reply, so slow or broken email never delays a page or reveals who has an account."""
        threading.Thread(target=self._safely, args=(work, *args), daemon=True).start() if self.background else self._safely(work, *args)

    def link_url(self, link):
        return f"{self.base}/{link['kind']}/{self.store.link_token(link)}"

    def send_link(self, link):
        first, until = link["name"].split()[0], pages.day(link["expires"])
        if link["on_first"]:
            subject, text = "Set up your Steel Crown membership", (f"Hi {first},\n\nWe're moving membership payments from Spond to our own website. You'll still use Spond to sign up for classes.\n\nSetting up takes about a minute. "
                             f"You'll pay $60 for {pages.local(self.store.now()):%B} now, then $60 on the 1st of each month. You can change your card or cancel anytime from your account.\n\n")
        elif link["kind"] == "join":
            subject, text = "You're invited to join Steel Crown", f"Hi {first},\n\nIt was great having you in class. If you'd like to keep training with us, you can join here. It takes about a minute.\n\n"
        else:
            subject, text = "Your Steel Crown drop-in class", f"Hi {first},\n\nWe're looking forward to seeing you. You can pay $20 for your class here, before you come or when you arrive.\n\n"
        try:
            return self.mail(link["email"], subject, f"{text}{self.link_url(link)}\n\nThis link is just for you and works until {until}. Questions? Just reply.")
        except Exception as error:
            LOG.warning("Membership link email failed (%s).", type(error).__name__)
            return False

    def send_links(self, links):
        for link in links:
            if not self.send_link(link):
                self.store.log("Email", f"the invite for {link['name']} didn't send. Use Resend, or copy the link")

    def announce(self, pid):
        """Emails that follow from someone's current state. Each goes out once."""
        p = self.store.person(pid)
        first, sign_in = p["name"].split()[0], self.base + "/account"
        key = f"{pid}:{p['subscription']}:{p['period_end']}"
        if p["status"] == "past_due":
            self.mail_once("failed:" + key, p["email"], "Your Steel Crown payment didn't go through", f"Hi {first},\n\nYour $60 membership payment didn't go through. This is usually an expired card. You can keep training while you sort it out.\n\nSign in to change your card and try again:\n{sign_in}")
            self.mail_once("failed-club:" + key, CONTACT, f"Payment failed: {p['name']}", f"{p['name']}'s $60 payment didn't go through. Nobody is cut off automatically.\n\n{self.base}/club/person/{pid}")
        elif p["status"] in {"ending", "ended"}:
            until = f"You can keep training until {pages.day(p['period_end'])}. " if p["status"] == "ending" else ""
            self.mail_once(f"canceled:{pid}:{p['subscription']}", p["email"], "Your Steel Crown membership is canceled", f"Hi {first},\n\nYour membership is canceled. {until}You won't be charged again. We hope to see you back sometime.\n\n{sign_in}")
            self.mail_once(f"canceled-club:{pid}:{p['subscription']}", CONTACT, f"Membership canceled: {p['name']}", f"{p['name']} canceled. {until.replace('You', 'They')}\n\n{self.base}/club/person/{pid}")

    def undo_cancel(self, person):
        self.billing.undo_cancel(person)
        # So a later cancellation is announced again.
        self.store.run("DELETE FROM sent WHERE key IN (?,?)", *(f"{k}:{person['id']}:{person['subscription']}" for k in ("canceled", "canceled-club")))

    def refresh(self, pid):
        self.billing.sync(pid)
        self.announce(pid)

    def welcome(self, person, link):
        joined = link["kind"] == "join"
        what = "Your membership is set up." if joined else "Your $20 drop-in is paid."
        if link["on_first"] and person["period_end"]:
            what += f" Your next payment is $60 on {pages.day(person['period_end'])}."
        self.mail_once("welcome:" + link["id"], person["email"], "Your membership is set up" if link["on_first"] else "Welcome to Steel Crown" if joined else "You're paid for class",
                       f"Hi {person['name'].split()[0]},\n\n{what} You can see your payments and update your details here:\n{self.base}/account\n\nIf you haven't signed the waiver yet, please do it before you train:\n{SITE}/Waiver/")
        self.mail_once("joined-club:" + link["id"], CONTACT, ("New member: " if joined else "Drop-in paid: ") + person["name"],
                       f"{person['name']} {'joined' if joined else 'paid for a drop-in'}. Check their waiver and Spond.\n\n{self.base}/club/person/{person['id']}")

    # HEMA Ratings -------------------------------------------------------------
    def ratings_on(self):
        return self.env.get("MEMBERSHIP_HEMA_RATINGS") == "on"

    def read_rating(self, pid, fighter):
        """Saves someone's current longsword ratings. Unlinks them if HEMA Ratings no longer shows them."""
        try:
            found = self.ratings(fighter)
        except hema.Gone:
            self.store.update(pid, hema_id=None, hema="")
            raise
        self.store.update(pid, hema_id=fighter, hema=json.dumps({**found, "at": self.store.now()}))

    def refresh_ratings(self):
        """Weekly for each linked person, at most one try a day and never faster than HEMA Ratings asks."""
        now = self.store.now()
        for p in self.store.rows("SELECT id, hema_id, hema FROM people WHERE hema_id IS NOT NULL"):
            if now - json.loads(p["hema"])["at"] >= 7 * 86400 and self.store.once(f"rating:{p['id']}:{now // 86400}"):
                self._safely(self.read_rating, p["id"], p["hema_id"])
                if self.background:
                    time.sleep(3)

    # Scheduled work -----------------------------------------------------------
    def start(self):
        """Hourly check with Stripe, payment reminders and a daily backup."""
        if self._ticker is None and self.enabled():
            def loop():
                while True:
                    try:
                        self.tick()
                    except Exception as error:
                        LOG.warning("Membership check needs a retry (%s).", type(error).__name__)
                    time.sleep(3600)
            self._ticker = threading.Thread(target=loop, daemon=True, name="memberships")
            self._ticker.start()

    def first_admin(self):
        """With no admins yet, emails a setup link to MEMBERSHIP_FIRST_ADMIN ("EMAIL NAME"), so it never has to be copied from a server log."""
        email, _, name = self.env.get("MEMBERSHIP_FIRST_ADMIN", "").partition(" ")
        if (not (EMAIL.fullmatch(email) and name.strip() and self.mail_on()) or self.store.row("SELECT 1 FROM admins")
                or self.store.row("SELECT 1 FROM tokens WHERE purpose='admin' AND expires>?", self.store.now())):
            return
        token = self.store.new_token("admin", email.lower(), name.strip())
        try:
            self.mail(email, "Set up your club dashboard login", f"Hi {name.split()[0]},\n\nChoose a password for the Steel Crown dashboard here. This link works once, for 24 hours.\n\n{self.base}/club/setup/{token}")
        except Exception:
            self.store.use_token("admin", token)
            raise

    def tick(self):
        now = self.store.now()
        self._safely(self.first_admin)
        for p in self.store.rows("SELECT id FROM people WHERE customer IS NOT NULL"):
            self._safely(self.refresh, p["id"])
        for link in self.store.rows("SELECT * FROM links WHERE state='used' AND person IS NOT NULL AND sent>?", now - 30 * 86400):
            self._safely(self.welcome, self.store.person(link["person"]), link)
        for p in self.store.rows("SELECT * FROM people WHERE status='active' AND reminders=1 AND period_end>? AND period_end<=?", now, now + 3 * 86400):
            self._safely(self.mail_once, f"remind:{p['id']}:{p['period_end']}", p["email"], "Your Steel Crown payment is coming up", f"Hi {p['name'].split()[0]},\n\nYour $60 membership renews on {pages.day(p['period_end'])}. You don't need to do anything.\n\nTo change your card, turn off these reminders or cancel:\n{self.base}/account")
        if self.store.once("backup:" + time.strftime("%Y%m%d", time.gmtime(now))):
            self.store.backup()
        self._safely(self.send_backup)
        if self.ratings_on():
            self._safely(self.refresh_ratings)

    def send_backup(self):
        """A weekly encrypted copy to the club's inbox, so losing the server doesn't lose the records."""
        now, passphrase = self.store.now(), self.env.get("MEMBERSHIP_BACKUP_PASSPHRASE", "")
        if len(passphrase) < 16 or not self.mail_on() or now - int(self.store.setting("backup_sent") or 0) < 7 * 86400:
            return
        data, name = self.store.export(passphrase), f"steel-crown-members-{pages.local(now):%Y-%m-%d}.backup"
        if len(data) > 17_000_000:
            LOG.warning("The membership backup is too big to email.")
            return
        self.mail(CONTACT, "Weekly membership backup", "This is an encrypted copy of the membership records. It opens only with the backup passphrase.\n\nKeep the newest few and delete older ones.", (name, data))
        self.store.setting("backup_sent", str(now))

    def backup_note(self):
        sent = int(self.store.setting("backup_sent") or 0)
        return (f"The last encrypted copy was emailed to the club on {pages.day(sent, True)}." if sent else "Weekly emailed copies start once the club's email and a backup passphrase are set up.")

    def webhook(self, raw, signature):
        if not webhook_secret(self.env):
            return 503, {"error": "Membership webhook is not configured."}
        try:
            self.billing.verify_event(raw, signature)
            event = json.loads(raw)
            if event["livemode"] is not is_live(self.env):
                raise ValueError
            kind, thing = event["type"], event["data"]["object"]
        except (stripe_sdk.SignatureVerificationError, ValueError, KeyError, TypeError):
            return 400, {"error": "Invalid webhook."}
        try:
            if kind.startswith("checkout.session."):
                if self.store.row("SELECT 1 FROM links WHERE checkout=?", thing.get("id")):
                    person, link = self.billing.finish(thing["id"])
                    if person:
                        self.welcome(person, link)
            else:
                person = self.store.person_by("customer", thing.get("id") if kind.startswith("customer.") and thing.get("object") == "customer" else thing.get("customer"))
                if person:
                    self.refresh(person["id"])
                if kind in {"charge.dispute.created", "radar.early_fraud_warning.created"}:
                    self.mail_once("alert:" + event["id"], CONTACT, "A payment needs your attention in Stripe", "Someone disputed a payment, or a bank reported one as possibly fraudulent. Check it in Stripe before its deadline.")
        except Exception as error:
            LOG.warning("Membership webhook will be retried (%s).", type(error).__name__)
            return 503, {"error": "Try again later."}
        return 200, {"received": True}

    # Requests ---------------------------------------------------------------------
    def handle(self, environ, start_response):
        return Request(self, environ, start_response).reply()


class Request:
    def __init__(self, app, environ, start_response):
        self.app, self.store, self.billing, self.environ, self.start_response = app, app.store, app.billing, environ, start_response
        self.method, self.path = environ.get("REQUEST_METHOD", "GET"), environ.get("PATH_INFO", "").rstrip("/") or "/"
        self.query = {k: v[0] for k, v in parse_qs(environ.get("QUERY_STRING", "")[:2048], max_num_fields=8).items()}
        self.cookies, self.nonce, self.fields, self.files = [], secrets.token_urlsafe(18), {}, {}
        self.secure = app.base.startswith("https://")
        try:
            self.jar = {k: v.value for k, v in SimpleCookie(environ.get("HTTP_COOKIE", "")[:4096]).items()}
        except CookieError:
            self.jar = {}

    # Replies
    def send(self, body, code=200, content="text/html; charset=utf-8", extra=()):
        data = body.replace(pages.BANNER, "" if is_live(self.app.env) else pages.TEST_BANNER).encode() if isinstance(body, str) else body
        phrases = {200: "OK", 303: "See Other", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict", 413: "Payload Too Large", 429: "Too Many Requests", 503: "Service Unavailable"}
        headers = [("Content-Type", content), ("Content-Length", str(len(data))), ("Cache-Control", "no-store, private"), ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                   ("Referrer-Policy", "same-origin"), ("X-Robots-Tag", "noindex, nofollow"), ("Cross-Origin-Opener-Policy", "same-origin"),
                   # Browsers also apply form-action to where a form redirects.
                   ("Content-Security-Policy", f"default-src 'none'; img-src 'self' {SITE}; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; manifest-src 'self'; script-src 'nonce-{self.nonce}'; "
                                               f"base-uri 'none'; frame-ancestors 'none'; form-action 'self' https://checkout.stripe.com https://billing.stripe.com {self.app.form_hosts}".strip()), *extra]
        if self.secure:
            headers.append(("Strict-Transport-Security", "max-age=31536000"))
        self.start_response(f"{code} {phrases[code]}", headers + [("Set-Cookie", c) for c in self.cookies])
        return [data]

    def go(self, url):
        return self.send("", 303, extra=[("Location", url)])

    def cookie_name(self, name):
        return ("__Host-" if self.secure else "") + "sc_" + name

    def set_cookie(self, name, value, age):
        self.cookies.append(f"{self.cookie_name(name)}={value}; Path=/; Max-Age={age}; HttpOnly; SameSite=Lax" + ("; Secure" if self.secure else ""))

    def get_cookie(self, name):
        return self.jar.get(self.cookie_name(name), "")

    # Checks
    def read(self):
        if self.environ.get("HTTP_ORIGIN") != self.app.base:
            raise CheckoutError(403, "Please open the page again and retry.")
        length, kind = int(self.environ.get("CONTENT_LENGTH") or 0), self.environ.get("CONTENT_TYPE", "")
        upload = self.path in {"/account/photo", "/club/spond"}
        role = "admin" if self.path.startswith("/club") else "member"
        if upload and not self.store.session(role, self.get_cookie(role)):
            raise CheckoutError(403, "Please sign in first.")  # Before reading a big file from a stranger.
        if not 0 <= length <= (PHOTO_BYTES + 4096 if upload else 16384):
            raise CheckoutError(413, "That file is too big. Choose one under 8 MB." if upload else "That was too long.")
        raw = self.environ["wsgi.input"].read(length)
        if upload:
            if not kind.startswith("multipart/form-data"):
                raise CheckoutError(400, "Choose a file first.")
            form = BytesParser().parsebytes(b"Content-Type: " + kind.encode("latin-1") + b"\r\n\r\n" + raw)
            for part in form.get_payload() if form.is_multipart() else []:
                name = part.get_param("name", header="content-disposition")
                if name in {"photo", "file"}:
                    self.files[name] = part.get_payload(decode=True) or b""
                elif name:
                    self.fields[name] = (part.get_payload(decode=True) or b"").decode()
        else:
            self.fields = {k: v[0].strip() for k, v in parse_qs(raw.decode(), max_num_fields=500 if self.path.startswith(("/club/albums", "/club/spond")) else 20, keep_blank_values=True).items()}

    def visitor(self):
        """The visitor's address as Render's front door reports it, or "" elsewhere. Only used to limit tries, and only kept as a hash."""
        try:
            ip = ipaddress.ip_address(self.environ.get("HTTP_CF_CONNECTING_IP", ""))
        except ValueError:
            return ""
        return str(ip if ip.version == 4 else ipaddress.ip_network((ip, 64), strict=False))

    def may_try(self, area, email, seconds, *, visitor, everyone, here, anywhere):
        """Limits sign-in tries per visitor first, so one stranger can't use up everyone's or block one person's."""
        ip, allow = self.visitor(), self.store.allow
        return ((not ip or allow(f"{area}-ip:{ip}", visitor, seconds)) and allow(f"{area}-all", everyone, seconds)
                and allow(f"{area}:{email}:{ip}", here, seconds) and allow(f"{area}:{email}", anywhere, seconds))

    def signed_in(self, role):
        session = self.store.session(role, self.get_cookie(role))
        who = session and (self.store.person(session["subject"]) if role == "member" else self.store.admin(session["subject"]))
        if who and self.method == "POST" and not hmac.compare_digest(self.fields.get("csrf", "").encode(), session["csrf"].encode()):
            raise CheckoutError(403, "This page is out of date. Reload it and try again.")
        return (who, session["csrf"]) if who else (None, "")

    def send_code(self, admin, subject, why):
        if not self.store.allow("send-code:" + admin["id"], 10, 900):
            raise CheckoutError(429, "Too many codes. Wait 15 minutes.")
        ticket, code = self.store.new_code(subject)
        try:
            sent = self.app.mail(admin["email"], "Your Steel Crown code", f"Your code is {code}\n\nIt's for: {why}. It works once, for 10 minutes.\n\nIf this wasn't you, someone knows your password. Change it right away.")
        except Exception as error:
            LOG.warning("Membership code email failed (%s).", type(error).__name__)
            sent = False
        if not sent:
            raise CheckoutError(503, "We couldn't email your code. Check that the club's email is connected.")
        return ticket

    def confirmed(self, admin, csrf, what, passphrase=False):
        """None once the admin enters an emailed code for exactly this action. Otherwise, the page asking for it."""
        keep = {k: v for k, v in self.fields.items() if k not in {"csrf", "code", "ticket", "passphrase"}}
        subject = admin["id"] + ":" + digest(json.dumps([self.path, keep], sort_keys=True))
        ticket, error = self.fields.get("ticket", ""), ""
        if ticket:
            if self.store.use_code(subject, ticket, self.fields.get("code", "")):
                return None
            if not self.store.peek_token("code", ticket):
                # Expired, or too many wrong guesses.
                raise CheckoutError(403, "That code has expired. Start again.")
            error = "That code didn't match. Check the newest email."
        else:
            ticket = self.send_code(admin, subject, what)
        return self.send(pages.confirm_action(what, admin["email"], self.path, keep, ticket, csrf, error, passphrase), 403 if error else 200)

    def text(self, name, label, limit=100, required=True):
        value = " ".join(self.fields.get(name, "").split())
        if (required and not value) or len(value) > limit or not value.isprintable():
            raise CheckoutError(400, f"Please check the {label}.")
        return value

    def email(self, name="email"):
        value = self.fields.get(name, "").strip().lower()
        if len(value) > 254 or not EMAIL.fullmatch(value):
            raise CheckoutError(400, "Please enter a valid email address.")
        return value

    def date(self, name, longest):
        """A chosen day, at 11 AM or noon in Charlotte."""
        try:
            chosen = datetime.strptime(self.fields.get(name, ""), "%Y-%m-%d").date()
        except ValueError:
            raise CheckoutError(400, "Please choose a date.") from None
        today = pages.local(self.store.now()).date()
        if not today < chosen <= today + timedelta(days=longest):
            raise CheckoutError(400, f"Choose a date from tomorrow up to {longest} days from now.")
        return int(datetime.combine(chosen, clock_time(12), pages.CLUB_TIME).timestamp())

    def past_day(self, text):
        try:
            stamp = int(datetime.combine(datetime.strptime(text, "%Y-%m-%d").date(), clock_time(12), pages.CLUB_TIME).timestamp())
        except (TypeError, ValueError):
            raise CheckoutError(400, "Please choose a date.") from None
        if not datetime(2000, 1, 1, tzinfo=pages.CLUB_TIME).timestamp() <= stamp <= self.store.now() + 86400:
            raise CheckoutError(400, "That date can't be right. Choose one that isn't in the future.")
        return stamp

    def back(self, code):
        """Where Go back leads after an error: the page the person was on, if there is one."""
        area, page, item, *_ = self.path.strip("/").split("/") + ["", ""]
        if area in {"join", "drop-in"}:
            target = self.path if code != 409 else "/account"
        elif area == "club":
            target = f"/club/{page}/{item}" if page in {"person", "new"} else f"/club/{page}" if page in {"albums", "spond"} else "/club/settings" if page in {"admins", "remove-admin", "password", "test-email", "backup", "links", "lockdown"} else "/club"
        else:
            target = "/account/sign-in" if page == "sign-in" else "/account/profile" if page in {"profile", "photo", "ratings", "email"} else "/account"
        return ("/club" if area == "club" else "/account") if self.method == "GET" and target == self.path else target

    def reply(self):
        try:
            if self.path == WEBHOOK:
                length = int(self.environ.get("CONTENT_LENGTH") or 0)
                code, data = self.app.webhook(self.environ["wsgi.input"].read(length), self.environ.get("HTTP_STRIPE_SIGNATURE", "")) if self.method == "POST" and 0 < length <= 262144 else (400, {"error": "Invalid webhook."})
                return self.send(json.dumps(data), code, "application/json")
            if self.method not in {"GET", "POST"}:
                raise CheckoutError(405, "That isn't supported.")
            if self.method == "POST":
                self.read()
            area, *rest = self.path.strip("/").split("/")
            return {"join": self.personal, "drop-in": self.personal, "done": self.done, "account": self.account, "club": self.club}[area](*rest)
        except CheckoutError as e:
            return self.send(pages.message("That didn't work", e.message, f'<p><a class="btn" href="{esc(self.back(e.code))}">Go back</a></p>'), e.code)
        except (ValueError, TypeError):
            return self.send(pages.message("That didn't work", "Please go back and check what you entered."), 400)
        except stripe_sdk.StripeError as error:
            LOG.warning("Membership request couldn't reach Stripe (%s).", type(error).__name__)
            return self.send(pages.message("We couldn't reach Stripe", "Please try again in a minute. If you were paying, check your account before you pay again."), 503)
        except Exception as error:
            LOG.warning("Membership request failed (%s).", type(error).__name__)
            return self.send(pages.message("Something went wrong", "Please try again in a minute. If you were paying, check your account before you pay again."), 503)

    # Personal links
    def pay_proof(self, link):
        return link["id"] + "." + hmac.new(self.store.secret.encode(), b"pay:" + link["id"].encode(), hashlib.sha256).hexdigest()

    def personal(self, token="", *extra):
        kind = self.path.strip("/").split("/")[0]
        link = None if extra or self.store.setting("links") == "off" else self.store.open_link(kind, token)
        if link is None:
            return self.send(pages.try_a_class(), 200 if not token else 404)
        if self.method == "GET":
            return self.send(pages.join(link, self.path, self.store.now()) if kind == "join" else pages.drop_in(link, self.path))
        if not self.store.allow("pay:" + link["id"], 10, 3600):
            raise CheckoutError(429, "Too many tries. Please wait an hour or email us.")
        url = self.billing.checkout(link, self.text("name", "name"), self.app.base)
        self.set_cookie("pay", self.pay_proof(link), 3600)
        return self.go(url)

    def done(self):
        person, link = self.billing.finish(self.query.get("session", ""))
        if person is None:
            return self.send(pages.message("You haven't paid yet", "Nothing was charged.", f'<p><a class="btn main" href="{self.app.link_url(link)}">Try again</a></p>'))
        self.app._later(self.app.welcome, person, link)
        pending = any(p["status"] == "pending" for p in self.store.payments(person["id"]))
        said = "processing" if pending else "set-up" if link["on_first"] else "welcome" if link["kind"] == "join" else "drop-in"
        already = self.signed_in("member")[0]
        # Only the browser that opened the personal link is signed in, only once, and only to the account that link made.
        # Someone else may have been asked to pay, so a link never opens an account that already existed.
        new = person["created"] >= link["sent"] and not self.store.row("SELECT 1 FROM links WHERE person=? AND state='used' AND id!=?", person["id"], link["id"])
        if not (already and already["id"] == person["id"]):
            if not (new and hmac.compare_digest(self.get_cookie("pay").encode(), self.pay_proof(link).encode()) and self.store.once("signed-in:" + link["id"])):
                return self.send(pages.message("Thank you", NOTICES[said], '<p><a class="btn main" href="/account/sign-in">Sign in to your account</a></p>'))
            self.set_cookie("member", self.store.start_session("member", person["id"]), 30 * 86400)
            self.set_cookie("pay", "", 0)
        return self.go("/account?notice=" + said)

    # Member account
    def account(self, page="", token="", *extra):
        post, store, billing = self.method == "POST", self.store, self.billing
        if extra:
            raise CheckoutError(404, "That page doesn't exist.")
        if page == "app.webmanifest":
            return self.send(json.dumps({"name": "Steel Crown", "short_name": "Steel Crown", "start_url": "/account", "scope": "/", "display": "standalone", "background_color": "#0c0c0e", "theme_color": "#000000",
                                         "icons": [{"src": pages.LOGO, "sizes": "1254x1254", "type": "image/png"}]}), content="application/manifest+json")
        if page == "sign-in":
            return self.sign_in(token)
        if page == "email" and token:
            found = store.peek_token("email", token)
            if not found:
                raise CheckoutError(404, "This link has expired or was already used.")
            if not post:
                return self.send(pages.confirm("Confirm your new email", f"Use {found['data']} to sign in from now on?", self.path, "Confirm"))
            found = store.use_token("email", token)
            person = found and store.person(found["subject"])
            if not person or store.person_by("email", found["data"]):
                raise CheckoutError(409, "That email can't be used.")
            billing.change_email(person, found["data"])
            store.change_email(person, found["data"])
            store.end_sessions("member", person["id"])
            self.app._later(self.app.mail, person["email"], "Your Steel Crown email was changed", "Your sign-in email was changed. If this wasn't you, reply to this email right away.")
            return self.send(pages.message("Your email is changed", "Sign in again with your new email.", '<p><a class="btn main" href="/account/sign-in">Sign in</a></p>'))
        person, csrf = self.signed_in("member")
        if not person:
            return self.go("/account/sign-in")
        pid = person["id"]
        if token:
            raise CheckoutError(404, "That page doesn't exist.")
        if not post:
            if not page:
                mine = {} if store.setting("links") == "off" else {l["kind"]: l for l in reversed(store.waiting()) if l["email"].lower() == person["email"].lower()}
                link, invite = mine.get("drop-in"), mine.get("join")
                said = self.query.get("notice")
                if said == "card":
                    billing.sync(pid)
                    person = store.person(pid)
                    said = "card-due" if person["status"] == "past_due" else said
                return self.send(pages.account(person, store.payments(pid), csrf, NOTICES.get(said, ""), self.app.link_url(link) if link else "", store.now(), self.app.ratings_on(), store.coaching(pid), store.albums(pid), store.classes(pid), (invite, self.app.link_url(invite)) if invite else None))
            if page == "profile":
                return self.send(pages.profile(person, csrf, NOTICES.get(self.query.get("notice"), ""), self.app.ratings_on()))
            if page == "cancel" and person["status"] in {"active", "past_due", "paused"}:
                return self.send(pages.cancel(person, csrf, store.now()))
            if page == "album":
                return self.cover(self.query.get("id", ""), pid)
            if page == "photo" and person["photo"]:
                return self.send(person["photo"], content="image/jpeg")
            return self.go("/account")
        if not store.allow("change:" + pid, 60, 3600):
            raise CheckoutError(429, "Too many changes. Please wait a little while.")
        if page == "sign-out":
            store.end_sessions(token=self.get_cookie("member"))
            self.set_cookie("member", "", 0)
            return self.go("/account/sign-in")
        if page == "card":
            return self.go(billing.card_page(person, self.app.base))
        if page == "pay-now":
            billing.pay_now(person)
            # A bank payment takes days, so it isn't "received" yet.
            return self.go("/account?notice=" + ("processing" if any(p["status"] == "pending" for p in store.payments(pid)) else "paid"))
        if page == "cancel":
            billing.cancel(person)
            self.app._later(self.app.announce, pid)
            return self.go("/account?notice=canceled")
        if page == "undo":
            self.app.undo_cancel(person)
            return self.go("/account?notice=undo")
        if page == "profile":
            phones = {k: self.fields.get(k, "") for k in ("phone", "emergency_phone")}
            if not all(PHONE.fullmatch(v) for v in phones.values()):
                raise CheckoutError(400, "Please check the phone numbers.")
            store.update(pid, name=self.text("name", "name"), emergency_name=self.text("emergency_name", "emergency contact", required=False), reminders=int(self.fields.get("reminders") == "1"), **phones)
            return self.go("/account/profile?notice=saved")
        if page == "photo":
            store.update(pid, photo=self.photo(self.files.get("photo", b"")))
            return self.go("/account/profile?notice=photo")
        if page == "photo-remove":
            store.update(pid, photo=None)
            return self.go("/account/profile?notice=photo-removed")
        if page == "ratings" and self.app.ratings_on():
            self.link_ratings(pid, "ratings:" + pid, 5)
            return self.go("/account?notice=ratings")
        if page == "ratings-remove":
            store.update(pid, hema_id=None, hema="")
            return self.go("/account/profile?notice=ratings-removed")
        if page == "email":
            email = self.email()
            if not self.app.mail_on():
                raise CheckoutError(503, "Email isn't connected yet, so this can't be changed right now.")
            if not store.allow("email:" + pid, 3, 3600):
                raise CheckoutError(429, "Please wait an hour before trying again.")
            if not store.person_by("email", email):
                link = f"{self.app.base}/account/email/{store.new_token('email', pid, email)}"
                self.app._later(self.app.mail, email, "Confirm your new email", f"Use this link to confirm your new Steel Crown sign-in email. It works for one hour.\n\n{link}")
            return self.go("/account/profile?notice=email-sent")
        raise CheckoutError(404, "That page doesn't exist.")

    def cover(self, album, pid=None):
        """An album's saved cover. Members can only see covers of albums they're in."""
        picture = self.store.album_cover(album, pid)
        if not picture:
            raise CheckoutError(404, "That picture doesn't exist.")
        return self.send(picture, content="image/jpeg")

    def add_album(self, admin):
        """The album for a pasted link, new or already listed. Returns (album ID, whether it has a cover)."""
        url, title = self.fields.get("link", ""), self.text("title", "album name", 80, required=False)
        if not google.LINK.fullmatch(url):
            raise CheckoutError(400, "That doesn't look like a shared album link. In Google Photos, open the album, choose Share, then Create link, and copy that.")
        known = self.store.row("SELECT id, cover IS NOT NULL AS has_cover FROM albums WHERE url=?", url)
        if known:
            return known["id"], bool(known["has_cover"])
        if not self.store.allow("album:" + admin["id"], 100, 3600):
            raise CheckoutError(429, "That's a lot of albums. Please wait an hour.")
        try:
            found = self.app.albums(url)
        except google.Gone:
            raise CheckoutError(404, "Google can't open that album. Check that sharing by link is turned on for it.") from None
        except (OSError, ValueError) as error:
            LOG.warning("Google Photos couldn't be read (%s).", type(error).__name__)
            found = {"title": "", "cover": None}  # The link still works without a preview.
        return self.store.add_album(title or found["title"] or "Photos", url, found["cover"]), bool(found["cover"])

    def ticked(self):
        return [name[2:] for name, value in self.fields.items() if name.startswith("p_") and value == "1"]

    def club_albums(self, album, action, admin, csrf, said):
        store, who = self.store, admin["name"]
        if not album:
            if self.method == "GET":
                return self.send(pages.albums(store.albums(), store.album_people(), self.people(), csrf, said))
            aid, cover = self.add_album(admin)
            store.put_in_album(aid, self.ticked())
            store.log(who, "added a photo album")
            return self.go("/club/albums?notice=" + ("album" if cover else "album-plain"))
        found = next((a for a in store.albums() if a["id"] == album), None)
        if not found:
            raise CheckoutError(404, "We couldn't find that album.")
        if self.method == "GET":
            if action == "cover":
                return self.cover(album)
            if not action:
                return self.send(pages.album(found, store.album_people().get(album, set()), self.people(), csrf))
        elif action == "save":
            store.run("UPDATE albums SET title=? WHERE id=?", self.text("title", "album name", 80), album)
            store.put_in_album(album, self.ticked(), only=True)
            store.log(who, f"changed who is in the album {self.fields['title'].strip()}")
            return self.go("/club/albums?notice=album-saved")
        elif action == "delete":
            store.run("DELETE FROM albums WHERE id=?", album)
            store.log(who, f"removed the album {found['title']}")
            return self.go("/club/albums?notice=album-deleted")
        raise CheckoutError(404, "That page doesn't exist.")

    def link_ratings(self, pid, who, limit):
        """Members link their own page, and admins can do it for them."""
        found = hema.LINK.fullmatch(self.fields.get("link", ""))
        if not found:
            raise CheckoutError(400, "That doesn't look like a HEMA Ratings profile. Open the fencer's page on hemaratings.com and copy its address.")
        if not self.store.allow(who, limit, 3600):
            raise CheckoutError(429, "Please wait an hour before trying again.")
        try:
            self.app.read_rating(pid, int(found[1]))
        except hema.Gone:
            raise CheckoutError(404, "HEMA Ratings doesn't have that profile. Check the link and try again.") from None
        except (OSError, ValueError) as error:
            LOG.warning("HEMA Ratings couldn't be read (%s).", type(error).__name__)
            raise CheckoutError(503, "We couldn't read HEMA Ratings just now. Please try again later.") from None

    def sign_in(self, token):
        store = self.store
        if token:
            if not store.peek_token("signin", token):
                raise CheckoutError(404, "This sign-in link has expired or was already used. Please ask for a new one.")
            if self.method == "GET":
                return self.send(pages.confirm("Sign in", "Continue to your Steel Crown account.", self.path, "Sign in"))
            found = store.use_token("signin", token)
            if not found or not store.person(found["subject"]):
                raise CheckoutError(404, "This sign-in link was already used. Please ask for a new one.")
            return self.let_in(store.person(found["subject"]))
        if self.method == "GET":
            return self.go("/account") if self.signed_in("member")[0] else self.send(pages.sign_in())
        email, ticket = self.email(), self.fields.get("ticket", "")
        if ticket:
            if store.use_code("member:" + email, ticket, self.fields.get("code", "")):
                person = store.person_by("email", email)
                if person:
                    return self.let_in(person)
            elif store.peek_token("code", ticket):
                return self.send(pages.sign_in_code(email, ticket, "That code didn't match. Check the newest email."), 403)
            return self.send(pages.sign_in("That code has expired. Please ask for a new one."), 403)
        ticket = secrets.token_urlsafe(32)  # Looks the same when there are too many requests or no account.
        if self.may_try("signin", email, 3600, visitor=40, everyone=200, here=4, anywhere=8):
            ticket, code = store.new_code("member:" + email, TOKEN_SECONDS["signin"])
            def work():
                person = store.person_by("email", email)
                if person:
                    link = f"{self.app.base}/account/sign-in/{store.new_token('signin', person['id'])}"
                    self.app.mail(person["email"], "Your Steel Crown sign-in link", f"Hi {person['name'].split()[0]},\n\nUse this to sign in. It works once, for 15 minutes.\n\n{link}\n\nOr type the code on the page where you asked to sign in.\n\nYour code is {code}\n\nNever share this code. If you didn't ask for it, you can ignore this email.")
            self.app._later(work)
        return self.send(pages.sign_in_code(email, ticket))

    def let_in(self, person):
        """Signs a member in, and ends the unused link or code from the same email."""
        self.store.run("DELETE FROM tokens WHERE (purpose='signin' AND subject=?) OR (purpose='code' AND subject=?)", person["id"], "member:" + person["email"].lower())
        self.set_cookie("member", self.store.start_session("member", person["id"]), 30 * 86400)
        return self.go("/account")

    @staticmethod
    def photo(data):
        """Re-encoded, so hidden location data and anything that isn't a picture is dropped."""
        try:
            with PHOTOS, Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
                if not 0 < image.width * image.height <= 50_000_000:
                    raise ValueError
                if image.format == "JPEG" and not image.info.get("progressive"):
                    image.draft("RGB", (800, 800))  # Shrinks while reading, so big photos stay cheap.
                elif image.width * image.height > 16_000_000:
                    raise ValueError
                small = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), (400, 400))
            out = io.BytesIO()
            small.save(out, "JPEG", quality=85)
            return out.getvalue()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise CheckoutError(400, "That file isn't a photo we can use. Try a JPEG or PNG.") from None

    # Club dashboard
    def club(self, page="", item="", action="", *extra):
        post, store, billing = self.method == "POST", self.store, self.billing
        if extra:
            raise CheckoutError(404, "That page doesn't exist.")
        if page == "sign-in":
            return self.club_sign_in()
        if page == "setup" and not action:
            return self.club_setup(item)
        admin, csrf = self.signed_in("admin")
        if not admin:
            if not post and RETURN.fullmatch(self.path):
                self.set_cookie("next", self.path, 1800)
            return self.go("/club/sign-in")
        said, who, now = NOTICES.get(self.query.get("notice"), ""), admin["name"], store.now()
        if page == "sign-out" and post:
            store.end_sessions(token=self.get_cookie("admin"))
            self.set_cookie("admin", "", 0)
            return self.go("/club/sign-in")
        if page == "" and not post:
            pick = self.query.get("show", "all")
            return self.send(pages.dashboard(self.people(), self.months(), store.waiting(), csrf, said, self.query.get("q", "")[:100], pick if pick in dict(pages.FILTERS) else "all", now, self.app.mail_on()))
        if page == "refresh" and post:
            for p in store.rows("SELECT id FROM people WHERE customer IS NOT NULL"):
                self.app.refresh(p["id"])
            return self.go("/club?notice=refreshed")
        if page == "new" and item in {"join", "drop-in"}:
            if not post:
                known = store.person(self.query.get("person", "")) or {"name": "", "email": ""}
                today = pages.local(now).date()
                return self.send(pages.new_link(item, csrf, known["name"], known["email"], (today + timedelta(days=1), today + timedelta(days=28))))
            if store.setting("links") == "off":
                raise CheckoutError(409, "Links are paused. Turn them back on in Settings.")
            email, known = self.email(), store.person_by("email", self.email())
            if known and known["status"] in CURRENT:
                raise CheckoutError(409, f"{known['name']} already has a membership.")
            first = self.date("first_payment", 28) if item == "join" and self.fields.get("first_payment") else None
            link = store.new_link(item, self.text("name", "name"), email, first, item == "join" and not first and self.fields.get("pays") == "first")
            store.log(who, f"made a {'membership invite' if item == 'join' else 'drop-in link'} for {link['name']}")
            self.app.send_link(link)
            return self.go(f"/club/link/{link['id']}" + ("?sent=1" if self.app.mail_on() else ""))
        if page == "link":
            link = store.link(item)
            if not link or link["state"] != "open" or link["expires"] <= now:
                raise CheckoutError(404, "That link has been used, canceled or has expired.")
            if not post and not action:
                return self.send(pages.show_link(link, self.app.link_url(link), csrf, self.query.get("sent") == "1", self.nonce))
            if post and action == "resend":
                if not self.app.send_link(link):
                    raise CheckoutError(503, "The email didn't send. Copy the link instead.")
                return self.go(f"/club/link/{item}?sent=1")
            if post and action == "cancel":
                with billing.paying:
                    billing.close_pages([store.link(item)])
                    store.run("UPDATE links SET state='canceled' WHERE id=? AND state='open'", item)
                store.log(who, f"canceled a link for {link['name']}")
                return self.go("/club?notice=link-canceled")
        if page == "spond" and not action:
            return self.club_spond(item, who, csrf, said)
        if page == "albums":
            return self.club_albums(item, action, admin, csrf, said)
        if page == "person":
            return self.club_person(item, action, admin, csrf, said)
        if page in {"people.csv", "payments.csv"} and not post:
            store.log(who, f"downloaded {page.split('.')[0]}")
            return self.export(page)
        if page == "settings" and not post:
            return self.settings(admin, csrf, said)
        if page == "admins" and post:
            name, email = self.text("name", "name"), self.email()
            ask = self.confirmed(admin, csrf, f"Make {name} ({email}) an admin")
            if ask:
                return ask
            store.log(who, f"made an admin setup link for {name}")
            return self.settings(admin, csrf, "", f"{self.app.base}/club/setup/{store.new_token('admin', email, name)}")
        if page == "remove-admin" and post:
            other = store.admin(self.fields.get("admin", ""))
            if not other or other["id"] == admin["id"]:
                raise CheckoutError(409, "You can't remove that admin.")
            ask = self.confirmed(admin, csrf, f"Remove {other['name']} ({other['email']}) as an admin")
            if ask:
                return ask
            store.delete_admin(other["id"])
            store.log(who, f"removed {other['name']} as an admin")
            self.app._later(self.app.mail, CONTACT, "An admin was removed", f"{who} removed {other['name']} from the club dashboard.")
            return self.go("/club/settings?notice=admin-removed")
        if page == "password" and post:
            ask = self.confirmed(admin, csrf, "Change your password")
            if ask:
                return ask
            store.log(who, "started a password change")
            return self.go(f"/club/setup/{store.new_token('admin', admin['email'], admin['name'])}")
        if page == "test-email" and post:
            if not store.allow("test-email", 5, 3600):
                raise CheckoutError(429, "Please wait an hour before sending another test.")
            try:
                sent = self.app.mail(admin["email"], "Your club email works", f"Hi {who.split()[0]},\n\nThis is a test. If you can read it, sign-in links, receipts and reminders can go out.\n\n{self.app.base}/club")
            except Exception as error:
                LOG.warning("Membership test email failed (%s).", type(error).__name__)
                sent = False
            if not sent:
                raise CheckoutError(503, "The test email didn't send. Check the club's email address and app password.")
            return self.go("/club/settings?notice=test-email")
        if page == "backup" and post:
            passphrase = self.fields.get("passphrase", "")
            if self.fields.get("ticket") and len(passphrase) < 16:
                raise CheckoutError(400, "Use at least 16 characters for the backup passphrase.")
            ask = self.confirmed(admin, csrf, "Download an encrypted backup", passphrase=True)
            if ask:
                return ask
            store.log(who, "downloaded an encrypted backup")
            name = f"steel-crown-members-{pages.local(now):%Y-%m-%d}.backup"
            return self.send(store.export(passphrase), content="application/octet-stream", extra=[("Content-Disposition", f'attachment; filename="{name}"')])
        if page == "links" and post:
            store.setting("links", "off" if self.fields.get("state") == "off" else "on")
            store.log(who, "paused all links" if store.setting("links") == "off" else "turned links back on")
            return self.go("/club/settings?notice=links")
        if page == "lockdown" and post:
            ask = self.confirmed(admin, csrf, "Sign everyone out and pause all links")
            if ask:
                return ask
            store.setting("links", "off")
            store.end_sessions()
            store.log(who, "signed everyone out and paused links")
            return self.go("/club/sign-in")
        raise CheckoutError(404, "That page doesn't exist.")

    def settings(self, admin, csrf, said, link=""):
        store = self.store
        return self.send(pages.settings(admin["id"], store.rows("SELECT id,name,email FROM admins ORDER BY name"), store.rows("SELECT * FROM audit ORDER BY rowid DESC LIMIT 50"), store.setting("links") == "off", csrf, said, link, self.app.backup_note()))

    def club_spond(self, item, who, csrf, said):
        """Brings in a tidied JSON file of Spond's downloads (format in README.md), then invites the people in it."""
        store = self.store
        if self.method == "GET" and not item:
            return self.send(pages.spond([p for p in self.people() if p["status"] == "none"], {l["email"].lower(): l for l in store.waiting() if l["kind"] == "join"}, csrf, said, store.now()))
        if self.method == "POST" and not item:
            people = self.spond_file(self.files.get("file", b""))
            store.bring_in(people)
            store.log(who, f"brought in Spond history for {len(people)} people")
            return self.send(pages.spond([p for p in self.people() if p["status"] == "none"], {l["email"].lower(): l for l in store.waiting() if l["kind"] == "join"}, csrf,
                                         f"Done: {len(people)} people, {sum(len(p['classes']) for p in people):,} classes and {sum(len(p['payments']) for p in people):,} payments.", store.now()))
        if self.method == "POST" and item == "invite":
            if store.setting("links") == "off":
                raise CheckoutError(409, "Links are paused. Turn them back on in Settings.")
            picked = [p for p in self.people() if self.fields.get("p_" + p["id"]) == "1" and p["status"] == "none"]
            if not picked:
                raise CheckoutError(400, "Tick at least one person first.")
            links = [store.new_link("join", p["name"], p["email"], None, True) for p in picked]
            store.log(who, f"made membership invites for {len(links)} people")
            self.app._later(self.app.send_links, links)
            return self.go("/club?notice=invited")
        raise CheckoutError(404, "That page doesn't exist.")

    def spond_file(self, raw):
        """Everything is checked before anything is saved."""
        try:
            people, seen = [], set()
            for p in json.loads(raw.decode("utf-8-sig"))["people"]:
                name, email, phone = (str(p.get(k) or "").strip() for k in ("name", "email", "phone"))
                email = email.lower()
                if not (0 < len(name) <= 100 and EMAIL.fullmatch(email) and len(email) <= 254 and email not in seen):
                    raise CheckoutError(400, f"Check the name and email for {name[:100] or 'the person with no name'}. Nothing was saved.")
                seen.add(email)
                classes = [(self.past_day(d), str(title).strip()[:100] or "Class") for d, title in p.get("classes", [])]
                payments = [(self.past_day(d), cents, kind) for d, cents, kind in p.get("payments", [])]
                if any(type(cents) is not int or not 0 < cents <= 1_000_000 or kind not in {"membership", "drop_in"} for _, cents, kind in payments):
                    raise CheckoutError(400, f"Check the payments for {name}. Nothing was saved.")
                since = self.past_day(p["since"]) if p.get("since") else min((x[0] for x in classes + payments), default=None)
                people.append({"name": name, "email": email, "phone": phone if PHONE.fullmatch(phone) else "", "since": since, "classes": classes, "payments": payments})
            if not 0 < len(people) <= 300:
                raise ValueError
            return people
        except (ValueError, KeyError, TypeError, AttributeError):
            raise CheckoutError(400, "That isn't the tidied Spond file. Nothing was saved.") from None

    def club_person(self, pid, action, admin, csrf, said):
        store, billing, who = self.store, self.billing, admin["name"]
        person = store.person(pid)
        if not person:
            raise CheckoutError(404, "We couldn't find that person.")
        if self.method == "GET":
            if action == "photo" and person["photo"]:
                return self.send(person["photo"], content="image/jpeg")
            if action:
                raise CheckoutError(404, "That page doesn't exist.")
            return self.send(pages.person(person, store.payments(pid), csrf, said, store.now(), self.app.ratings_on(), store.coaching(pid, shared_only=False), store.albums(pid), store.albums(), store.classes(pid)))
        back = f"/club/person/{pid}?notice="
        if action == "notes":
            notes = self.fields.get("notes", "").replace("\r\n", "\n")[:2000]
            store.update(pid, notes=notes, waiver=int(self.fields.get("waiver") == "1"), spond=int(self.fields.get("spond") == "1"))
            return self.go(back + "saved")
        if action == "since":
            store.update(pid, member_since=self.past_day(self.fields.get("since", "")))
            store.log(who, f"changed the start date for {person['name']}")
            return self.go(back + "since")
        if action == "album":
            aid, cover = (self.fields["album"], True) if self.fields.get("album") else self.add_album(admin)
            store.put_in_album(aid, [pid])
            store.log(who, f"added a photo album for {person['name']}")
            return self.go(back + ("album" if cover else "album-plain"))
        if action == "album-remove":
            store.run("DELETE FROM album_people WHERE album=? AND person=?", self.fields.get("id", ""), pid)
            store.log(who, f"took {person['name']} out of a photo album")
            return self.go(back + "album-removed")
        if action == "coaching":
            note, share = self.fields.get("note", "").replace("\r\n", "\n").strip(), self.fields.get("share")
            if not 0 < len(note) <= 2000 or share not in {"yes", "no"}:
                raise CheckoutError(400, "Write a note of up to 2,000 characters.")
            store.add_coaching(pid, who, note, share == "yes")
            store.log(who, f"added a {'shared' if share == 'yes' else 'private'} coaching note for {person['name']}")
            return self.go(back + ("coaching-shared" if share == "yes" else "coaching-private"))
        if action in {"coaching-share", "coaching-hide", "coaching-delete"}:
            words, sql = {"coaching-share": ("shared", "UPDATE coaching SET shared=1"), "coaching-hide": ("hid", "UPDATE coaching SET shared=0"),
                                   "coaching-delete": ("deleted", "DELETE FROM coaching")}[action]
            if not store.run(sql + " WHERE id=? AND person=?", self.fields.get("id", ""), pid):
                raise CheckoutError(404, "That note is already gone.")
            store.log(who, f"{words} a coaching note for {person['name']}")
            return self.go(back + {"shared": "coaching-shared", "hid": "coaching-private", "deleted": "coaching-deleted"}[words])
        if action == "ratings" and self.app.ratings_on():
            self.link_ratings(pid, "ratings:" + admin["id"], 60)
            store.log(who, f"linked HEMA Ratings for {person['name']}")
            return self.go(back + "their-ratings")
        if action == "ratings-remove":
            store.update(pid, hema_id=None, hema="")
            store.log(who, f"removed HEMA Ratings for {person['name']}")
            return self.go(back + "their-ratings-removed")
        if action == "pause":
            until = self.date("until", 365)
            billing.pause(person, until)
            store.log(who, f"paused {person['name']} until {pages.day(until, True)}")
            return self.go(back + "paused")
        simple = {"resume": (billing.resume, "resumed payments for", "resumed"), "undo": (self.app.undo_cancel, "undid the cancellation for", "undone"),
                  "waive": (billing.waive, "waived a payment for", "waived"), "cancel": (billing.cancel, "canceled the membership of", "stopped")}
        if action in simple:
            work, words, done = simple[action]
            work(person)
            store.log(who, f"{words} {person['name']}")
            if action == "cancel":
                self.app._later(self.app.announce, pid)
            return self.go(back + done)
        if action == "refund":
            payment = next((p for p in store.payments(pid) if p["id"] == self.fields.get("payment")), None)
            if not payment:
                raise CheckoutError(404, "We couldn't find that payment.")
            ask = self.confirmed(admin, csrf, f"Refund {pages.usd(payment['amount'])} to {person['name']}")
            if ask:
                return ask
            billing.refund(person, self.fields.get("payment", ""))
            store.log(who, f"refunded a payment for {person['name']}")
            return self.go(back + "refunded")
        if action == "delete":
            ask = self.confirmed(admin, csrf, f"Permanently delete {person['name']}'s details")
            if ask:
                return ask
            with billing.paying:
                billing.close_pages(store.rows("SELECT * FROM links WHERE email=? AND state!='used'", person["email"]))
                billing.end_now(person)
                store.delete_person(pid)
            store.log(who, "deleted a person's details")
            return self.go("/club?notice=deleted")
        raise CheckoutError(404, "That page doesn't exist.")

    def club_sign_in(self):
        if self.method == "GET":
            return self.send(pages.admin_sign_in())
        store, email = self.store, self.fields.get("email", "").lower()
        ticket = self.fields.get("ticket", "")
        if ticket:
            admin = store.admin(email, "email")
            if not (admin and store.use_code("signin:" + admin["id"], ticket, self.fields.get("code", ""))):
                if store.peek_token("code", ticket):
                    return self.send(pages.admin_code(email, ticket, "That code didn't match. Check the newest email."), 403)
                return self.send(pages.admin_sign_in("That code has expired. Please sign in again."), 403)
            store.log(admin["name"], "signed in")
            self.set_cookie("admin", store.start_session("admin", admin["id"]), 12 * 3600)
            back = self.get_cookie("next")
            self.set_cookie("next", "", 0)
            return self.go(back if RETURN.fullmatch(back) else "/club")
        if not self.may_try("club", email, 900, visitor=20, everyone=60, here=8, anywhere=24):
            return self.send(pages.admin_sign_in("Too many tries. Wait 15 minutes."), 429)
        admin = store.admin(email, "email")
        right = check_password(self.fields.get("password", "")[:200], admin["password"] if admin else DUMMY)
        if not (admin and right):
            return self.send(pages.admin_sign_in("That email or password isn't right."), 403)
        return self.send(pages.admin_code(admin["email"], self.send_code(admin, "signin:" + admin["id"], "signing in to the club dashboard")))

    def club_setup(self, token):
        store = self.store
        found = store.peek_token("admin", token)
        if not found:
            raise CheckoutError(404, "This setup link has expired or was already used.")
        if self.method == "GET":
            return self.send(pages.admin_setup(found["data"], found["subject"], self.path))
        password = self.fields.get("password", "")
        if not 12 <= len(password) <= 200:
            return self.send(pages.admin_setup(found["data"], found["subject"], self.path, "Use at least 12 characters for the password."), 400)
        if not store.use_token("admin", token):
            raise CheckoutError(404, "This setup link was already used.")
        store.save_admin(found["data"], found["subject"], password)
        store.log(found["data"], "set up their admin login")
        self.app._later(self.app.mail, CONTACT, "A club admin login was set up", f"{found['data']} ({found['subject']}) set up or changed their login for the club dashboard. If you didn't expect this, open Settings and choose Sign everyone out.\n\n{self.app.base}/club/settings")
        return self.go("/club/sign-in")

    def people(self):
        drops = {r["person"]: r["n"] for r in self.store.rows("SELECT person, COUNT(*) n FROM payments WHERE kind='drop_in' AND status='paid' AND refunded=0 GROUP BY person")}
        return [{**p, "drops": drops.get(p["id"], 0)} for p in self.store.rows("SELECT * FROM people ORDER BY name COLLATE NOCASE")]

    def months(self):
        today = pages.local(self.store.now())
        keys = [((today.year * 12 + today.month - 1 - back) // 12, (today.month - 1 - back) % 12 + 1) for back in range(5, -1, -1)]
        totals = {k: {"label": datetime(k[0], k[1], 1).strftime("%b"), "total": 0, "drops": 0} for k in keys}
        for p in self.store.rows("SELECT * FROM payments WHERE status='paid'"):
            at = pages.local(p["at"])
            month = totals.get((at.year, at.month))
            if month:
                month["total"] += p["amount"] - p["refunded"]
                month["drops"] += p["kind"] == "drop_in" and not p["refunded"]
        return list(totals.values())

    def export(self, page):
        out = io.StringIO()
        writer = csv.writer(out)
        # A leading quote stops spreadsheets from running text as a formula.
        safe = lambda v: "'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" and v else v
        date = lambda stamp: pages.local(stamp).strftime("%Y-%m-%d") if stamp else ""
        if page == "people.csv":
            writer.writerow(["Name", "Email", "Phone", "Status", "Next date", "Member since", "Drop-ins", "Waiver", "Spond", "Emergency contact", "Emergency phone"])
            for p in self.people():
                writer.writerow(map(safe, [p["name"], p["email"], p["phone"], pages.STATUS[p["status"]][0], date(p["period_end"]), date(p["member_since"]), p["drops"], "Yes" if p["waiver"] else "No", "Yes" if p["spond"] else "No", p["emergency_name"], p["emergency_phone"]]))
        else:
            writer.writerow(["Date", "Name", "Type", "Status", "Amount", "Refunded"])
            for p in self.store.rows("SELECT payments.*, people.name FROM payments JOIN people ON people.id=person ORDER BY at DESC"):
                writer.writerow(map(safe, [date(p["at"]), p["name"], ("Drop-in" if p["kind"] == "drop_in" else "Membership") + (" (Spond)" if p["id"].startswith("spond_") else ""), p["status"], p["amount"] / 100, p["refunded"] / 100]))
        return self.send("\ufeff" + out.getvalue(), content="text/csv; charset=utf-8", extra=[("Content-Disposition", f'attachment; filename="steel-crown-{page}"')])
