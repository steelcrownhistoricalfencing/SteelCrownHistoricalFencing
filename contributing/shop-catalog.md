# Shop catalog

The shop is part of the MkDocs site. Orders are taken by the separate server in `shop-renderer/`, at `shop.steelcrownhistoricalfencing.com`. A product shows "coming soon" until its sales switch is on. See "Opening and closing sales" in `shop-renderer/README.md`.

## Add a product page

1. Export real mockups from Printful and save them as 1600 x 1600 WebP files in `Steel Crown Historical Fencing/assets/shop/`. Use product, color and view names. Never include customer names or order details.
2. Add a card to `shop/index.md` and update the product count.
3. Copy `shop/dad-hat.md` for a fixed design. Keep the gallery, photo dialog, "Shipping & returns" section and `data-shop-notice`. Put `data-buying hidden` on everything used to buy, so it only appears when the product is on sale.
4. Use sizes, materials and fit from Printful's current product data. Check the size guide against Printful's `/products/<id>/sizes`, because named items can't be returned.
5. List the page under Shop in `mkdocs.yml`, and change the `?v=` value there for any script or stylesheet you edit.
6. Run `python -m mkdocs build --strict` and `python -m unittest discover -s shop-renderer`. Check the pages on a phone-sized screen, in both themes, and with sales open and closed.

Prices on pages must match the server. The server never accepts a price from a browser. If returns, shipping or privacy change, update `shop/policies.md` and the wording in `shop-renderer/storefront.py` and `public_hats.py`.

## Sell a product for real

Real checkout is currently written for two products: `HAT_*` in `production_orders.py`, and `standard_jacket.py` with `named_jacket.py`. A new product needs:

1. A live Stripe price, tax-exclusive, with the correct product tax code.
2. A synced Printful product, with its variant and artwork IDs pinned in the server so changed artwork stops orders instead of printing the wrong thing.
3. An entry in the live checkout, payment check and fulfillment check, with its own sales switch, and tests for each.
4. An owner-approved sample or proof, then one real order followed from payment to tracking before the switch is left on.

Never reuse another product's Stripe price, and never open sales by editing the website alone.
