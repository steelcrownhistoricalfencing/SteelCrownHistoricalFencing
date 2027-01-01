# Steel Crown Printful rendering and Stripe checkout (test only)

By default this service creates mockup tasks and Stripe sandbox Checkout Sessions only. The live fulfillment runtime is disabled unless explicitly configured and released. The public checkout remains sandbox-only. The static storefront submits a size and optional uppercase surname. Each job has a random capability ID, expires after 30 minutes, and is stored only in memory. The service allows two actual Printful task creations per minute globally, deduplicates requests, and polls no more often than every 12 seconds.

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

Also configure `STRIPE_TEST_JACKET_PRICE_ID` ($69.00 USD) and `STRIPE_TEST_HAT_PRICE_ID` ($27.00 USD) from the same sandbox catalog. Set all five from the same sandbox. Deploy and use only fictional customer details and Stripe test cards. The checkout config is disconnected unless the restricted key, webhook secret and distinct catalog price IDs are present; live-mode keys and live responses/events are rejected. The official Stripe Python SDK and Stripe.js implement the accepted Stripe integration plan. Prices are verified against the sandbox catalog and enforced server-side ($69.00 jacket, $27.00 hat); the shipping-aware test form adds the verified Printful rate, while tax remains disabled. Personalized cart lines require a recently completed matching mockup before a Checkout Session is created. An expired preview should be regenerated, then the old cart line replaced. The tab-scoped cart retains options and a checkout access token in session storage, not card data. Stripe creates the secure embedded payment form.

Stripe event signatures are verified using the raw body and timestamp. A verified paid test session records a single idempotent metadata marker in Stripe. The signed successful payment webhook then automatically simulates fulfillment preparation for eligible non-custom merchandise. No actual fulfillment, email or real charge occurs. Sandbox review transitions are stored as limited metadata in Stripe. When SHOP_SANDBOX_LEDGER_DIR is configured on a mounted disk, a private SQLite ledger also stores a deterministic reference, keyed plan fingerprint, creation state and synthetic local receipt ID. It never stores payment credentials or recipient details. Test session metadata includes selected variant/name and quantity to validate the future handoff; production artwork is not stored by this system. Before launch, verify actual sandbox transactions, webhook delivery and payment failures; obtain production-ready art, implement durable order storage/idempotency, shipping/tax, refund and privacy policies, fulfillment review, and complete production security/compliance review. Never enable live mode by changing key prefixes here.

Official docs: https://docs.stripe.com/checkout/embedded/quickstart and https://docs.stripe.com/webhooks/signature.

For testing on GitHub Pages, the checkout document loads separately and applies a restrictive CSP meta tag; before production, host checkout where equivalent HTTP security headers can be enforced and verify all enabled payment methods under that policy. The sandbox catalog has no tax categories or registrations configured. Confirm tax registration, rates and product tax categories before enabling live collection.

## US shipping estimate & draft review (sandbox only)

The cart requests `POST /api/shipping/quote` for a US state, ZIP and optional city. It validates merchandise and quantity server-side, intersects jacket size with the actual saved template, and resolves hat colors from verified external IDs on the published store product. It requests `POST /shipping/rates` from Printful, with no markup; only valid USD options are returned. The endpoint does not store the destination, send the name on a jacket, or call Printful's order API. ZIP-level rates are estimates, not a guaranteed full-address quote. The shipping-aware sandbox checkout requires a fresh full-address quote and server-authorized shipping option before payment; tax remains disabled. Verify the two hat options and mixed-cart rates against the configured Printful store after deployment.

New, verified paid sandbox sessions retain a deterministic draft review reference and a production-art review status alongside their original order specifications in Stripe metadata. These are review markers only, not Printful drafts; repeat signed webhook delivery must not create another record. Previously processed test sessions remain unchanged. Older queued, held or partially simulated orders can be processed with one authenticated recovery action.

### Launch gates (do not enable live payments yet)

1. Use a Stripe Checkout integration supporting a server-authoritative address-dependent shipping update, and collect the complete US delivery address. Verify the final rate after any address/cart change; if Printful is unavailable, block checkout, not fall back to a guessed charge. Test all enabled payment methods, shipping option changes and cancellations in sandbox.
2. Confirm sales-tax registration with the owner; configure eligible registrations and product tax codes, calculate tax on merchandise and shipping as applicable, and verify sandbox totals. Tax remains disabled pending owner action.
3. Obtain and review full-resolution production jacket panels (including unmodified back and accurate personalized lettering) and the published hat's synced artwork. Retain the exact approved print asset securely through order creation, review and production; never send temporary preview art or a customer name as a substitute for a print file.
4. Add durable order state and production-art storage, retry/reconciliation and deterministic Printful external IDs. Verify paid Stripe sessions server-side, check currency, item variants, quantity, personalization, shipping, tax and paid amount against the stored order. Create a Printful **draft** only after verified payment; reconcile by external ID after timeouts. The intended future policy is automatic fulfillment of specifically approved standard products after validating payment, costs, variants, availability and artwork; hold personalized or ambiguous orders for review. No automatic confirmation or real order transport exists in this sandbox. Separately obtain authorization and verify production safeguards before enabling real draft creation or automatic confirmation. Do not store customer information in this repository or on ephemeral free Render disk.
5. Test the complete sandbox order lifecycle without creating real Printful orders. Review full security headers, refund/return and privacy policies, failure and duplicate handling, operational alerts, shipping/production cost reconciliation, automated standard-product handling and exception review. Separate live catalog, keys and webhook from sandbox; activate actual charging and production only with the owner's separate explicit approval.

