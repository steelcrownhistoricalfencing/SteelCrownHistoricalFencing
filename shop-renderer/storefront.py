"""Look and shared wording of the public checkout and order pages.

These pages are served by this service on the shop subdomain and match the
website's dark theme. They use no scripts, cookies or third-party styles; only
the payment page adds Stripe's.
"""
from named_jacket import PRINT_ORIGIN as ORIGIN  # noqa: F401  the public shop address
from owner_review import esc

SITE = "https://steelcrownhistoricalfencing.com"
SHOP = SITE + "/shop/"
POLICIES = SHOP + "policies/"
CONTACT = "steelcrownhistoricalfencing@gmail.com"
CONTACT_LINK = f'<a href="mailto:{CONTACT}">{CONTACT}</a>'
PHOTOS = {"team-jacket": SITE + "/assets/shop/team-jacket-front-hd.webp",
          "dad-hat": SITE + "/assets/shop/dad-hat-black-left-front.webp"}
PRICES = {"team-jacket": 6900, "dad-hat": 2700}
STEPS = ("Delivery", "Payment", "Done")

STYLE = """
*{box-sizing:border-box}:root{color-scheme:dark;font-family:Inter,system-ui,-apple-system,"Segoe UI",sans-serif}
body{margin:0;background:#0f1014;color:#eceaf0;line-height:1.55}a{color:#e8a5b1;font-weight:600;text-underline-offset:3px}
.bar{background:#15161b;border-bottom:1px solid #2a2b33}.bar a{max-width:680px;margin:0 auto;padding:14px 20px;display:flex;align-items:center;gap:12px;color:#fff;text-decoration:none;font-weight:700}
.bar img{width:36px;height:36px}main{max-width:680px;margin:0 auto;padding:28px 20px 48px}
h1{font-size:clamp(1.7rem,6vw,2.3rem);letter-spacing:-.03em;line-height:1.15;margin:0 0 20px}h2{font-size:1.05rem;margin:0 0 10px;overflow-wrap:anywhere}
.steps{list-style:none;display:flex;gap:8px;padding:0;margin:0 0 24px;font-size:.85rem;color:#a5a3ad}.steps li{flex:1;border-top:3px solid #33343d;padding-top:8px}
.steps .now{border-color:#b9475c;color:#fff;font-weight:700}.steps .past{border-color:#7b3040}
.card{background:#191a20;border:1px solid #2c2d36;border-radius:12px;padding:20px;margin:0 0 16px}.card p:last-child{margin-bottom:0}
.item{display:flex;gap:16px;align-items:flex-start}.item img{width:112px;height:112px;object-fit:cover;border-radius:8px;background:#fff;flex-shrink:0}
.item p{margin:0 0 4px;color:#b9b7c1;font-size:.93rem}.item h2{margin-bottom:4px}.name{color:#fff;font-size:1.05rem;letter-spacing:.04em}
label{display:block;font-weight:600;font-size:.9rem;margin:0 0 6px}.field{margin:0 0 16px}.optional{color:#a5a3ad;font-weight:400}
input,select{width:100%;font:inherit;font-size:1rem;color:#fff;background:#101116;border:1px solid #4a4b57;border-radius:8px;padding:12px;min-height:48px}
:is(input,select,a,button):focus-visible{outline:2px solid #e8a5b1;outline-offset:2px}
.row{display:grid;grid-template-columns:1fr 1fr;gap:0 14px}.button{display:block;width:100%;text-align:center;background:#a0394a;color:#fff;border:0;border-radius:8px;font:inherit;font-weight:700;padding:14px;min-height:50px;cursor:pointer;text-decoration:none}
.button:hover{background:#b4455a}.button:disabled{opacity:.5;cursor:default}.small{font-size:.86rem;color:#a5a3ad}
.totals{list-style:none;padding:0;margin:0 0 18px}.totals li{display:flex;justify-content:space-between;padding:6px 0;color:#c7c5ce}.totals li:last-child{border-top:1px solid #34353f;margin-top:6px;padding-top:12px;color:#fff;font-size:1.12rem;font-weight:700}
.paid{display:flex;justify-content:space-between;gap:16px}#payment-element{min-height:220px}[hidden]{display:none!important}footer{border-top:1px solid #2a2b33;padding-top:18px;margin-top:28px;font-size:.86rem;color:#a5a3ad}
@media(max-width:420px){.row{grid-template-columns:1fr}.item img{width:92px;height:92px}}
"""


def page(title, body, *, step=None):
    """`step` is 0-2 while buying, or None."""
    steps = "" if step is None else '<ol class="steps" aria-label="Checkout progress">' + "".join(
        f'<li class="{"now" if i == step else "past" if i < step else ""}"{" aria-current=step" if i == step else ""}>{s}</li>'
        for i, s in enumerate(STEPS)) + "</ol>"
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)} · Steel Crown</title><link rel="icon" href="{SITE}/assets/Logo.png"><style>{STYLE}</style></head><body>'
            f'<div class="bar"><a href="{SHOP}"><img src="{SITE}/assets/Logo.png" alt="">Steel Crown Historical Fencing</a></div>'
            f'<main>{steps}<h1>{esc(title)}</h1>{body}<footer><a href="{SHOP}">Back to the shop</a> · '
            f'<a href="{POLICIES}">Shipping, returns and privacy</a><br>Need help? {CONTACT_LINK}</footer></main></body></html>')


def item_card(line, *, photo=None, extra=""):
    """What the customer is buying, with their own preview photo when there is one."""
    jacket = line["product"] == "team-jacket"
    title = "Steel Crown Team Jacket" if jacket else "Steel Crown Dad Hat"
    details = f'Size {line["size"]}' if jacket else "Black · One size, adjustable"
    name = line.get("name") or ""
    return (f'<section class="card item"><img src="{esc(photo or PHOTOS[line["product"]])}" alt="{esc(title)}" width="112" height="112" referrerpolicy="no-referrer"><div>'
            f'<h2>{esc(title)}</h2><p>{esc(details)} · Quantity {line["quantity"]}</p>'
            + (f'<p>Name on the back: <strong class="name">{esc(name)}</strong></p>' if name else "<p>No name on the back</p>" if jacket else "")
            + f'<p>${PRICES[line["product"]] * line["quantity"] / 100:.2f}</p>{extra}</div></section>')
