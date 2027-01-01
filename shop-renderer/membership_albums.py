"""Name and cover picture of a Google Photos album that is shared by link.

Google has no album API for this any more. This reads the same preview details
that messaging apps show, once, when an admin adds the link. Only Google Photos
addresses are ever opened, and the saved cover is our own small copy.
"""
from html.parser import HTMLParser
import io
import re
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image, ImageOps

LINK = re.compile(r"https://(?:photos\.app\.goo\.gl/[\w-]{5,60}|photos\.google\.com/share/[\w-]{10,200}(?:\?key=[\w-]{5,200})?)")
SHARED = re.compile(r"https://photos\.google\.com/share/[\w-]{10,200}(?:\?[\w=&%.-]{0,400})?")
COVER = re.compile(r"https://lh\d\.googleusercontent\.com/[\w/=.-]{10,2000}")
PAGE_BYTES, IMAGE_BYTES = 8_000_000, 5_000_000


class Gone(Exception):
    """The album doesn't exist or isn't shared by link."""


class _Shared(HTTPRedirectHandler):
    """A short link may only lead to a shared album."""
    def redirect_request(self, request, fp, code, message, headers, url):
        if not SHARED.fullmatch(url):
            raise Gone
        return super().redirect_request(request, fp, code, message, headers, url)


class _Stay(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class _Meta(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and str(attrs.get("property")).startswith("og:"):
            self.found.setdefault(attrs["property"], attrs.get("content") or "")


def _get(url, limit, redirects):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; club-member-card)"})
    with build_opener(redirects).open(request, timeout=10) as reply:
        data = reply.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Google Photos reply is too big")
    return data


def details(html):
    """(album name, cover address), either one "" when Google doesn't give it."""
    page = _Meta()
    page.feed(html)
    title = " ".join(page.found.get("og:title", "").split(" · ")[0].split())
    cover = page.found.get("og:image", "")
    return title[:80] if title.isprintable() else "", cover if COVER.fullmatch(cover) else ""


def small(data):
    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
        if not 0 < image.width * image.height <= 4_000_000:
            raise ValueError("Unexpected cover size")
        out = io.BytesIO()
        ImageOps.fit(image.convert("RGB"), (480, 252)).save(out, "JPEG", quality=80)
        return out.getvalue()


def fetch(url):
    """{"title", "cover"}. The cover is None if only the picture couldn't be read."""
    try:
        title, cover = details(_get(url, PAGE_BYTES, _Shared).decode("utf-8", "replace"))
    except HTTPError as error:
        if error.code in {401, 403, 404, 410}:
            raise Gone from None
        raise
    try:
        picture = small(_get(cover, IMAGE_BYTES, _Stay)) if cover else None
    except (OSError, ValueError, Image.DecompressionBombError):
        picture = None
    return {"title": title, "cover": picture}