Official references: https://developers.printful.com/docs/#tag/Shipping-Rate-API ; https://docs.stripe.com/payments/checkout/custom-shipping-options ; https://docs.stripe.com/tax/registering ; https://render.com/docs/free

### Shipping-aware embedded form (staged sandbox prototype)

Leave `STRIPE_TEST_SHIPPING_FORM` unset (or `0`) until this version's site and backend are deployed together and the restricted sandbox key can update Checkout Sessions. Setting it to `1` advertises the new US-only checkout form; the existing merchandise-only test remains the default. No live key is accepted, and no Printful order is sent. Stripe's embedded form collects the address; the API obtains a full-address rate from Printful, chooses the least-expensive available USD method, and replaces the placeholder rate with that exact amount. The client blocks confirmation until its latest address has a successful Stripe server update; express checkout buttons are disabled because they can bypass the address update. Shipping and merchandise are checked again by the signed webhook; the address is bound to the quote by a session-specific keyed hash (not stored as raw address metadata). Tax and discounts are excluded.

Before enabling: verify that the shipping form, Stripe.js, CSP, restricted key permissions, Stripe metadata update, displayed final totals, wallet exclusion, webhook and address matching actually work against the configured sandbox. Test address changes, failed rates, fast edits, timeouts, expired sessions, declines and replay. A browser can be tampered with, so the webhook must never record a mismatched payment. Do not treat test payment recording as fulfillment. Any mismatched paid sandbox session requires reconciliation; do not deploy this flow live. The single-worker free service and Stripe's 20-second update window can cause timeouts during cold starts or slow Printful responses; a failed update blocks payment.

New merchandise Checkout Sessions use Stripe's per-session
`excluded_payment_method_types` and `wallet_options.link.display=never` to
remove unnecessary payment methods and the optional Link phone/account
enrollment. Stripe still manages payment methods dynamically; cards are not
excluded, and no account-wide payment settings are changed. This applies to
both sandbox checkout surfaces; it does not configure future membership
payments. Verify the actual deployed Stripe form, not just the mocked
browser tests, to confirm the remaining methods and absence of the Link prompt.

### Private owner order review (sandbox only)

The owner dashboard is deliberately unavailable until at least one separate strong owner password is configured in Render. Choose a unique, preferably randomly generated password (12–128 printable ASCII characters, including punctuation but no spaces). This minimum is for sandbox testing only; prefer a longer password and stronger authentication with MFA before accepting live customer orders. Add one or both of the following environment variables directly in the existing free service, without committing or sending passwords in chat:

- `SHOP_OWNER_CHRIS_PASSWORD` — username `chris`
- `SHOP_OWNER_JENNIFER_PASSWORD` — username `jennifer`

If both are set, use different passwords. Once deployed, open https://steel-crown-printful-preview.onrender.com/owner/orders in a browser and use the appropriate credentials. This route is private, same-origin, no-cache, and has per-action CSRF checks and a sign-in attempt limit. The browser prompts for HTTP Basic credentials over HTTPS; use a private browser session on shared devices and close it when finished. Without valid configuration the route returns 404. The restricted sandbox Stripe key needs Checkout Sessions read/list and write access; do not grant live access. Confirm access after deployment.

The queue lists completed Steel Crown sandbox checkout sessions, checks signed-webhook recording, paid amounts, shipping quote integrity and original order specifications, and blocks reconciliation failures. New standard paid orders (synchronized hats and unnamed jackets using the checked template) run sandbox processing from the signed successful Stripe payment webhook, without owner clicks. A single metadata update records the verified draft fingerprint and automatic processing status. The owner dashboard separates exceptions from processed orders. A legacy queued or held order can be processed in one authenticated click; an owner hold is never overwritten by a webhook retry. Invalid or changed product mappings become review exceptions. Transient provider failures return a retryable webhook error; if the provider still fails the dashboard offers a manual retry. The single-worker lock and fresh session retrieval serialize review actions; a completed state survives restarts in Stripe. Historical manual simulation statuses are preserved. The dashboard never records a shipment simply because payment cleared. It includes an order-confirmation preview and retains earlier manual shipment previews; it never sends email or retrieves real tracking. No customer's address or email is copied into the dashboard or review metadata.

`fulfillment.draft_review` constructs a private in-memory candidate draft with deterministic external ID, authenticated synchronized hat variants and, for a jacket without lettering, an exact reviewed Printful template and catalog variant. The saved template revision must still match. An order containing any personalized jacket is blocked in its entirety until full-resolution production panels and lettering are approved. Even a blank jacket or hat is not approved for production by this simulation. `owner_review.draft_request` builds an explicit `POST /orders?confirm=false&update_existing=false` request but never dispatches it. No customer recipient or private draft payload may be logged or returned to the public storefront.

