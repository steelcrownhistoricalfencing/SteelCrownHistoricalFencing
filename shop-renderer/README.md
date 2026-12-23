# Steel Crown Printful rendering and Stripe checkout (test only)

This service creates mockup tasks and Stripe sandbox Checkout Sessions only. It cannot accept live payments, create Printful orders, or initiate fulfillment. The static storefront submits a size and optional uppercase surname. Each job has a random capability ID, expires after 30 minutes, and is stored only in memory. The service allows two actual Printful task creations per minute globally, deduplicates requests, and polls no more often than every 12 seconds.

## Deployment

- Root directory: `shop-renderer`
- Build command: `pip install -r requirements.txt`
- Start: `gunicorn --workers 1 --threads 4 --timeout 60 --bind 0.0.0.0:$PORT server:app`
- Health check: `/healthz`
- Secret: `PRINTFUL_TOKEN` (account token with product template read access)
- Configuration: `PRINTFUL_STORE_ID`, `PUBLIC_BASE_URL`, `PERSONALIZATION_TEST_SIZES` (comma-separated sizes, disabled by default). The site queries `/api/config`. Never commit credentials.

## Name preview

Template 112524645 must match catalog bomber product 390 and the reviewed template revision. Available variants are intersected with the authenticated template. The first named preview for a size creates a template-based mockup task and obtains Printful's temporary print-panel URLs. It downloads only the real back image, verifies the logo bounds and empty name zone, and adds Open Sans Bold lettering matching the sampled #b6b6b6 print color. Other exterior panels are reused directly from Printful, without re-designing their logos or black fabric. The native inside label is left to Printful. The black stitch option is copied from the reviewed template.

The personalized mockup task retrieves the new back artwork from a short-lived, unguessable service URL; the underlying Printful panel references never appear in the public API. Original panel references are cached in memory for at most 15 minutes; the temporary modified back image is removed when the job completes. A cold start or changed template revision requires a fresh seed render. Because Printful imposes a rate limit, the initial personalized preview can take longer than a normal mockup.

The 2,000px panel art returned by Printful is suitable for **mockup generation only**, not approved full-resolution production files. Real fulfillment needs separate print-art acquisition/approval, label validation, shipping/tax calculation, a durable order backend, and explicit authorization.

Original font: Open Sans Bold, mirrored from the site's already-licensed font asset. See `fonts/LICENSE.txt`.

Official API: https://developers.printful.com/docs/#tag/Mockup-Generator-API

## Stripe test-only setup

Create a Steel Crown Stripe sandbox. In Render, configure the following environment variables directly; never paste secrets into a public repository or chat:

- `STRIPE_TEST_SECRET_KEY`: sandbox restricted `rk_test_…` only. Grant Checkout Sessions write, Prices and Products read. Full-access keys are rejected.
- `STRIPE_TEST_PUBLISHABLE_KEY`: matching sandbox `pk_test_…`.
- `STRIPE_TEST_WEBHOOK_SECRET`: signing secret of the sandbox event destination at `https://steel-crown-printful-preview.onrender.com/api/stripe/webhook`. Subscribe to `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed` and `checkout.session.expired`.

Also configure `STRIPE_TEST_JACKET_PRICE_ID` ($69.00 USD) and `STRIPE_TEST_HAT_PRICE_ID` ($19.50 USD) from the same sandbox catalog. Set all five from the same sandbox. Deploy and use only fictional customer details and Stripe test cards. The checkout config is disconnected unless the restricted key, webhook secret and distinct catalog price IDs are present; live-mode keys and live responses/events are rejected. The official Stripe Python SDK and Stripe.js implement the accepted Stripe integration plan. Prices are verified against the sandbox catalog and enforced server-side ($69.00 jacket, $19.50 hat); no shipping or tax is charged during testing. Personalized cart lines require a recently completed matching mockup before a Checkout Session is created. An expired preview should be regenerated, then the old cart line replaced. The tab-scoped cart retains options and a checkout access token in session storage, not card data. Stripe creates the secure embedded payment form.

Stripe event signatures are verified using the raw body and timestamp. A verified paid test session records a single idempotent metadata marker in Stripe, with no fulfillment, email or real charge. No payment data or order state is persisted on the free Render instance. Test session metadata includes selected variant/name and quantity to validate the future handoff; production artwork is not stored by this system. Before launch, verify actual sandbox transactions, webhook delivery and payment failures; obtain production-ready art, implement durable order storage/idempotency, shipping/tax, refund and privacy policies, fulfillment review, and complete production security/compliance review. Never enable live mode by changing key prefixes here.

Official docs: https://docs.stripe.com/checkout/embedded/quickstart and https://docs.stripe.com/webhooks/signature.

For testing on GitHub Pages, the checkout document loads separately and applies a restrictive CSP meta tag; before production, host checkout where equivalent HTTP security headers can be enforced and verify all enabled payment methods under that policy. The sandbox catalog has no tax categories or registrations configured. Confirm tax registration, rates and product tax categories before enabling live collection.

