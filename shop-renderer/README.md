# Steel Crown Printful rendering (test only)

This service creates mockup tasks only. It cannot accept payment, create orders, or initiate fulfillment. The static storefront submits a size and optional uppercase surname. Each job has a random capability ID, expires after 30 minutes, and is stored only in memory. The service allows two actual Printful task creations per minute globally, deduplicates requests, and polls no more often than every 12 seconds.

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

The 2,000px panel art returned by Printful is suitable for **mockup generation only**, not approved full-resolution production files. Real fulfillment needs separate print-art acquisition/approval, label validation, checkout, an order backend, and explicit authorization.

Original font: Open Sans Bold, mirrored from the site's already-licensed font asset. See `fonts/LICENSE.txt`.

Official API: https://developers.printful.com/docs/#tag/Mockup-Generator-API