Before real draft creation, obtain approved production artwork, confirm current variant availability and template geometry, use durable production order and artwork storage, review stronger owner authentication and access controls, and implement signed webhook processing, external-ID reconciliation and idempotency across restarts/processes. Request separate authorization for real Printful order-write permissions and actual order submission. Add a production-specific queue, durable retries, cost limits, reconciliation, approved-product allowlist and a kill switch before allowing automatic fulfillment. Automatically confirm only explicitly approved standard products after all launch gates; keep personalized or exception orders on hold. Select and verify notification delivery only after approval, and reconcile real fulfillment status and tracking from authenticated provider events. Confirm sales-tax registration and required checkout/policy changes before live charging.

Run local checks from this directory: `python -m unittest discover`. The optional `owner_review_browser.py` uses Playwright with a local fixture service and fictional checkout data; set `CHROMIUM_EXECUTABLE` if needed. This is not proof of a live sandbox deployment or provider order creation.

References: https://docs.stripe.com/payments/checkout/custom-shipping-options?ui=checkout-form ; https://docs.stripe.com/checkout/form/quickstart ; https://developers.printful.com/docs/#tag/Orders-API

### Read-only cost review (sandbox)

New automatically processed standard test orders request a read-only estimate
from Printful's `POST /orders/estimate-costs` endpoint using already-verified
variant/template IDs, the selected shipping method, and the validated shipping
address (generic recipient name; no email, real recipient name, or order ID).
The actual draft-order endpoint is never called. Only a keyed, bounded summary
of the estimate is stored in sandbox Stripe metadata. The owner dashboard shows
estimated total Printful cost and remaining contribution before Stripe fees and
overhead. It identifies non-positive contribution and shipping discrepancies.
Older orders have no cost estimate; missing API permission, provider failure, or
unexpected currency/amounts are explicitly displayed as unverified. These
estimates are informational, not net profit or permission to fulfill. Before live
launch, require fresh verified costs, reconcile shipping, set approved margin
thresholds and account for payment fees and tax; do not automatically fulfill
an order with missing or adverse cost checks.

Printful API documentation: https://developers.printful.com/docs/#tag/Orders-API

### High-resolution personalized back mockup candidate

The owner-uploaded back and front artwork were located in the Printful
template's design editor and matched to original saved files (same filenames,
dimensions and byte sizes). The back logo is `Steel_Crown_Logo_150DPI.png`,
3000 × 3000 RGBA; the editable layer displays 16.30 × 16.34 inches at
184 DPI. The front crown is `Steel_Crown_Crown_Only_150DPI.png`,
3000 × 2143 RGBA; its layer displays 4.89 × 3.49 inches at 614 DPI.
The two sleeves, details and inside-label layers show black fill. The
original saved template was not modified.

`production_art.build_back_candidate(source_bytes, name)` generates a
4650 × 5400 RGB PNG at 150 DPI from the digest-pinned original high-resolution
back logo, aligning its visible bounds with the previously observed blank
Printful preview. It adds the same gray lettering in the same relative
position without enlarging a product mockup or low-resolution panel. The
candidate was exercised with the matching original local file; source art and
named output are not committed. Unit tests use synthetic artwork. The
function itself is offline. If `PRINTFUL_BACK_SOURCE_FILE_ID` is configured,
the sandbox renderer uses only an authenticated GET of the original file
metadata and a verified, bounded download. It checks the pinned digest,
original dimensions, and size-specific 150 DPI printfile specification before
compositing. One original composition may run at a time; the source cache
expires after 15 minutes. The personalized back proof is ephemeral and served
only to the mockup API via its unguessable job URL. If original retrieval or
validation fails, the existing template-preview artwork is used instead. The
preview API identifies the source as `original_source_candidate` or
`template_preview`; neither is approved for production. No original files or
file URLs are stored in GitHub, and Printful file writes are blocked.

A full-resolution candidate is **not** production approval: independently
verify the precise placement, actual size-specific cut-and-sew printfile
geometry, resulting front and all plain panels including inside label,
stitch settings, Printful preview and a physical sample. Validate the real provider mockups against the physical sample, and keep
production candidate artifacts secure and durable. Neither the prototype nor the current sandbox submits a
real order or uses this generated file in fulfillment.


### Sandbox checkout-return recovery

A signed webhook remains the primary automatic review trigger. If it is
delayed or missed, the customer's original checkout return token authorizes a
read of that exact test Checkout Session from Stripe. A paid shipping session
must pass the same server-owned amount, shipping address fingerprint and
test-mode checks. The return can then record the same idempotent sandbox
metadata and resume an eligible queued standard order, without creating an
order, taking a payment, overriding an owner hold or requiring a second
checkout. The late signed webhook is safe to replay. If simulation fails
after recording payment, report the recorded payment, not a failed charge;
the signed webhook can retry or the owner can inspect the exception.
Personalized orders remain blocked. Neither route replaces durable
production fulfillment reconciliation.


### Private original-artwork provisioning

