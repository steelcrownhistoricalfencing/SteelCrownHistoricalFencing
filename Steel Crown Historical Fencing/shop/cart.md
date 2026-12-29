---
title: Cart
description: Review your Steel Crown cart.
hide:
  - toc
  - navigation
---

<div class="sc-shop sc-cart-page" data-sc-cart markdown="0">
  <nav class="sc-store-breadcrumb" aria-label="Shop breadcrumb"><a href="../">Shop all</a><span aria-hidden="true">/</span><span aria-current="page">Cart</span></nav>
  <header class="sc-store-heading"><div><h1>Your cart</h1><p data-cart-description>Review your club apparel.</p></div><a href="../">Continue shopping →</a></header>
  <p class="sc-shop-notice" data-cart-test-notice><strong>Test store</strong> · No real charges, orders or shipments. Use fictional details during testing.</p>
  <p class="sc-shop-notice" data-cart-live-notice hidden><strong>Live store</strong> · This cart is for hats. Jackets are ordered from their own page.</p>
  <div class="sc-cart-layout">
    <section class="sc-cart-items" aria-label="Cart items" data-cart-items><p>Loading your cart…</p></section>
    <aside class="sc-cart-summary" aria-label="Order summary">
      <h2>Order summary</h2>
      <div class="sc-cart-summary-row"><span>Merchandise subtotal</span><strong data-cart-total>—</strong></div>
      <form class="sc-shipping-form" data-shipping-form hidden>
        <h3>Estimate shipping</h3>
        <p class="sc-cart-note">United States only. Use a test destination; no street address needed.</p>
        <label for="sc-ship-state">State</label>
        <select id="sc-ship-state" name="state_code" required><option value="">Choose a state</option></select>
        <label for="sc-ship-zip">ZIP code</label>
        <input id="sc-ship-zip" name="zip" placeholder="28202" autocomplete="off" inputmode="numeric" pattern="[0-9]{5}(-[0-9]{4})?" maxlength="10" required>
        <label for="sc-ship-city">City (optional)</label>
        <input id="sc-ship-city" name="city" maxlength="80" autocomplete="off" placeholder="Charlotte">
        <button type="submit" data-shipping-submit>Get Printful rates</button>
        <p class="sc-cart-note" data-shipping-status role="status" aria-live="polite"></p>
        <div data-shipping-rates></div>
      </form>
      <p class="sc-cart-note" data-test-cart-shipping-note>Shipping rates shown here are estimates. Review the final test total at checkout. Sales tax is excluded.</p>
      <a class="sc-checkout-action" data-cart-next href="../checkout/" hidden>Continue to test checkout</a>
      <p class="sc-cart-note" data-live-cart-shipping-note hidden>Actual Printful shipping and applicable sales tax calculated before payment.</p>
      <p class="sc-cart-note" data-quote-status role="status" aria-live="polite"></p>
    </aside>
  </div>
  <noscript><p>Enable JavaScript to use the cart.</p></noscript>
</div>
