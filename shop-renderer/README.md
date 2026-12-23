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