The owner-only `/owner/artwork` page provides a bounded multipart upload for
the exact reviewed `Steel_Crown_Logo_150DPI.png` file. Owner authentication,
same-origin POST and CSRF protection are required, and the fixed SHA-256 digest
must match before anything is written. Uploaded names are ignored. The original
is saved atomically with private directory/file permissions and reverified
when read; no original-file download route exists. The renderer prefers the
verified local source and still checks the Printful template revision, back
placement dimensions and DPI. Only temporary personalized mockup art is passed
to the mockup API. Production remains blocked.

The default private directory is temporary and can be lost on restart. The
paid sandbox service now has a 1 GB disk mounted at `/var/data`;
`SHOP_ARTWORK_DIR=/var/data/artwork` points to its owner-only subdirectory.
Verify the mount and original digest after deployment; keep a separate backup
of both original files.
Do not put original artwork, customer-named files or credentials in the public
website repository. Do not treat a successful upload or rendered preview as a
production approval. If local artwork is absent, an authenticated Printful file
record may supply an allowlisted URL; only exact digest-matching bytes will be
accepted, including when Printful labels the original URL as a preview.

### Durable local sandbox draft reconciliation

The running sandbox uses verified Stripe session metadata and **never writes
orders to Printful**. Deploy `SHOP_SANDBOX_LEDGER_DIR=/var/data/sandbox-orders`
with the mounted Render disk. `draft_ledger.py` provides a durable SQLite
creation claim, exercised by `sandbox_drafts.py` through an entirely local
synthetic receipt table. Test receipt IDs are not Printful IDs and this database
must never be reused as a production ledger. It stores only the deterministic external
reference, HMAC of the verified order plan, state and verified provider order
ID. It never stores the underlying recipient, artwork, API credentials, or
payment credentials. Use a private, durable, backed-up directory and a
restart-safe process; do not put it on the Free service's ephemeral
filesystem. The unit tests exercise concurrent and repeated delivery, a crash
before creation, an ambiguous timeout after creation, lookup unavailability,
changed plans, and different references sharing a provider ID. When configured, the signed test webhook or verified checkout return uses
the local simulation after payment and mapping checks, before marking
processing complete in Stripe. The owner dashboard verifies the matching
receipt and flags missing storage; duplicate deliveries or ambiguous creation
claims never create another receipt. A storage outage is retryable; a missing
mount is not silently replaced with temporary storage. Historical processed
sandbox sessions remain unchanged. Cost estimates remain informational. No
Printful creation, confirmation, notification, or real payment is possible.

Future real transport: after independently verifying the paid order, approved
product/artwork and fresh acceptable cost, query Printful
`GET /orders/@{external_id}`. Only an explicit authoritative absence may
permit an atomic, durable creation claim. Commit the claim before sending
one unconfirmed `POST /orders?confirm=false&update_existing=false`; never
blindly repeat a write after a timeout or crash. Then look the draft up by
external ID and compare exact approved items, quantities, recipient and
shipping selection rather than trusting its external ID alone. Keep ambiguous
or mismatched orders in review. The prototype deliberately does not implement
automatic confirmation, refunds, tracking, sending notifications or any live
transport. Do not enable any of those without a durable production deployment,
approved mappings and artwork, explicit permissions, tested payment and event
reconciliation, and agreed limits/exception handling.

Operational evidence from sandbox tests: full-resolution personalized
back mockups rendered using the exact verified uploaded source; a standard
hat checkout completed with the real Printful rate and automatically persisted
the sandbox review status in Stripe. Printful returned HTTP 403 (scope)
for the read-only order cost estimate. Keep that as unavailable, not a
positive margin; ensure verified cost and shipping before any eventual
production confirmation. A token with broader order authority must be a
separately authorized, store-scoped credential, stored securely.

To enable **cost estimates only**, add a dedicated store-scoped
`PRINTFUL_ESTIMATE_TOKEN` secret on the existing Render sandbox service,
with Printful's order permission for the Steel Crown Store. Preserve the
existing `PRINTFUL_TOKEN` for rendering, product reads and shipping. This
optional credential is used only for the exact
`POST /orders/estimate-costs` request; it cannot be used to create, update,
or confirm an order. If absent, the original token is used as before.
An authenticated owner can select **Refresh cost estimate** on an already
processed sandbox order to verify the cost without repeating checkout or
creating another simulated receipt. Changed product mappings, unverified
payments and missing local receipts block this action.

#### Reconciled shipping and estimated contribution

Printful's order-cost endpoint can return a price as a JSON number with a
binary floating-point artifact. The cost parser accepts a tiny deviation
from an exact cent while rejecting real sub-cent amounts, invalid currencies,
nonfinite values and excessive amounts. The owner review stores an optional
signed cost breakdown (product subtotal, digitization, Printful tax) and
displays the estimated contribution after an illustrative standard US
domestic card fee of 2.9% + $0.30. This is not a report of actual Stripe
fees, customer sales tax, or net profit. The cost exception queue includes
missing estimates, shipping mismatches and nonpositive estimated
contribution even after the local sandbox receipt is successfully created.
An embroidery digitization charge may be one-time per unique design and
embroidery type; never assume it has already been paid unless Printful's
fresh estimate confirms that. Keep real payment and fulfillment disabled.

