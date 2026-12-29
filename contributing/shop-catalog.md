# Shop catalog

The shop is part of the MkDocs site. Orders are taken by the separate server in `shop-renderer/`. Black hats and team jackets can be sold for real when their sales switches are on; otherwise the pages show a test store that never charges anyone. See "Opening and closing sales" in `shop-renderer/README.md`.

## Add a product

These steps add a product to the site and the test store. Selling it for real also needs the live steps below.

1. Export real mockups from Printful and optimize them as WebP files in `Steel Crown Historical Fencing/assets/shop/`. Use product/color/view names. Do not embed customer names or private order information.
2. Add a product card with a descriptive image, link and verified product details in `shop/index.md`; update the visible product count.
3. Add a Markdown page under `shop/` and list it under Shop in `mkdocs.yml`. Use the existing `sc-shop` layout, gallery, form, details and photo dialog from `shop/dad-hat.md`. Format the public product name, available variants, fit and material information from the provider.
4. For a fixed-design item, use `data-sc-shop`, `data-product`, and the approved integer `data-price-cents`. Color radios must match `data-variant` on each photo button. Update the product-specific cart item and options, plus the cart's presentation and the authoritative server catalog and validation in `shop-renderer/checkout.py`. Never accept a price from a browser.
5. For a personalized item, integrate with a separately verified preview API. The current server is pinned to the jacket template and must not be called for other products. The named jacket must have a recently completed preview matching its size and lettering at checkout.
6. Run `python -m mkdocs build --strict` and `python -m unittest discover -s shop-renderer`. Navigate from Shop to the new page and back, test color switching, zoom, keyboard controls, size guidance, quantity/subtotal, cart edits and sandbox checkout as appropriate. Check light/dark themes and a phone-sized viewport. Verify generated previews use real Printful assets.

Static display prices must match the server catalog. Cart totals are verified by the backend. The test checkout uses only Stripe test keys and never creates an order.

## Sell a product for real

Real checkout is currently written for two products: `HAT_*` in `production_orders.py`, and `standard_jacket.py` with `named_jacket.py`. A new product needs:

1. A live Stripe price, tax-exclusive, with the correct product tax code.
2. A synced Printful product, with its variant and artwork IDs pinned in the server so changed artwork stops orders instead of printing the wrong thing.
3. An entry in the live checkout, payment check and fulfillment check, with its own sales switch, and tests for each.
4. An owner-approved sample or proof, then one real order followed from payment to tracking before the switch is left on.

Never reuse another product's Stripe price, and never open sales by editing the website alone.
