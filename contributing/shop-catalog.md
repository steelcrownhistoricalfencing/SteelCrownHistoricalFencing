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

`shop-renderer/live_catalog.py` lists everything the store sells. The cart, checkout, payment check, fulfillment, order pages and emails all read it. For a fixed design:

1. Finish the product in the Steel Crown store in Printful and look at every variant. All variants must have the same price.
2. In live Stripe, create a product with the right tax code and a one-time USD price, tax exclusive.
3. In the Render shell, in `shop-renderer`, run `python product_setup.py <Printful product ID>`. Paste the entry it prints into `PRODUCTS`, and fill in each `CHANGE_ME`. `key` must match the page's address and its `data-product`.
4. On the page, list the options as radio buttons named `variant` with the same names as the entry, or set `data-variant` if there is only one.
5. Run the tests, deploy with the switch off, then check the margin and place one real order before you leave the switch on.

The entry approves the artwork exactly as saved. If someone edits the product in Printful, orders for it stop until the entry is updated. That is deliberate.

A product that takes a name needs its own artwork code, like `Jacket` in `live_catalog.py` and `named_jacket.py`. Never open sales by editing the website alone.