For shipping-aware test checkout, even if the dedicated estimate credential
is missing, the full-address checkout requires the exact-item cost lookup. It uses the chosen shipping method from the rate endpoint and
reconciles its shipping amount with the read-only exact-item order-cost
endpoint before updating Stripe. The cart ZIP-level estimate remains
provisional. The exact synced/template mapping is shared with the draft
review. For personalized jackets only the unmodified template is used to
estimate shipping; subsequent paid review still blocks the complete order
and no blank jacket can be submitted in place of the named artwork. If
the cost endpoint fails, the final shipping update fails rather than
silently accepting a different quote. The server refuses to authorize shipping
if the merchandise plus actual shipping cannot cover the full Printful estimate
and estimated card fee. It never adds a shipping markup to compensate. A second
cost check before automatic sandbox processing of new price schedules holds
unprofitable, unavailable or mismatched estimates for owner attention, before
creating a local receipt. Historical v1 simulation records remain readable.
Manual legacy stage transitions cannot bypass the new flow. These are estimates
only; live production requires actual fees, taxes, and a final reconciliation.
Both shipping and cost requests use
shorter upstream timeouts to reduce the risk of exceeding Stripe's
update window. Check latency and retry on the deployed form before launch.
No actual Printful order write, new payment, email or shipment is enabled.
Real fulfillment requires separately approved cost thresholds, fresh cost
and stock checks, reviewed artwork and tax configuration.

References:
- https://developers.printful.com/docs/#tag/Shipping-Rate-API
- https://help.printful.com/hc/en-us/articles/50263327450257-What-are-digitization-and-adjustment-fees-for-embroidery
- https://stripe.com/pricing

### Confirmation rehearsal and live launch checklist

The sandbox now automatically rehearses a second, separately persisted
confirmation stage after its draft verification and cost checks. The local
synthetic confirmation is independently looked up and verified; repeated
webhooks cannot repeat the confirmation even after a worker restart. An
ambiguous claimed confirmation that is still a draft stays in reconciliation.
Failed, missing, unexpectedly submitted or mismatched provider records need
review. Historical `simulated_v1` drafts remain readable; new complete
rehearsals are marked `simulated_v2`. All confirmations here are local SQLite
rows, not Printful orders. Never migrate them to a production ledger.

The future live-only financial preflight (`production_preflight.py`, offline
and not routed or enabled) checks the expanded Checkout Session, PaymentIntent,
Charge, and Balance Transaction returned by Stripe. It requires verified
registration, completed exclusive automatic tax, an undisputed captured card
payment, matching shipping, actual Stripe fee, and positive contribution after
customer tax and full Printful cost. It rejects missing fee data; the
illustrative sandbox fee is not a substitute. It does not authorize any write.
Actual Stripe Tax charges, chargebacks, price changes, refunds, and general
overhead can still affect profit.

Before switching even standard products to production:

1. Owner confirms state sales tax registration and applicable jurisdictions.
   Configure live Stripe Tax accordingly; test tax collection, zero-tax
   jurisdictions, shipping tax, and reporting. Verify tax remittance and
   Printful resale certificate treatment as applicable.
2. Owner verifies live Stripe business/account onboarding, payout and
   Printful funding/billing method. Provision separately scoped live secrets,
   product prices and signed webhook destination via Render. Do not copy
   test identifiers or use a broad estimate token for writes.
3. Independently verify synced hat variants, correct embroidery file, stock,
   per-order final shipping and fees; check and approve a physical sample.
   Use exact original print panels, size-specific print specs, name geometry
   and a physical sample before enabling personalized jackets. Keep jacket
   fulfillment blocked independently; no mockup image is a print file.
4. Implement and verify a separate real provider adapter and production
   ledger, with isolated live configuration, strict signed-event and
   session/charge reconciliation, one write per creation/confirmation claim,
   fresh provider GET checks, cost hold and kill switch. Recheck actual fees
   and the final draft's exact cost; preserve enough working capital for
   Stripe payout delays. Never confirm when the first write is ambiguous.
5. Confirm customer-facing shipping, returns, privacy and support terms;
   test tracking emails without contacting customers. Rehearse a complete
   live low-risk owner purchase and shipping separately, with explicit
   owner approval before spending money or releasing fulfillment. Only
   then enable automated standard orders and monitor first transactions.
   Keep a manual exception queue, not a mandatory approval for every order.

References: https://developers.printful.com/docs/#tag/Orders-API,
https://docs.stripe.com/api/balance_transactions/object,
https://docs.stripe.com/api/charges/object, https://docs.stripe.com/tax,
https://www.ncdor.gov/taxes-forms/sales-and-use-tax/sales-and-use-tax-registration.

#### Isolated live Printful adapter

`production_orders.py` is the private production transport and standard-hat
worker, reached only through the explicitly gated production runtime, never the sandbox checkout. Tests use synthetic provider responses, not actual Printful order
writes. The transport requires a dedicated store-scoped production token,
store ID, and explicit `SHOP_LIVE_FULFILLMENT=enabled` release value; it
rejects reuse of the existing render or estimate token. Keep the flag absent
during testing. A separate mounted `production-orders` directory and a
dedicated ledger HMAC key are required for the future live worker. Never
migrate sandbox claims or receipts into it.

