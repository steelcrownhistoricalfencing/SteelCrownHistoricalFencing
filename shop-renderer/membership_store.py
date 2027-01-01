"""Private records for memberships: people, links, sign-ins, admins and history.

One SQLite file on the server's private disk. No card numbers are ever stored.
Sign-in tokens and sessions are stored only as hashes.
"""
import contextlib
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

BACKUP_MARK = b"steel-crown-backup-1\n"
SCHEMA = """
CREATE TABLE IF NOT EXISTS people(id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
  phone TEXT NOT NULL DEFAULT '', emergency_name TEXT NOT NULL DEFAULT '', emergency_phone TEXT NOT NULL DEFAULT '',
  photo BLOB, waiver INTEGER NOT NULL DEFAULT 0, spond INTEGER NOT NULL DEFAULT 0, notes TEXT NOT NULL DEFAULT '',
  reminders INTEGER NOT NULL DEFAULT 1, customer TEXT UNIQUE, subscription TEXT, status TEXT NOT NULL DEFAULT 'none',
  period_end INTEGER, resumes INTEGER, retry INTEGER, card TEXT NOT NULL DEFAULT '', member_since INTEGER, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS payments(id TEXT PRIMARY KEY, person TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, amount INTEGER NOT NULL, refunded INTEGER NOT NULL, status TEXT NOT NULL, at INTEGER NOT NULL, receipt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS coaching(id TEXT PRIMARY KEY, person TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
  at INTEGER NOT NULL, who TEXT NOT NULL, text TEXT NOT NULL, shared INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS albums(id TEXT PRIMARY KEY, at INTEGER NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL UNIQUE, cover BLOB);
CREATE TABLE IF NOT EXISTS album_people(album TEXT NOT NULL REFERENCES albums(id) ON DELETE CASCADE,
  person TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE, PRIMARY KEY(album, person));
CREATE TABLE IF NOT EXISTS links(id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL COLLATE NOCASE,
  first_payment INTEGER, sent INTEGER NOT NULL, expires INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'open',
  customer TEXT, checkout TEXT, person TEXT, on_first INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS classes(id TEXT PRIMARY KEY, person TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE, at INTEGER NOT NULL, title TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tokens(hash TEXT PRIMARY KEY, purpose TEXT NOT NULL, subject TEXT NOT NULL, data TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY, role TEXT NOT NULL, subject TEXT NOT NULL, csrf TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS admins(id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attempts(key TEXT NOT NULL, at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS attempts_key ON attempts(key, at);
CREATE TABLE IF NOT EXISTS audit(at INTEGER NOT NULL, who TEXT NOT NULL, action TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sent(key TEXT PRIMARY KEY, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
LINK_SECONDS = 14 * 86400
TOKEN_SECONDS = {"signin": 900, "email": 3600, "admin": 86400, "code": 600}
SESSION_SECONDS = {"member": 30 * 86400, "admin": 12 * 3600}
PERSON_FIELDS = {"name", "email", "phone", "emergency_name", "emergency_phone", "photo", "waiver", "spond", "notes", "reminders",
                 "customer", "subscription", "status", "period_end", "resumes", "retry", "card", "member_since", "hema_id", "hema"}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=5, maxmem=64 * 1024 * 1024)
    return salt.hex() + "$" + key.hex()


def check_password(password, saved):
    salt = bytes.fromhex(saved.split("$")[0])
    return hmac.compare_digest(hash_password(password, salt), saved)


class Store:
    def __init__(self, directory, *, clock=time.time):
        self.directory, self.clock = Path(directory), clock
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.directory / "members.sqlite3"
        self.lock = threading.RLock()
        with self.tx() as db:
            db.executescript(SCHEMA)
            for old in {row["name"] for row in db.execute("PRAGMA table_info(admins)")} & {"totp", "last_step"}:
                db.execute(f"ALTER TABLE admins DROP COLUMN {old}")  # Phone-app codes, replaced by emailed ones.
            # A linked HEMA Ratings page and its last reading, then whether an invite pays for this month now and the rest on the 1st.
            for table, new in (("people", "hema_id INTEGER"), ("people", "hema TEXT NOT NULL DEFAULT ''"), ("links", "on_first INTEGER NOT NULL DEFAULT 0")):
                if new.split()[0] not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {new}")
        with contextlib.suppress(OSError):
            os.chmod(self.path, 0o600)
        self.secret = self.setting("secret") or self.setting("secret", secrets.token_hex(32))

    @contextlib.contextmanager
    def tx(self):
        with self.lock:
            db = sqlite3.connect(self.path, timeout=10)
            try:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA secure_delete=ON")
                with db:
                    yield db
            finally:
                db.close()

    def now(self):
        return int(self.clock())

    def rows(self, sql, *args):
        with self.tx() as db:
            return [dict(row) for row in db.execute(sql, args)]

    def row(self, sql, *args):
        found = self.rows(sql, *args)
        return found[0] if found else None

    def run(self, sql, *args):
        with self.tx() as db:
            return db.execute(sql, args).rowcount

    def setting(self, key, value=None):
        if value is not None:
            self.run("INSERT OR REPLACE INTO settings VALUES (?,?)", key, value)
            return value
        found = self.row("SELECT value FROM settings WHERE key=?", key)
        return found["value"] if found else None

    # People ------------------------------------------------------------
    def person(self, pid):
        return self.row("SELECT * FROM people WHERE id=?", pid)

    def person_by(self, field, value):
        if field not in {"email", "customer"}:
            raise ValueError(field)
        return self.row(f"SELECT * FROM people WHERE {field}=?", value) if value else None

    def add_person(self, name, email, customer):
        pid = secrets.token_hex(8)
        self.run("INSERT INTO people(id,name,email,customer,created) VALUES (?,?,?,?,?)", pid, name, email, customer, self.now())
        return self.person(pid)

    def update(self, pid, **changes):
        if not changes or set(changes) - PERSON_FIELDS:
            raise ValueError("Unknown field")
        self.run(f"UPDATE people SET {','.join(k + '=?' for k in changes)} WHERE id=?", *changes.values(), pid)

    def payments(self, pid):
        return self.rows("SELECT * FROM payments WHERE person=? ORDER BY at DESC", pid)

    def save_payments(self, pid, payments):
        with self.tx() as db:
            for p in payments:
                db.execute("INSERT OR REPLACE INTO payments VALUES (?,?,?,?,?,?,?,?)",
                           (p["id"], pid, p["kind"], p["amount"], p["refunded"], p["status"], p["at"], p["receipt"]))

    def classes(self, pid):
        return self.rows("SELECT * FROM classes WHERE person=? ORDER BY at DESC, title", pid)

    def bring_in(self, people):
        """Adds people with their Spond history. Repeating it replaces what Spond gave before and never touches Stripe's records."""
        with self.tx() as db:
            for p in people:
                old = db.execute("SELECT * FROM people WHERE email=?", (p["email"],)).fetchone()
                pid = old["id"] if old else secrets.token_hex(8)
                if old:
                    db.execute("UPDATE people SET spond=1, phone=CASE phone WHEN '' THEN ? ELSE phone END WHERE id=?", (p["phone"], pid))
                else:
                    db.execute("INSERT INTO people(id,name,email,phone,spond,created) VALUES (?,?,?,?,1,?)", (pid, p["name"], p["email"], p["phone"], self.now()))
                if p["since"] and not (old and old["member_since"] and old["member_since"] <= p["since"]):
                    db.execute("UPDATE people SET member_since=? WHERE id=?", (p["since"], pid))
                db.execute("DELETE FROM classes WHERE person=?", (pid,))
                db.execute("DELETE FROM payments WHERE person=? AND id LIKE 'spond!_%' ESCAPE '!'", (pid,))
                db.executemany("INSERT INTO classes VALUES (?,?,?,?)", [(secrets.token_hex(8), pid, at, title) for at, title in p["classes"]])
                db.executemany("INSERT INTO payments VALUES (?,?,?,?,0,'paid',?,'')", [("spond_" + secrets.token_hex(8), pid, kind, amount, at) for at, amount, kind in p["payments"]])

    def change_email(self, person, email):
        """Their unused invites follow, so one sent to the old address still reaches this account. Older sign-in and email-change links stop working."""
        with self.tx() as db:
            db.execute("DELETE FROM tokens WHERE subject IN (?,?)", (person["id"], "member:" + person["email"].lower()))
            db.execute("UPDATE people SET email=? WHERE id=?", (email, person["id"]))
            db.execute("UPDATE links SET email=? WHERE email=? AND state='open'", (email, person["email"]))

    def delete_person(self, pid):
        with self.tx() as db:
            person = db.execute("SELECT name, email FROM people WHERE id=?", (pid,)).fetchone()
            db.execute("DELETE FROM sessions WHERE role='member' AND subject=?", (pid,))
            db.execute("DELETE FROM tokens WHERE subject=?", (pid,))
            db.execute("DELETE FROM links WHERE person=? OR email=?", (pid, person["email"]))
            db.execute("UPDATE audit SET action=trim(replace(action||' ', ' '||?||' ', ' a deleted person '))", (person["name"],))
            db.execute("DELETE FROM people WHERE id=?", (pid,))

    # Coaching notes ------------------------------------------------------
    def coaching(self, pid, *, shared_only=True):
        """Newest first. Only an admin page may ask for the ones kept from the student."""
        return self.rows(f"SELECT * FROM coaching WHERE person=? {'AND shared=1' if shared_only else ''} ORDER BY at DESC, rowid DESC", pid)

    def add_coaching(self, pid, who, text, shared):
        self.run("INSERT INTO coaching VALUES (?,?,?,?,?,?)", secrets.token_hex(8), pid, self.now(), who, text, int(shared))

    # Photo albums --------------------------------------------------------
    def albums(self, pid=None):
        """Newest first: the club's whole list, or only the ones a person is in."""
        mine = "WHERE id IN (SELECT album FROM album_people WHERE person=?)" if pid else ""
        return self.rows(f"SELECT id, at, title, url, cover IS NOT NULL AS has_cover FROM albums {mine} ORDER BY at DESC, rowid DESC", *([pid] if pid else []))

    def album_people(self):
        """{album: {person, ...}}"""
        found = {}
        for r in self.rows("SELECT * FROM album_people"):
            found.setdefault(r["album"], set()).add(r["person"])
        return found

    def add_album(self, title, url, cover):
        aid = secrets.token_hex(8)
        self.run("INSERT INTO albums VALUES (?,?,?,?,?)", aid, self.now(), title, url, cover)
        return aid

    def put_in_album(self, album, people, *, only=False):
        """Adds people to an album. With only, everyone else is taken out."""
        with self.tx() as db:
            if only:
                db.execute("DELETE FROM album_people WHERE album=?", (album,))
            for pid in people:
                db.execute("INSERT OR IGNORE INTO album_people SELECT ?, id FROM people WHERE id=?", (album, pid))

    def album_cover(self, album, pid=None):
        if pid and not self.row("SELECT 1 FROM album_people WHERE album=? AND person=?", album, pid):
            return None
        found = self.row("SELECT cover FROM albums WHERE id=?", album)
        return found and found["cover"]

    # Personal links ----------------------------------------------------
    def new_link(self, kind, name, email, first_payment=None, on_first=False):
        lid = secrets.token_urlsafe(12)
        with self.tx() as db:
            db.execute("UPDATE links SET state='replaced' WHERE kind=? AND email=? AND state='open'", (kind, email))
            db.execute("INSERT INTO links(id,kind,name,email,first_payment,sent,expires,on_first) VALUES (?,?,?,?,?,?,?,?)",
                       (lid, kind, name, email, first_payment, self.now(), self.now() + LINK_SECONDS, int(on_first)))
        return self.link(lid)

    def link(self, lid):
        return self.row("SELECT * FROM links WHERE id=?", lid)

    def link_token(self, link):
        return link["id"] + "." + hmac.new(self.secret.encode(), f"link:{link['kind']}:{link['id']}".encode(), hashlib.sha256).hexdigest()[:40]

    def open_link(self, kind, token):
        """The link a person was sent, or None when forged, used, canceled or expired."""
        link = self.link(token.split(".")[0]) if isinstance(token, str) else None
        if (link and link["kind"] == kind and hmac.compare_digest(self.link_token(link).encode(), token.encode())
                and link["state"] == "open" and link["expires"] > self.now()):
            return link
        return None

    def waiting(self):
        return self.rows("SELECT * FROM links WHERE state='open' AND expires>? ORDER BY sent DESC", self.now())

    # One-time tokens and sign-ins ----------------------------------------
    def new_token(self, purpose, subject, data=""):
        token = secrets.token_urlsafe(32)
        with self.tx() as db:
            db.execute("DELETE FROM tokens WHERE expires<=?", (self.now(),))
            db.execute("INSERT INTO tokens VALUES (?,?,?,?,?)", (digest(token), purpose, subject, data, self.now() + TOKEN_SECONDS[purpose]))
        return token

    def peek_token(self, purpose, token):
        return self.row("SELECT * FROM tokens WHERE hash=? AND purpose=? AND expires>?", digest(token), purpose, self.now())

    def use_token(self, purpose, token):
        with self.tx() as db:
            found = db.execute("SELECT * FROM tokens WHERE hash=? AND purpose=? AND expires>?", (digest(token), purpose, self.now())).fetchone()
            if found and db.execute("DELETE FROM tokens WHERE hash=?", (found["hash"],)).rowcount == 1:
                return dict(found)
        return None

    def start_session(self, role, subject):
        token = secrets.token_urlsafe(32)
        with self.tx() as db:
            db.execute("DELETE FROM sessions WHERE expires<=?", (self.now(),))
            db.execute("INSERT INTO sessions VALUES (?,?,?,?,?)", (digest(token), role, subject, secrets.token_urlsafe(24), self.now() + SESSION_SECONDS[role]))
        return token

    def session(self, role, token):
        return self.row("SELECT * FROM sessions WHERE hash=? AND role=? AND expires>?", digest(token), role, self.now()) if token else None

    def end_sessions(self, role=None, subject=None, token=None):
        if token:
            self.run("DELETE FROM sessions WHERE hash=?", digest(token))
        elif subject:
            self.run("DELETE FROM sessions WHERE role=? AND subject=?", role, subject)
        else:
            self.run("DELETE FROM sessions")
            self.run("DELETE FROM tokens")

    def allow(self, key, limit, seconds):
        """Counts an attempt. False once there are too many."""
        key = digest(key)
        with self.tx() as db:
            db.execute("DELETE FROM attempts WHERE at<?", (self.now() - 86400,))
            count = db.execute("SELECT COUNT(*) FROM attempts WHERE key=? AND at>?", (key, self.now() - seconds)).fetchone()[0]
            if count >= limit:
                return False
            db.execute("INSERT INTO attempts VALUES (?,?)", (key, self.now()))
        return True

    def once(self, key):
        """True the first time only. For emails that must not repeat."""
        with self.tx() as db:
            return db.execute("INSERT OR IGNORE INTO sent VALUES (?,?)", (key, self.now())).rowcount == 1

    # Admins --------------------------------------------------------------
    def save_admin(self, name, email, password):
        with self.tx() as db:
            old = db.execute("SELECT id FROM admins WHERE email=?", (email,)).fetchone()
            aid = old["id"] if old else secrets.token_hex(8)
            db.execute("INSERT OR REPLACE INTO admins(id,name,email,password) VALUES (?,?,?,?)", (aid, name, email, hash_password(password)))
            db.execute("DELETE FROM sessions WHERE role='admin' AND subject=?", (aid,))
        return aid

    def delete_admin(self, aid):
        """Also ends their sign-ins and every unused setup link, in case they made one for themselves."""
        with self.tx() as db:
            db.execute("DELETE FROM sessions WHERE role='admin' AND subject=?", (aid,))
            db.execute("DELETE FROM tokens WHERE purpose='admin' OR (purpose='code' AND subject LIKE ?)", ("%" + aid + "%",))
            db.execute("DELETE FROM admins WHERE id=?", (aid,))

    def admin(self, value, field="id"):
        return self.row(f"SELECT * FROM admins WHERE {'email' if field == 'email' else 'id'}=?", value)

    def new_code(self, subject, seconds=TOKEN_SECONDS["code"]):
        """(ticket for the page, 6-digit code for the email). Good for one subject, 10 minutes unless told otherwise, and 5 guesses."""
        code = f"{secrets.randbelow(10**6):06d}"
        self.run("DELETE FROM tokens WHERE purpose='code' AND subject=?", subject)
        ticket = self.new_token("code", subject)
        self.run("UPDATE tokens SET data=?, expires=? WHERE hash=?", self._code_hash(ticket, code), self.now() + seconds, digest(ticket))
        return ticket, code

    def _code_hash(self, ticket, code):
        return hmac.new(self.secret.encode(), f"code:{ticket}:{code}".encode(), hashlib.sha256).hexdigest()

    def use_code(self, subject, ticket, code):
        code = "".join(c for c in code if c in "0123456789")
        found = self.peek_token("code", ticket)
        if not found or found["subject"] != subject:
            return False
        if not self.allow("code:" + ticket, 5, 3600):
            self.use_token("code", ticket)  # Too many guesses, so the code stops working.
            return False
        return hmac.compare_digest(found["data"], self._code_hash(ticket, code)) and self.use_token("code", ticket) is not None

    def log(self, who, action):
        self.run("INSERT INTO audit VALUES (?,?,?)", self.now(), who, action)

    def backup(self, keep=14):
        folder = self.directory / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / time.strftime("members-%Y%m%d.sqlite3", time.gmtime(self.now()))
        with self.lock, contextlib.closing(sqlite3.connect(self.path)) as source, contextlib.closing(sqlite3.connect(target)) as copy:
            source.backup(copy)
        with contextlib.suppress(OSError):
            os.chmod(target, 0o600)
        for old in sorted(folder.glob("members-*.sqlite3"))[:-keep]:
            old.unlink()
        return target

    def export(self, passphrase):
        """The whole database, encrypted so only the passphrase opens it."""
        salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
        with self.lock, contextlib.closing(sqlite3.connect(self.path)) as source, contextlib.closing(sqlite3.connect(":memory:")) as copy:
            source.backup(copy)
            data = copy.serialize()
        return BACKUP_MARK + salt + nonce + AESGCM(backup_key(passphrase, salt)).encrypt(nonce, data, BACKUP_MARK)


def backup_key(passphrase, salt):
    return hashlib.scrypt(passphrase.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)


def open_backup(data, passphrase):
    """The database bytes from an exported backup. Raises if the passphrase is wrong or the file was changed."""
    mark = len(BACKUP_MARK)
    if data[:mark] != BACKUP_MARK:
        raise ValueError("Not a membership backup")
    salt, nonce = data[mark:mark + 16], data[mark + 16:mark + 28]
    return AESGCM(backup_key(passphrase, salt)).decrypt(nonce, data[mark + 28:], BACKUP_MARK)
