"""Checkout-specific CSP for the static GitHub Pages site.

GitHub Pages does not provide custom response headers; the full document
checkout load applies this meta policy. A production rollout should use a
host with an HTTP CSP header and framing protections.
"""
import base64
import hashlib
import re
from html import escape

def on_post_page(output, page, **kwargs):
    if page.file.src_uri != "shop/checkout.md":
        return output
    # Do not let Material replace the protected document with an unprotected
    # instant-navigation fragment. Incoming checkout links also force a reload.
    output = output.replace('"navigation.instant", ', '')
    hashes = []
    for attrs, body in re.findall(r"<script\b([^>]*)>(.*?)</script>", output, re.I | re.S):
        if re.search(r"\bsrc\s*=", attrs, re.I) or "application/json" in attrs:
            continue
        content = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")
        hashes.append("'sha256-" + content + "'")
    policy = "; ".join([
        "default-src 'none'",
        "base-uri 'self'",
        "object-src 'none'",
        "script-src 'self' https://js.stripe.com https://*.js.stripe.com https://checkout.stripe.com " + " ".join(hashes),
        "connect-src 'self' https://*.stripe.com https://link.com https://*.link.com https://steel-crown-printful-preview.onrender.com",
        "frame-src https://*.stripe.com https://link.com https://*.link.com",
        "img-src 'self' data: https://*.stripe.com https://*.link.com",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "worker-src 'self' blob:",
        "form-action 'self' https://*.stripe.com https://link.com https://*.link.com",
    ])
    meta = '<meta http-equiv="Content-Security-Policy" content="' + escape(policy, quote=True) + '">'
    # CSP must occur before the first script, stylesheet or other resource.
    return re.sub(r"<head\b[^>]*>", lambda m:m.group(0)+meta, output, count=1, flags=re.I)
