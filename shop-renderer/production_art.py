"""Offline, high-resolution jacket back *candidate* (not production approved).

Inputs are the original artwork and a validated lettering string. No network,
storage, file upload, mockup API, or Printful order submission occurs here.
Keep customer-named candidates private. The sandbox renderer may use candidates
for provider mockups only; production fulfillment remains prohibited.
"""
import hashlib
import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from checkout import normalized_name, CheckoutError

# Original 3000x3000 RGBA asset in the owner's saved files; the size and
# filename match the exact back logo shown in the Printful template editor.
# The digest pins local approved artwork, not a credential or a download URL.
SOURCE_SHA256 = "4ed861a89dbf04d2d33acde0f98974c0453d110151ddaf04d83bf540419022f3"
SOURCE_SIZE = (3000, 3000)
CANVAS_SIZE = (4650, 5400)  # reviewed v1 Printful back printfile specification
DPI = 150
# Owner decision, December 2026: a 13" circle instead of the template's 14.9",
# with the same top edge, leaving room to sew patches below it on every size.
# Printful uses one print file for all sizes.
LOGO_SIZE = (2132, 2137)
# Visible logo bounds, normalized to the canvas.
TARGET = (0.290, 0.307, 0.709, 0.681)
FONT = Path(__file__).resolve().parent / "fonts" / "OpenSans-Bold.woff2"
LETTER_COLOR = (182, 182, 182)


def _bounds(image):
    return image.convert("L").point(lambda p: 255 if p > 70 else 0).getbbox()


def build_back_candidate(source, name, font=FONT):
    """Construct a full-resolution RGB PNG candidate without enlarging a preview.

    The source digest, dimensions, physical geometry, visible logo bounds and
    no-overlap lettering checks are fail-closed. A candidate is not an approved
    print file: the template's actual cut/seam boundaries and all size variants
    must be reviewed in Printful, with an owner-approved proof and physical
    sample, before a production order can reference this output.
    """
    name = normalized_name(name)
    if not isinstance(source, bytes) or len(source) > 4 * 1024 * 1024:
        raise CheckoutError(409, "Unexpected original back artwork.")
    if hashlib.sha256(source).hexdigest() != SOURCE_SHA256:
        raise CheckoutError(409, "The original back artwork has changed.")
    try:
        with Image.open(io.BytesIO(source)) as im:
            if im.size != SOURCE_SIZE or im.mode != "RGBA":
                raise CheckoutError(409, "Original logo dimensions or transparency changed.")
            logo = im.resize(LOGO_SIZE, Image.Resampling.LANCZOS)
        # Anchor visible artwork, not the transparent margin of the PNG.
        composite = Image.new("RGB", LOGO_SIZE, (0, 0, 0))
        composite.paste(logo, (0, 0), logo)
        bounds = _bounds(composite)
        if not bounds:
            raise CheckoutError(409, "Original logo has no visible artwork.")
        w, h = CANVAS_SIZE
        x0, y0, x1, y1 = map(float, TARGET)
        left = round((x0+x1)*w/2-(bounds[0]+bounds[2])/2)
        top = round((y0+y1)*h/2-(bounds[1]+bounds[3])/2)
        if not (0 <= left <= w-LOGO_SIZE[0] and 0 <= top <= h-LOGO_SIZE[1]):
            raise CheckoutError(409, "Logo placement exceeds the print canvas.")
        actual = ((left+bounds[0])/w, (top+bounds[1])/h,
                  (left+bounds[2])/w, (top+bounds[3])/h)
        if any(abs(a-b) > 0.006 for a,b in zip(actual,TARGET)):
            raise CheckoutError(409, "Original logo does not match the reviewed geometry.")
        canvas = Image.new("RGB", CANVAS_SIZE, (0, 0, 0))
        canvas.paste(logo, (left, top), logo)
        if name:
            x0,y0,x1,y1 = (left+bounds[0],top+bounds[1],left+bounds[2],top+bounds[3])
            logo_width = x1-x0
            box_width, box_height = round(logo_width*1.12), round(logo_width*0.096)
            center_x = (x0+x1)/2
            bottom = y0-round(logo_width*0.08)
            top = bottom-box_height
            left, right = round(center_x-box_width/2), round(center_x+box_width/2)
            if min(left,top)<0 or right>w or bottom>=h or canvas.crop((left,top,right,bottom)).getbbox():
                raise CheckoutError(409, "Lettering would overlap existing artwork.")
            draw = ImageDraw.Draw(canvas)
            for px in range(box_height*2, 20, -1):
                f = ImageFont.truetype(str(font),px)
                box = draw.textbbox((0,0),name,font=f)
                if box[2]-box[0] <= box_width and box[3]-box[1] <= box_height:
                    break
            else:
                raise CheckoutError(400, "Name does not fit the reviewed lettering area.")
            missing = bytes(f.getmask("\uffff"))
            if any(not c.isspace() and bytes(f.getmask(c)) == missing for c in name):
                raise CheckoutError(400, "Unsupported lettering character.")
            draw.text((center_x-(box[2]+box[0])/2,top+(box_height-box[3]-box[1])/2),
                      name,font=f,fill=LETTER_COLOR)
        result = io.BytesIO()
        canvas.save(result,"PNG",dpi=(DPI,DPI),optimize=True)
        return result.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise CheckoutError(409, "Original artwork could not be decoded.") from None
