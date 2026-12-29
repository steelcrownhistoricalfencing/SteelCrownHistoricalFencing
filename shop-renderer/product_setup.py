"""Print a live_catalog.py entry for a saved Printful product. Reads only.

Run where the production Printful settings are available, for example the Render
shell: python product_setup.py 123456789
Look at the product in Printful before you use this. The entry approves the
artwork exactly as it is saved now; changing it in Printful stops orders.
"""
import sys

from production_orders import PrintfulProduction, design_signature


def entry(saved):
    product, rows = saved["sync_product"], saved["sync_variants"]
    names = [row["name"].removeprefix(product["name"]).strip(" /-") or "One size" for row in rows]
    if len(set(names)) != len(names):
        raise SystemExit("Two variants have the same name.")
    approved = "".join(f'\n              "{name}": Approved({row["id"]}, {row["variant_id"]}, "{design_signature(row)}"),'
                       for name, row in zip(names, rows))
    prices = sorted({row["retail_price"] for row in rows})
    return (f'''    Fixed(key="CHANGE-ME", title="{product["name"]}", price={round(float(prices[0]) * 100)},
          photo="CHANGE-ME.webp", path="/store/products/@{product["external_id"]}",
          external_id="{product["external_id"]}", switch="SHOP_LIVE_SELL_CHANGE_ME",
          stripe_price="price_CHANGE_ME", tax_code="txcd_CHANGE_ME", approved={{{approved}
          }}),''' + ("\n# Variants have different prices, which this store does not support: " + ", ".join(prices) if len(prices) > 1 else ""))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        raise SystemExit(__doc__)
    print(entry(PrintfulProduction().product("/store/products/" + sys.argv[1], setup=True)))