A live signed-checkout verifier must supply the immutable paid order and
fresh expanded Stripe Session with exact approved price, signed shipping
method/amount and valid address. Complete, verify and connect that live
checkout producer, signature-verified event handler, tax configuration and
durable worker scheduling before releasing the adapter. The standard hat
path requires explicit approved per-color sync ID, catalog ID and exact
processed Printful file/embroidery-options fingerprint from physical sample
review. No artwork is approved by deploying this code. Jackets, even without
a personalized name, cannot enter this first production path.

The worker does a read-only exact-item cost estimate and payment
reconciliation before claiming a draft, creates with confirmation and
update-existing both disabled, independently retrieves the order, compares
store/reference/recipient/shipping/quantities, and checks the exact artwork
and stock flags. It refreshes the payment/mapping and final provider order
cost before acquiring a separate confirmation claim. Only a matching fresh
draft with positive contribution can be confirmed. A provider 404 must be
explicitly recognized as order absence; unrecognized errors are not absence.
Timeouts or unexpected provider states stay in review rather than retrying
writes. Reconciled submitted orders are not submitted again. No Stripe
refunds, customer notifications, or real Printful calls are made in tests.
Live provider response validation, final Tax settings and active jurisdiction
registrations, fee/tax treatment, working capital, physical sample approval,
and controlled end-to-end release testing remain required. Do not claim this
adapter alone is an operational live shop.

#### Isolated live Stripe payment verifier

`production_payment.py` adds the private read-only counterpart to the
Printful production adapter. It authenticates signed Stripe events using
the separate live webhook secret, ignores unpaid / unrelated events, and
requires fresh server-retrieved account, Tax settings, active NC
registration, exact live hat Price and Product, Checkout Session and line
items. The server's order-plan HMAC binds the session, price, cart quantities,
shipping method, shipping cost and canonical address. Only an exact match
with reconciled item and shipping tax can supply a VerifiedPlan to the
production worker. No customer address is stored in signed metadata.
The worker still independently verifies capture, refunds, disputes, actual
fees, Printful cost, and ledger/approval state before any write.

This module is NOT a live checkout creator, public webhook route, or
worker scheduler. No live API calls were made during testing; synthetic
fixtures do not establish real provider behavior or tax compliance.
Keep `SHOP_LIVE_PAYMENT_VERIFICATION` absent until the real integration
has been exercised and reviewed. Before release it requires an isolated
restricted `STRIPE_LIVE_SECRET_KEY`, `STRIPE_LIVE_ACCOUNT_ID`, confirmed
`STRIPE_LIVE_HAT_PRICE_ID` and `STRIPE_LIVE_HAT_TAX_CODE`, separate
`STRIPE_LIVE_WEBHOOK_SECRET` and independently generated 32-byte random
hex `SHOP_LIVE_PLAN_SECRET`. Store all secrets in Render's protected
configuration, never in source or chat. None should reuse sandbox secrets.
Provide the actual live Price with tax-exclusive USD 2700 cents and the
owner-confirmed physical-goods tax category; do not assume a general
services preset is correct for merchandise. Test the real shipping-address
quote/signature flow before allowing payment; never expose a payable session
with a placeholder shipping rate. Configure live webhooks and durable job
dispatch/retry before release, and handle failed payment, refund and
dispute exceptions. No production flag is enabled by this code.

#### Live hat checkout and durable webhook staging

The production runtime is gated separately from the public sandbox. The public
shop still cannot accept live payments. Keep all `SHOP_LIVE_*` release flags
unset until the controlled owner pilot passes; no secrets or approval
fingerprints belong in this public repository.

The private `ProductionCheckout` producer checks the live account, product,
tax registration, physical-sample manifest, availability, exact shipping
and current cost before creating an Elements Checkout Session. It requires
server-only shipping updates, sets the entire address and signed immutable
cart on Stripe, verifies Stripe's tax/shipping totals, and returns no client
secret on failure. The Elements frontend is not yet connected and the
provider's live response contract has not been exercised. The existing
sandbox form's zero-shipping placeholder must never be used in the live flow.

The inactive webhook path is
`/api/production/stripe/webhook`. It verifies the Stripe signature, ignores
other flows, acknowledges only after SQLite durably records the session, and
reconciles each job using the idempotent production worker. The Gunicorn
post-worker initialization hook resumes outstanding work after restart on a
mounted private disk. The queue has bounded retries; uncertain provider
writes are terminal reconciliation exceptions, never blind retries.
This route returns 503 until release and prerequisites are configured.

Production configuration: separate restricted live Stripe credentials, live
Hats price and tax code, webhook signing secret, dedicated HMAC key, dedicated
Printful production store/token; `SHOP_LIVE_LEDGER_DIR=/var/data/production-orders`;
`SHOP_LIVE_APPROVED_HATS` containing only the physically approved color mappings
and exact design signatures. Keep live release gates off:
`SHOP_LIVE_WEBHOOK`, `SHOP_LIVE_PAYMENT_VERIFICATION`,
`SHOP_LIVE_FULFILLMENT`, and `SHOP_LIVE_CHECKOUT`. The existing test service
remains operational independently.

