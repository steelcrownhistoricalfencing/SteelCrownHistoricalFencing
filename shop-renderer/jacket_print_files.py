"""Printful file ingestion for a jacket proof, without any order writes.

This transport is deliberately separate from PrintfulProduction. It has no
order methods or arbitrary URLs. It is not a production approval mechanism.
A caller must still review the exact provider-generated proof and separately
authorize a pilot/production order.
"""
import hashlib
import hmac
import json
import os
import time
from urllib.request import Request, build_opener

from jacket_artwork_proof import PANEL_SPECS, DPI
from jacket_proof_store import TOKEN
from production_orders import NoRedirect, positive, ID
from production_preflight import ProductionHold

ORIGIN = "https://steel-crown-printful-preview.onrender.com"
MAX_RESPONSE = 256 * 1024


def reject():
    raise ProductionHold("Printful jacket print file verification is incomplete.")


def proof_url(token, placement):
    if not isinstance(token, str) or not TOKEN.fullmatch(token) or placement not in PANEL_SPECS:
        reject()
    return ORIGIN + "/jacket-proof/" + token + "/" + placement + ".png"


def verified_file(record, *, file_id, token, placement, data):
    """Require the exact received content, not merely a print-ready status."""
    try:
        w, h = PANEL_SPECS[placement]
        digest = record["hash"]
        expected = (hashlib.md5(data, usedforsecurity=False).hexdigest(), hashlib.sha256(data).hexdigest())
        if (not positive(file_id) or record["id"] != file_id or record["status"] != "ok"
                or record["url"] != proof_url(token, placement)
                or record["visible"] is not False or record["is_temporary"] is not False
                or record["mime_type"] != "image/png" or record["size"] != len(data)
                or record["width"] != w or record["height"] != h
                or type(record["dpi"]) not in (int, float) or abs(record["dpi"] - DPI) > .2
                or not isinstance(digest, str)
                or not any(hmac.compare_digest(digest.lower(), v) for v in expected)):
            reject()
        return {"id": file_id, "sha256": expected[1], "hash": digest.lower(),
                "width": w, "height": h, "dpi": DPI}
    except (KeyError, TypeError, ValueError, AttributeError):
        reject()


class JacketPrintFiles:
    def __init__(self, proof_store, env=None, opener=None, *, sleep=time.sleep):
        self.proofs = proof_store
        self.env = os.environ if env is None else env
        # Reuse the established preview credential if it already has file
        # management scope; otherwise require a narrowly scoped file token.
        self.token = self.env.get("PRINTFUL_JACKET_FILE_TOKEN") or self.env.get("PRINTFUL_TOKEN", "")
        self.store = self.env.get("PRINTFUL_STORE_ID", "")
        if (self.env.get("SHOP_JACKET_FILE_PROOF") != "enabled"
                or not isinstance(self.token, str) or len(self.token) < 20
                or not ID.fullmatch(self.store)
                or self.token == self.env.get("PRINTFUL_PRODUCTION_TOKEN")):
            reject()
        self.opener = opener or build_opener(NoRedirect())
        self.sleep = sleep

    def _call(self, method, path, data=None):
        if self.env.get("SHOP_JACKET_FILE_PROOF") != "enabled":
            reject()
        if not ((method == "POST" and path == "/files")
                or (method == "GET" and path.startswith("/files/") and ID.fullmatch(path[7:]))):
            reject()
        req = Request("https://api.printful.com" + path, method=method,
                      headers={"X-PF-Store-Id": self.store, "Accept": "application/json",
                               "Content-Type":"application/json"},
                      data=json.dumps(data, allow_nan=False).encode() if data else None)
        req.add_unredirected_header("Authorization","Bearer " + self.token)
        try:
            with self.opener.open(req, timeout=25) as res:
                content = res.read(MAX_RESPONSE + 1)
                if len(content) > MAX_RESPONSE or res.status != 200:
                    reject()
                result = json.loads(content)
                if result["code"] != 200 or not isinstance(result["result"], dict):
                    reject()
                return result["result"]
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            reject()

    def register(self, token, placement):
        """Ingest only an existing digest-verified, unexpired proof panel."""
        url = proof_url(token, placement)
        data = self.proofs.read(token, placement)
        if not isinstance(data, bytes) or not data:
            reject()
        record = self._call("POST", "/files", {"type": "default", "url": url,
                            "filename": placement + ".png", "visible": False})
        file_id = record.get("id")
        if not positive(file_id):
            reject()
        # Verify a fetched record even if POST reports an immediately ready file.
        # Never confirm a provider order while files are still waiting.
        for _ in range(12):
            record = self._call("GET", f"/files/{file_id}")
            if record.get("status") == "ok":
                return verified_file(record, file_id=file_id, token=token, placement=placement, data=data)
            if record.get("status") != "waiting" or record.get("id") != file_id:
                reject()
            self.sleep(5)
        reject()

    def register_bundle(self, token):
        # A partial or failed ingest does not return an order-ready manifest.
        # This manifest remains explicitly unapproved.
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            reject()
        result = {p: self.register(token, p) for p in PANEL_SPECS}
        return {"production_approved": False, "panels": result}
