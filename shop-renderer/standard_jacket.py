"""Pinned standard jacket synchronization, independent of personalized previews.

Printful generated these native files from the existing reviewed template on
publication. Printful returns null hashes for its generated files, so pin all
six immutable provider IDs, processed status, dimensions, DPI and stitch
options; preview images are explicitly not manufacturing files.
"""
from checkout import SIZES, cart_quote, CheckoutError
from production_preflight import ProductionHold

PRODUCT_ID = 513364217
EXTERNAL_ID = "6b317cde0e1601"
PRICE_ID = "price_1UrN8SHVnu4dN3s39ytrm2ep"
TAX_CODE = "txcd_30011000"
VARIANTS = {size:(10877+i,5745893902+i) for i,size in enumerate(SIZES)}
FILES = {
    "default":(1159638614,4650,5400),
    "back":(1159638627,4650,5400),
    "sleeve_right":(1159638632,4650,5400),
    "sleeve_left":(1159638637,4650,5400),
    "details":(1159638641,7950,2700),
    "label_inside":(1159638643,375,150),
}

def jacket_quote(lines):
    try:
        q=cart_quote(lines)
        if (len(q["lines"])==1 and q["lines"][0]["product"]=="team-jacket"
            and bool(q["lines"][0]["name"])==bool(q["lines"][0]["preview_id"])):
            return q
    except CheckoutError:
        pass
    raise ProductionHold("Invalid live jacket order.")

def jacket_line(size,quantity,name="",preview_id=""):
    return {"product":"team-jacket","size":size,"quantity":quantity,"name":name,"preview_id":preview_id}

def match_design(item):
    try:
        files=[f for f in item["files"] if f["type"]!="preview"]
        if len(files)!=len(FILES) or len({f["type"] for f in files})!=len(FILES):
            return False
        if {f["type"]:(f["id"],f["width"],f["height"]) for f in files}!=FILES:
            return False
        if any(f["status"]!="ok" or f["dpi"]!=150 for f in files):
            return False
        options=item["options"]
        return (len(options)==2 and {o["id"]:o["value"] for o in options}
                =={"stitch_color":"black","license_type":[]})
    except (KeyError,TypeError,ValueError):
        return False

def approved_jacket_items(quote,catalog):
    try:
        p=catalog["sync_product"]
        if p["id"]!=PRODUCT_ID or p["external_id"]!=EXTERNAL_ID:
            raise ValueError()
        result=[]
        for line in quote["lines"]:
            if line["product"]!="team-jacket" or line["name"] or line["preview_id"]:
                raise ValueError()
            vid,sid=VARIANTS[line["size"]]
            matches=[r for r in catalog["sync_variants"] if r["id"]==sid]
            if len(matches)!=1:raise ValueError()
            x=matches[0]
            if (x["variant_id"]!=vid or x["synced"] is not True or x["is_ignored"] is not False
                or x["availability_status"]!="active" or x["retail_price"]!="69.00" or not match_design(x)):
                raise ValueError()
            result.append({"sync_variant_id":sid,"quantity":line["quantity"]})
        return result
    except (KeyError,TypeError,ValueError):
        raise ProductionHold("Standard jacket stock or artwork changed.") from None

def is_jacket(lines):
    return isinstance(lines,list) and bool(lines) and isinstance(lines[0],dict) and lines[0].get("product")=="team-jacket"

def order_item_matches(actual,expected,check_stock):
    try:
        ids={sid:vid for vid,sid in VARIANTS.values()}
        sid=expected["sync_variant_id"]
        return (sid in ids and actual["sync_variant_id"]==sid and actual["variant_id"]==ids[sid]
                and actual["quantity"]==expected["quantity"] and match_design(actual)
                and (not check_stock or (actual["out_of_stock"] is False and actual["discontinued"] is False)))
    except (KeyError,TypeError,ValueError):return False