Remaining release gates: complete NC tax registration and verify Stripe live
credentials and payment/payout capability; approve the physical hat sample(s);
connect a server-only shipping Elements frontend and owner pilot; surface live
queue exceptions for owner resolution; verify real provider response contracts,
working capital, tax/fee coverage, order confirmation/tracking and customer
policies; perform one separately authorized controlled real order before public
launch. No jacket production file or physical sample is approved by this change.

The owner-only hat pilot page has been removed. Use one real order through the store instead.

#### Public black hat release
The owner may explicitly authorize a limited public release instead of the private
pilot. Set `SHOP_LIVE_PUBLIC_HATS=enabled` only after the live account, Stripe
tax, webhook, production token, sample and persistent ledger checks above pass.
Disable the separate owner pilot when releasing publicly. The public route is
`/shop/black-hat`; the storefront checks `/api/live-hats/config` before
showing the purchase button. One black hat per checkout, US addresses only,
USD 27 plus verified shipping and tax, maximum USD 60. No grey or jacket
production is enabled. The backend checks cost and signed payment independently
before committing fulfillment. Public checkouts have signed short-lived form
tokens, durable replay protection, and global hourly and daily limits.
New sales pause if the durable queue has an order needing manual review or
reconciliation. A customer can bookmark their private status URL for tracking;
Stripe receives the receipt email. Shipment notification email is not implemented.
The first real purchase remains an end-to-end production verification; do not
claim actual paid fulfillment is verified before it occurs.

#### Public cart and browser form
The live cart is stored separately from the sandbox cart. Black hats only, 1–5
per checkout, USD 27 each plus actual shipping and tax, USD 200 maximum total.
The server validates the quantity and binds it to its signed checkout form;
it never trusts the browser's subtotal. The shipping form sends
`Referrer-Policy: same-origin` so browsers include a correct same-origin POST
Origin value. All payment and private status pages still use no-referrer.

#### Opening and closing sales

Set each to `enabled` or `disabled` on Render, then redeploy the current commit.

| Setting | Sells |
| --- | --- |
| `SHOP_LIVE_PUBLIC_HATS` | Black hats |
| `SHOP_LIVE_SELL_JACKETS` | Jackets |
| `SHOP_LIVE_NAMED_JACKETS` | Names on jackets |

These only stop new sales. Paid orders are still made. To stop everything,
including paid orders, set `SHOP_LIVE_FULFILLMENT` to `disabled`.
`SHOP_LIVE_PUBLIC_JACKETS` and `SHOP_LIVE_OWNER_PILOT` are no longer used.

One cart can mix every product: up to 8 different items, 5 of each and $500 of
merchandise. It becomes one Stripe payment and one Printful order, which may ship
in separate packages. `live_catalog.py` holds the products and limits.

If any paid order ends in `review_required` or `reconcile_required`, every product
stops selling until it is resolved.

#### Public pages

Customers order at `https://shop.steelcrownhistoricalfencing.com`, a custom domain
of this service. The same pages on the onrender.com address redirect there. Owner
pages and the Stripe webhook stay on onrender.com. `storefront.py` holds the look
and shared wording. The website no longer has a test cart or test checkout; the
sandbox endpoints and owner sandbox queue remain on the server.

#### Order emails

`order_mail.py` sends the customer a confirmation and tracking links, and tells
the club about each new order and any that get stuck. It is off until
`SHOP_MAIL_USER` (a Gmail address) and `SHOP_MAIL_PASSWORD` (an app password for
it, not the account password) are set on Render. Stripe sends its own receipt
either way. Only the Stripe session ID and which messages were sent are stored.

#### Jackets, plain and personalized

Supersedes earlier notes here that say personalized jackets cannot be fulfilled.
Set `SHOP_LIVE_NAMED_JACKETS=enabled` to sell them. All jackets need
`SHOP_ARTWORK_DIR` and both original artwork files in that
directory (upload them at `/owner/artwork` and `/owner/jacket-front`).

- A finished preview gives the cart a signed approval for that exact name, valid
  for every size. Without it a named jacket is refused, never replaced with an
  unnamed one. Changing `VERSION` in `named_jacket.py` voids old approvals.
- Plain and personalized jackets print the same files, made by `production_art.py`.
  The back logo is a 13" circle with its top edge fixed, to leave room for patches
  below it. The synchronized Printful product and template keep an older 14.9" logo;
  they only prove size, stock and price, and must not be ordered directly.
- Previews use the same back and panels. `PREVIEW_GROUPS` in `server.py` picks the
  models. Printful allows two renders a minute, so customers wait in line in the
  order they arrived. Each new name takes one render; other sizes reuse its photos.
- Printful does not accept the synchronized product's generated panels in a
  custom order. `named_jacket.py` therefore orders the catalog variant with six
  files by URL. Only the back depends on the name. The files are served from
  unguessable `/jacket-print/` URLs and backs are deleted after 90 days.
