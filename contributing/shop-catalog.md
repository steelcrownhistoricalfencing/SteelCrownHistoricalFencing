# Shop catalog

The shop remains a preview-only MkDocs storefront. Do not add payment or order submission until the production artwork and provider integration are reviewed. The Printful preview backend is unchanged by the catalog.

## Add a product
1. Export real mockups from Printful and optimize them as WebP files in `Steel Crown Historical Fencing/assets/shop/`. Use product/color/view names. Do not embed customer names or private order information.
2. Add a product card with a descriptive image, link and verified product details in `shop/index.md`; update the visible product count.
3. Add a Markdown page under `shop/` and list it under Shop in `mkdocs.yml`. Use the existing `sc-shop` layout, gallery, form, details and photo dialog from `shop/dad-hat.md`. Format the public product name, available variants, fit and material information from the product provider. Keep price consistent with the approved retail price; use "To be announced" if not set.
4. For a fixed-design item, use `data-sc-shop`, `data-product`, and an approved integer `data-price-cents`. Color radios must match `data-variant` on each photo button. Provide the existing quantity and simulated order result elements. Update the markup for the item's actual variants.
5. For a personalized item, integrate with a separately verified preview API. The current server is pinned to the jacket template and must not be called for other products. The jacket's preview action is bound to the selected size and name.
6. Run `python -m mkdocs build --strict`, navigate from Shop to the new page and back, test color switching, zoom, keyboard controls, size guidance, quantity/subtotal and test order as appropriate. Check light/dark themes and a phone-sized viewport. Verify generated previews use real Printful assets.

Prices in the static shop are display values only. No cart, payment, shipping calculation or fulfillment is implemented. A simulated order never creates a Printful order.
