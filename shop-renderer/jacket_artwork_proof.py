"""Offline, fail-closed jacket print proof preparation.

This module never submits an order, stores a customer's name in a public
location, or approves a design for production. The provider-generated reference
panels are used only to measure and verify geometry; no preview is enlarged.
"""
import hashlib
import io

from PIL import Image, ImageChops, ImageStat

from checkout import CheckoutError
from production_art import build_back_candidate, DPI

TEMPLATE_ID = 112524645
TEMPLATE_REVISION = 1797969863
VARIANTS = tuple(range(10877, 10884))
FRONT_SOURCE_SHA256 = "17f827255c3a6ba95413d582e7cb7e89008cc38345d2e577fbb78ce0239c8337"
FRONT_SOURCE_SIZE = (3000, 2143)
# Authenticated template proof: visible crown bbox (1064,695,1327,881)
# on its 1722x2000 reference panel.
FRONT_TARGET = (1064/1722, 695/2000, 1327/1722, 881/2000)
PANEL_SPECS = {
    "front": (4650, 5400), "back": (4650, 5400),
    "sleeve_right": (4650, 5400), "sleeve_left": (4650, 5400),
    "details": (7950, 2700), "label_inside": (375, 150),
}
PLACEMENT_IDS = {p: (64 if p == "label_inside" else 205 if p == "details" else 204)
                 for p in PANEL_SPECS}


def refuse(reason):
    raise CheckoutError(409, reason)


def verify_specs(template, prints):
    """Pin the authenticated template revision, every size, printfile and DPI."""
    if (template.get("id") != TEMPLATE_ID or template.get("updated_at") != TEMPLATE_REVISION
            or template.get("product_id") != 390
            or set(template.get("available_variant_ids", [])) != set(VARIANTS)):
        refuse("Jacket template or available sizes changed; review again.")
    specs = {row["printfile_id"]: row for row in prints["printfiles"]}
    mappings = {row["variant_id"]: row["placements"] for row in prints["variant_printfiles"]}
    if set(mappings) != set(VARIANTS) or len(mappings) != len(prints["variant_printfiles"]):
        refuse("Jacket printfile variant mappings changed.")
    for variant in VARIANTS:
        if mappings[variant] != PLACEMENT_IDS:
            refuse("Jacket panel placements changed.")
        for placement, file_id in PLACEMENT_IDS.items():
            spec = specs.get(file_id, {})
            if ((spec.get("width"), spec.get("height")) != PANEL_SPECS[placement]
                    or spec.get("dpi") != DPI):
                refuse("Jacket printfile size or resolution changed.")
    return True


def decode(source, max_bytes=12*1024*1024):
    if not isinstance(source, bytes) or not 0 < len(source) <= max_bytes:
        refuse("Artwork is missing or exceeds proof size limits.")
    try:
        with Image.open(io.BytesIO(source)) as im:
            if im.width * im.height > 30_000_000:
                refuse("Artwork dimensions exceed proof limits.")
            return im.copy()
    except (OSError, ValueError, Image.DecompressionBombError):
        refuse("Artwork could not be decoded.")


def rgb(im):
    # Transparent areas of Printful reference PNGs are composited on black.
    if im.mode == "RGB":
        return im
    if "A" in im.getbands() or "transparency" in im.info:
        canvas = Image.new("RGB", im.size, (0,0,0))
        layer = im.convert("RGBA")
        canvas.paste(layer, (0,0), layer)
        return canvas
    return im.convert("RGB")


def bbox(im):
    return rgb(im).convert("L").point(lambda p: 255 if p > 70 else 0).getbbox()


def encode(im):
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True, dpi=(DPI,DPI))
    return buf.getvalue()


def verify_visual_match(candidate, reference):
    """Compare downsampled proof against the original provider reference.

    Reference files are never enlarged. Small antialiasing/color differences
    are allowed for proof generation, not as a final visual approval.
    """
    expected = rgb(reference)
    if abs(candidate.width/candidate.height - expected.width/expected.height) > 0.015:
        refuse("Reference panel aspect ratio does not match the printfile.")
    size = (min(reference.width, 1200), max(1, round(reference.height*min(reference.width,1200)/reference.width)))
    expected = expected.resize(size, Image.Resampling.LANCZOS)
    actual = rgb(candidate.resize(size, Image.Resampling.LANCZOS))
    diff = ImageChops.difference(expected, actual)
    stats = ImageStat.Stat(diff)
    # Reject misplaced designs/extra artwork, including changes missed by
    # a silhouette check alone. Human review still required.
    bad = diff.convert("L").point(lambda p:255 if p>40 else 0).histogram()[255]
    if max(stats.mean) > 3 or bad/(size[0]*size[1]) > .006:
        refuse("Full-resolution candidate does not match the saved template visually.")