- Those URLs use `shop.steelcrownhistoricalfencing.com`, a custom domain of this
  Render service, because Printful rejects file hosts containing "printful".
  Its DNS record (CNAME to the service's onrender.com name) must stay in place.
- The worker creates a draft, waits while Printful downloads the files, and
  confirms only if the MD5 Printful reports for each panel matches our file.
  Anything else becomes `review_required`.
- `/owner/jacket-draft` creates an unconfirmed Printful draft for a size and
  name and compares Printful's files with ours. It cannot confirm an order.
- If the artwork or layout changes, change `VERSION` in `named_jacket.py`,
  because Printful caches files by URL.

## Memberships and drop-ins (test version)

Members join only through a personal link from the club dashboard. $60 is charged that day and on the same day each month, or from a later date the admin picks. Drop-ins pay $20 through their own link. Every path returns 404 unless `MEMBERSHIP_DATA_DIR` and a Stripe key are set.

- `membership.py`: requests, sign-ins, permission checks, emails, webhook and hourly check. `membership_pages.py`: all HTML. `membership_billing.py`: all Stripe calls. `membership_store.py`: the private SQLite database.
- `membership_fake.py`: a stand-in for Stripe used by the tests and practice mode only.
- **Stripe is the source of truth.** `Billing.sync` copies one person's subscription and charges after every change, webhook and hourly check.
- **Try it:** `pip install -r requirements.txt`, then `python membership_local.py`. Without a key it runs in practice mode with sample people. Emails appear at `/inbox` and are never sent. `--new-admin` prints a new setup link if a login is lost.
- **Sign-in:** members get an email with a link and a 6-digit code (15 minutes, one use, 5 guesses for the code). The code is for home screen apps, where an emailed link opens in the browser instead. Admins use a password and an emailed 6-digit code (10 minutes, one use, 5 guesses). Refunds, deletions, adding or removing an admin, password changes, backups and lockdown each need a new code for that exact action. Removing an admin also cancels every unused setup link. Tries are limited per visitor (the address in `CF-Connecting-IP`, kept only as a hash), per email and overall. Paying signs someone in only to an account that link created. `PrivateLog` keeps links and queries out of the server's request log.
- **Emails:** `Membership.mail` sends plain text plus a designed version from `membership_pages.email`. Welcome, cancellation, failed-payment and reminder emails that fail are retried by the hourly check, and never block a page.
- **Backups:** daily copies stay on the server's disk for 14 days, so deleted details can remain there that long. With `MEMBERSHIP_BACKUP_PASSPHRASE` set, an encrypted copy is emailed to the club each week. Admins can also download one from Settings. Open one with `python membership_admin.py open-backup FILE OUTPUT`.
- **Restricted key:** write access to Customers, Subscriptions, Products, Prices, Checkout Sessions, Customer portal, Invoices and Refunds, and read access to Charges.
- **Webhook:** `/api/membership/webhook` with `MEMBERSHIP_STRIPE_TEST_WEBHOOK_SECRET`. Events: `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`, `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.paid`, `invoice.payment_failed`, `charge.refunded`, `charge.dispute.created`, `radar.early_fraud_warning.created`.
- **Stripe dashboard settings, not controlled here:** after all retries fail, leave the subscription past due (never cancel); turn on receipts and expiring-card emails; turn on bank debits.
- **Checked against Stripe's test mode with test clocks (2026-12-30):** first charge, later start date, renewal, pause, resume, cancel, undo, end, decline, new card, waive and refund. Stripe's hosted payment page must be checked by hand.
- **On the server:** `python membership_admin.py check` lists what blocks real payments, `setup` creates the prices and portal settings in Stripe, and `new-admin EMAIL NAME` prints a setup link. While there are no admins, `MEMBERSHIP_FIRST_ADMIN="EMAIL NAME"` emails that person a setup link once the club's email works.
- **HEMA Ratings card:** `membership_ratings.py` reads the public page a member, or an admin for them, links, weekly, for the two longsword categories. Off unless `MEMBERSHIP_HEMA_RATINGS=on`. They have no official feed, so their page layout can change. The owner confirmed on 2026-12-31 that HEMA Ratings is fine with this.
- **Photo albums:** `membership_albums.py`. Admins keep one list of Google Photos albums shared by link, and tick who is in each. Members see only albums they are in. The name and cover are read once from the link preview, and a small copy of the cover is kept. Google has no official way to read these, so a link without a preview still works.
- **Moving from Spond:** an invite marked "current member" charges $60 for this month now, then $60 on the 1st. Stripe's page can't do both at once, so the page takes one payment and `Billing._start_on_first` then creates the subscription, dated the 1st, without charging again. The live restricted key's Subscriptions write access covers this.
- **Spond history:** `/club/spond` takes a private JSON file, never committed: `{"people": [{"name", "email", "phone", "since": "YYYY-MM-DD", "classes": [["YYYY-MM-DD", "title"]], "payments": [["YYYY-MM-DD", cents, "membership" or "drop_in"]]}]}`. Only name and email are required. Everything is checked before anything is saved, and repeating it replaces only the Spond history. These payments have IDs starting `spond_` and can't be refunded here. The same page then emails invites to the people picked.
- **Coaching notes:** admins add dated notes to a person's page, each either shared with that student or for admins only. Student pages use `Store.coaching(pid)`, which returns shared notes only.
- **Real payments** stay off unless `MEMBERSHIP_MODE=live` and every check in `membership_billing.live_problems` passes, including the owner's approval and a sales tax decision. Use a new, empty `MEMBERSHIP_DATA_DIR`: a test database can't be reused. Collecting sales tax isn't built.
