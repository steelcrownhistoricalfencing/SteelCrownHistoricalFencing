"""Pinned synchronized jacket: proves size, stock and price, not the artwork.

Live jackets print the files in named_jacket.py. The synchronized product still
has the older, larger back logo and must not be ordered directly.

Printful generated these native files from the existing reviewed template on
publication. Printful returns null hashes for its generated files, so pin all
six immutable provider IDs, processed status, dimensions, DPI and stitch
options; preview images are explicitly not manufacturing files.
"""
from checkout import SIZES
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

def saved_item(line, saved):
    """The saved product in this size, if it is in stock and unchanged."""
    try:
        if saved["sync_product"]["id"]!=PRODUCT_ID or saved["sync_product"]["external_id"]!=EXTERNAL_ID:
            raise ValueError()
        vid,sid=VARIANTS[line["variant"]]
        row,=[r for r in saved["sync_variants"] if r["id"]==sid]
        if (row["variant_id"]!=vid or row["synced"] is not True or row["is_ignored"] is not False
            or row["availability_status"]!="active" or row["retail_price"]!="69.00" or not match_design(row)):
            raise ValueError()
        return {"sync_variant_id":sid,"quantity":line["quantity"]}
    except (KeyError,TypeError,ValueError):
        raise ProductionHold("Standard jacket stock or artwork changed.") from None
