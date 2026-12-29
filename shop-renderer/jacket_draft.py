"""Owner-only check of a jacket as an unconfirmed Printful draft.

Printful charges only when an order is confirmed. Nothing here confirms one.
Delete the draft in the Printful dashboard after looking at it.
"""
import hmac
import secrets
from urllib.parse import parse_qs

from checkout import CheckoutError, digest, normalized_name
from draft_ledger import LookupUnavailable
from named_jacket import FILES, named_item_matches, named_items
from owner_review import ORIGIN, document, esc
from production_orders import REF
from production_preflight import ProductionHold
from standard_jacket import VARIANTS, jacket_line, jacket_quote

PATH = "/owner/jacket-draft"
RECIPIENT = {"name": "DRAFT CHECK - DO NOT SHIP", "address1": "100 N Tryon St", "city": "Charlotte",
             "state_code": "NC", "country_code": "US", "zip": "28202"}
HEADERS = [("Cache-Control", "no-store, private"), ("X-Content-Type-Options", "nosniff"),
           ("X-Frame-Options", "DENY"), ("X-Robots-Tag", "noindex, nofollow"), ("Referrer-Policy", "same-origin"),
           ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")]


def compare(order, art):
    """Rows of (panel, status, size, dpi, same file as ours) and an overall verdict."""
    item, = order["items"]
    rows, wanted = [], []
    for f in item["files"]:
        if f["type"] == "preview":
            continue
        ours = f["type"] in FILES and (f.get("url") or "")
        try:
            same = bool(ours) and f["hash"] == art.md5(ours, f["type"])
        except ProductionHold:
            same = False
        rows.append((f["type"], f.get("status"), f"{f.get('width')}x{f.get('height')}", f.get("dpi"), same))
        wanted.append({"type": f["type"], "url": ours or ""})
    expected = {"variant_id": item["variant_id"], "quantity": item["quantity"], "files": wanted}
    complete = {f["type"] for f in wanted} == set(FILES)
    return rows, complete and named_item_matches(item, expected, art, True)


class JacketDraft:
    def __init__(self, owner, runtime):
        self.owner, self.runtime = owner, runtime

    def create(self, worker, size, name):
        quote = jacket_quote([jacket_line(size, 1, name, "d" * 32 if name else "")])
        reference = "sc-" + digest("draft-check:" + secrets.token_hex(16))[:24]
        items = named_items(quote, worker.provider.jacket_product(), worker.art)
        worker.provider.create({"external_id": reference, "recipient": RECIPIENT, "shipping": "STANDARD", "items": items})
        return reference

    def page(self, user, worker, reference):
        body = ""
        if reference:
            order = worker.provider.lookup(reference) if REF.fullmatch(reference) else None
            if order is None:
                raise CheckoutError(404, "Draft not found.")
            rows, match = compare(order, worker.art)
            body = (f'<article><h2>Draft {esc(order["id"])} · {esc(order["status"])}</h2><ul>'
                    + "".join(f'<li>{esc(t)}: {esc(s)}, {esc(d)}, {esc(dpi)} DPI, {"same file" if same else "NOT the same file"}</li>'
                              for t, s, d, dpi, same in rows)
                    + f'</ul><p><strong>{"All files match." if match else "Files do not match yet."}</strong></p></article>')
        sizes = "".join(f"<option>{s}</option>" for s in VARIANTS)
        return document("Jacket draft check", '<h1>Jacket draft check</h1>'
            '<p class="banner">Creates an unconfirmed Printful draft. It is not charged or manufactured. Delete it in Printful afterwards.</p>'
            + body + f'<article><form method="post" action="{PATH}"><input type="hidden" name="csrf" value="{esc(self.owner.csrf(user, "jacket-draft", "create"))}">'
            f'<p><label>Size <select name="size">{sizes}</select></label></p><p><label>Name <input name="name" maxlength="18"></label> (blank for a plain jacket)</p>'
            '<button class="primary">Create draft</button></form></article>')

    def handle(self, environ, start_response):
        def respond(code, body, extra=()):
            data = body.encode()
            start_response(f"{code} {'OK' if code == 200 else 'See Other' if code == 303 else 'Error'}", HEADERS + list(extra)
                           + [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data)))])
            return [data]
        def problem(code, message, extra=()):
            return respond(code, document("Jacket draft check", f"<h1>Jacket draft check</h1><p>{esc(message)}</p>"), extra)
        try:
            user = self.owner.authenticate(environ.get("HTTP_AUTHORIZATION"))
            method = environ.get("REQUEST_METHOD")
            if method not in {"GET", "POST"}:
                raise CheckoutError(404, "Not found.")
            if method == "POST" and environ.get("HTTP_ORIGIN") != ORIGIN:
                raise CheckoutError(403, "Invalid request origin.")
            if not self.runtime.start() or self.runtime.queue.worker.art is None:
                raise CheckoutError(503, "Jacket fulfillment is not enabled.")
            worker = self.runtime.queue.worker
            if method == "GET":
                query = parse_qs(environ.get("QUERY_STRING", "")[:256], max_num_fields=3)
                return respond(200, self.page(user, worker, query.get("ref", [""])[0]))
            length = int(environ.get("CONTENT_LENGTH") or 0)
            if not 0 < length <= 2048:
                raise CheckoutError(400, "Invalid request.")
            fields = parse_qs(environ["wsgi.input"].read(length).decode(), max_num_fields=3, strict_parsing=True, keep_blank_values=True)
            csrf, size, name = (fields[k][0] for k in ("csrf", "size", "name"))
            if not hmac.compare_digest(csrf.encode(), self.owner.csrf(user, "jacket-draft", "create").encode()):
                raise CheckoutError(403, "Invalid request token.")
            name = normalized_name(name)
            if size not in VARIANTS:
                raise CheckoutError(400, "Choose a size.")
            reference = self.create(worker, size, name)
            return respond(303, "", [("Location", f"{PATH}?ref={reference}")])
        except CheckoutError as exc:
            return problem(exc.code, exc.message, [("WWW-Authenticate", 'Basic realm="Steel Crown owner review", charset="UTF-8"')] if exc.code == 401 else ())
        except ProductionHold as exc:
            return problem(409, str(exc))
        except LookupUnavailable:
            return problem(502, "Printful did not accept or return the draft. Check the Printful dashboard before trying again.")
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            return problem(400, "Invalid request.")