## US shipping estimate & draft review (sandbox only)

The cart requests `POST /api/shipping/quote` for a US state, ZIP and optional city. It validates merchandise and quantity server-side, intersects jacket size with the actual saved template, and resolves hat colors from verified external IDs on the published store product. It requests `POST /shipping/rates` from Printful, with no markup; only valid USD options are returned. The endpoint does not store the destination, send the name on a jacket, or call Printful's order API. ZIP-level rates are estimates, not a guaranteed full-address quote. No shipping or tax amount is added to the current Stripe sandbox session. A fresh full-address quote and server-authorized shipping option are needed before a charge. Verify the two hat options and mixed-cart rates against the configured Printful store after deployment.

New, verified paid sandbox sessions retain a deterministic draft review reference and a production-art review status alongside their original order specifications in Stripe metadata. These are review markers only, not Printful drafts; repeat signed webhook delivery must not create another record. Previously recorded test sessions remain unchanged.

### Launch gates (do not enable live payments yet)

1. Use a Stripe Checkout integration supporting a server-authoritative address-dependent shipping update, and collect the complete US delivery address. Verify the final rate after any address/cart change; if Printful is unavailable, block checkout, not fall back to a guessed charge. Test all enabled payment methods, shipping option changes and cancellations in sandbox.
2. Confirm sales-tax registration with the owner; configure eligible registrations and product tax codes, calculate tax on merchandise and shipping as applicable, and verify sandbox totals. Tax remains disabled pending owner action.
3. Obtain and review full-resolution production jacket panels (including unmodified back and accurate personalized lettering) and the published hat's synced artwork. Retain the exact approved print asset securely through order creation, review and production; never send temporary preview art or a customer name as a substitute for a print file.
4. Add durable order state and production-art storage, retry/reconciliation and deterministic Printful external IDs. Verify paid Stripe sessions server-side, check currency, item variants, quantity, personalization, shipping, tax and paid amount against the stored order. Create a Printful **draft** only after verified payment; reconcile by external ID after timeouts. Never use confirm=true or an automatic confirmation call; owner must review the draft in Printful before production. Do not store customer information in this repository or on ephemeral free Render disk.
5. Test the complete sandbox order lifecycle without creating real Printful orders. Review full security headers, refund/return and privacy policies, failure and duplicate handling, operational alerts, shipping/production cost reconciliation and manual approval. Separate live catalog, keys and webhook from sandbox; activate actual charging and production only with the owner's separate explicit approval.

Official references: https://developers.printful.com/docs/#tag/Shipping-Rate-API ; https://docs.stripe.com/payments/checkout/custom-shipping-options ; https://docs.stripe.com/tax/registering ; https://render.com/docs/free

### Shipping-aware embedded form (staged sandbox prototype)

Leave `STRIPE_TEST_SHIPPING_FORM` unset (or `0`) until this version's site and backend are deployed together and the restricted sandbox key can update Checkout Sessions. Setting it to `1` advertises the new US-only checkout form; the existing merchandise-only test remains the default. No live key is accepted, and no Printful order is sent. Stripe's embedded form collects the address; the API obtains a full-address rate from Printful, chooses the least-expensive available USD method, and replaces the placeholder rate with that exact amount. The client blocks confirmation until its latest address has a successful Stripe server update; express checkout buttons are disabled because they can bypass the address update. Shipping and merchandise are checked again by the signed webhook; the address is bound to the quote by a session-specific keyed hash (not stored as raw address metadata). Tax and discounts are excluded.

Before enabling: verify that the shipping form, Stripe.js, CSP, restricted key permissions, Stripe metadata update, displayed final totals, wallet exclusion, webhook and address matching actually work against the configured sandbox. Test address changes, failed rates, fast edits, timeouts, expired sessions, declines and replay. A browser can be tampered with, so the webhook must never record a mismatched payment. Do not treat test payment recording as fulfillment. Any mismatched paid sandbox session requires reconciliation; do not deploy this flow live. The single-worker free service and Stripe's 20-second update window can cause timeouts during cold starts or slow Printful responses; a failed update blocks payment.

`fulfillment.draft_review` is an internal, in-memory **dry-run** planner, not a network order endpoint. It requires a verified paid US shipping session, derives a deterministic external reference and maps a hat-only cart to the authenticated store's actual synchronized variant IDs. It blocks the entire order if any jacket is present until full-resolution production artwork is approved. No Printful order writes, file upload, storage, customer email, or automatic production confirmation are implemented. Do not log or return its private recipient or payload to the public site. Original source logos exist in the template's Printful file library; the original file dimensions and complete panel geometry must be revalidated before use. The mockup artwork is not sufficient. A durable storage and review workflow is still necessary before the real draft order API may be enabled.

References: https://docs.stripe.com/payments/checkout/custom-shipping-options?ui=checkout-form ; https://docs.stripe.com/checkout/form/quickstart ; https://developers.printful.com/docs/#tag/Orders-API
