---
title: Test Checkout
description: Test Steel Crown's secure Stripe checkout. No real payments or shipments.
hide:
  - toc
  - navigation
---

<div class="sc-shop sc-checkout-page" data-sc-checkout markdown="0">
  <nav class="sc-store-breadcrumb" aria-label="Shop breadcrumb"><a href="../">Shop all</a><span aria-hidden="true">/</span><a href="../cart/">Cart <span data-cart-count>0</span></a><span aria-hidden="true">/</span><span aria-current="page">Checkout</span></nav>
  <header class="sc-store-heading"><div><h1>Test checkout</h1><p>Payment details are entered only in Stripe's secure form.</p></div></header>
  <p class="sc-shop-notice"><strong>Test mode only.</strong> No real cards, charges, orders or shipments. Use Stripe test cards and fictional customer details.</p>
  <div class="sc-checkout-review" data-checkout-review>
    <h2>Review your test order</h2><div data-checkout-lines></div>
    <div class="sc-cart-summary-row"><span>Merchandise total</span><strong data-checkout-total>—</strong></div>
    <p class="sc-cart-note" data-checkout-note>Shipping and tax are excluded from this test. Your selected jacket lettering and size will be included with the test session.</p>
    <button type="button" class="sc-checkout-action" data-start-checkout disabled>Open Stripe test checkout</button>
  </div>
  <div class="sc-checkout-status" role="status" aria-live="polite" data-checkout-status>Checking Stripe availability…</div>
  <div id="sc-stripe-checkout" data-stripe-mount></div>
  <div class="sc-more-products"><a href="../cart/">← Back to cart</a><a href="../">Shop all</a></div>
  <noscript><p>JavaScript is needed for Stripe test checkout.</p></noscript>
</div>