def front_from_measured_geometry(source, target=FRONT_TARGET):
    """Rebuild the original crown at the verified measured dimensions.

    The output is a candidate; compare it to the actual provider reference
    with front_candidate before considering release.
    """
    if hashlib.sha256(source).hexdigest() != FRONT_SOURCE_SHA256:
        refuse("Original crown artwork digest is not verified.")
    logo = decode(source)
    if logo.size != FRONT_SOURCE_SIZE or logo.mode != "RGBA":
        refuse("Original crown artwork dimensions or transparency changed.")
    source_box = bbox(logo)
    if not source_box:
        refuse("Crown artwork is missing.")
    w,h = PANEL_SPECS["front"]
    # Scale the original source down only. Measure the visible logo from the
    # provider reference, never use the reference pixels as the print source.
    scale_x = (target[2]-target[0])*w/(source_box[2]-source_box[0])
    scale_y = (target[3]-target[1])*h/(source_box[3]-source_box[1])
    if not 0 < scale_x <= 1 or not 0 < scale_y <= 1 or abs(scale_x/scale_y-1)>.035:
        refuse("Crown geometry does not match the original artwork.")
    scale = (scale_x+scale_y)/2
    logo = logo.resize((round(logo.width*scale),round(logo.height*scale)), Image.Resampling.LANCZOS)
    scaled_box = bbox(logo)
    if not scaled_box:
        refuse("Crown artwork is empty after scaling.")
    left = round((target[0]+target[2])*w/2-(scaled_box[0]+scaled_box[2])/2)
    top = round((target[1]+target[3])*h/2-(scaled_box[1]+scaled_box[3])/2)
    if not (0 <= left <= w-logo.width and 0 <= top <= h-logo.height):
        refuse("Crown placement exceeds the printfile.")
    result = Image.new("RGB",(w,h),(0,0,0))
    result.paste(logo,(left,top),logo)
    return result


def front_candidate(source, reference):
    box = bbox(reference)
    if not box:
        refuse("Crown artwork is missing from the saved template.")
    target = (box[0]/reference.width, box[1]/reference.height,
              box[2]/reference.width, box[3]/reference.height)
    if any(abs(actual-expected)>.006 for actual,expected in zip(target,FRONT_TARGET)):
        refuse("Saved template crown placement has changed.")
    result = front_from_measured_geometry(source)
    verify_visual_match(result, reference)
    return result


def solid_black_candidate(placement, reference):
    # Don't assume any garment panel is blank. Every provider reference must
    # be black apart from negligible encoding noise. Reject other artwork.
    decoded = rgb(reference)
    if max(ImageStat.Stat(decoded).mean)>1 or max(hi for _,hi in decoded.getextrema())>12:
        refuse("Solid-black panel reference contains unexpected artwork.")
    result = Image.new("RGB", PANEL_SPECS[placement],(0,0,0))
    verify_visual_match(result, reference)
    return result


def build_proof(template, prints, refs, front_source, back_source, name):
    """Return candidate panel bytes and a manifest, not production authorization.

    'refs' is the six-panel response downloaded from the authenticated saved
    template. Native label artwork must match the prescribed native size and
    is not silently replaced. The owner must review the Printful proof and
    physical sample before release.
    """
    verify_specs(template, prints)
    if set(refs) != set(PANEL_SPECS):
        refuse("All six jacket panels are required for review.")
    # One full-resolution image at a time; the 512 MiB production service
    # also hosts checkout and webhook workers. Explicitly close image cores:
    # Pillow's context manager alone only manages the associated file.
    results = {}
    front = front_candidate(front_source, decode(refs["front"]))
    try:
        results["front"] = encode(front)
    finally:
        front.close()
    blank_bytes = build_back_candidate(back_source, "")
    back_blank = Image.open(io.BytesIO(blank_bytes))
    try:
        verify_visual_match(back_blank, decode(refs["back"]))
    finally:
        back_blank.close()
    results["back"] = build_back_candidate(back_source,name) if name else blank_bytes
    for p in ("sleeve_right","sleeve_left","details"):
        panel = solid_black_candidate(p,decode(refs[p]))
        try:
            results[p] = encode(panel)
        finally:
            panel.close()
    label = decode(refs["label_inside"])
    if label.size != PANEL_SPECS["label_inside"]:
        refuse("Native inside label artwork is not provided at its specified resolution.")
    results["label_inside"] = encode(label.convert("RGBA"))
    for p,data in results.items():
        if not isinstance(data, bytes) or not 0 < len(data) <= 12*1024*1024:
            refuse("Artwork exceeds proof size limits.")
        # The pixels were generated by our encoder; validate the saved PNG
        # structure and metadata without copying its full decoded canvas.
        with Image.open(io.BytesIO(data)) as im:
            if im.size != PANEL_SPECS[p] or any(abs(d-DPI)>.1 for d in im.info.get("dpi", (0,0))):
                refuse("Candidate file does not match the printfile size and DPI.")
            im.verify()
    manifest = {"template_id":TEMPLATE_ID,"template_revision":TEMPLATE_REVISION,
                "variants":list(VARIANTS),"production_approved":False,
                "panels":{p:{"width":PANEL_SPECS[p][0],"height":PANEL_SPECS[p][1],
                             "dpi":DPI,"sha256":hashlib.sha256(data).hexdigest()}
                          for p,data in results.items()}}
    return results,manifest
