---
title: Shop
description: Steel Crown team apparel preview.
hide:
  - toc
  - navigation
---

# Steel Crown Shop

<div class="sc-shop" data-sc-shop markdown="0">
  <p class="sc-shop-notice"><strong>Test shop</strong> · No payments collected or products shipped.</p>
  <div class="sc-shop-grid">
    <section class="sc-shop-gallery" aria-label="Jacket preview">
      <div class="sc-shop-stage" data-view="back">
        <div class="sc-shop-visual" data-gallery-panel="front" hidden>
          <img src="../assets/shop/team-jacket-flat-front.webp" alt="Front of the black Steel Crown bomber jacket with a white crown on the chest" width="800" height="800" decoding="async" fetchpriority="high">
        </div>
        <div class="sc-shop-visual" data-gallery-panel="back">
          <img src="../assets/shop/team-jacket-back-sample.webp" alt="Original Printful rear mockup with LAST NAME HERE lettering above the Steel Crown emblem" width="800" height="800" decoding="async">
        </div>
        <div class="sc-shop-visual" data-gallery-panel="personalized" hidden>
          <img src="../assets/shop/team-jacket-back.webp" alt="Back of the black Steel Crown bomber jacket with the circular club emblem" width="800" height="800" decoding="async">
          <span class="sc-shop-name-preview" aria-hidden="true"></span>
        </div>
        <div class="sc-shop-visual" data-gallery-panel="model" hidden>
          <img src="../assets/shop/team-jacket-front.webp" alt="Model wearing the black Steel Crown bomber jacket" width="400" height="400" decoding="async">
        </div>
      </div>
      <div class="sc-shop-gallery-options" role="group" aria-label="Jacket view">
        <button type="button" data-gallery-view="front" aria-pressed="false">Front</button>
        <button type="button" data-gallery-view="back" aria-pressed="true">Back</button>
        <button type="button" data-gallery-view="personalized" aria-pressed="false">Your name</button>
        <button type="button" data-gallery-view="model" aria-pressed="false">On model</button>
      </div>
      <p class="sc-shop-gallery-note">Back shows the original Printful mockup. Your name shows an illustrative preview; final print artwork will be generated separately.</p>
    </section>
    <section class="sc-shop-product" aria-labelledby="sc-shop-product-name">
      <h2 id="sc-shop-product-name">Steel Crown Team Jacket</h2>
      <p class="sc-shop-product-type">Unisex all-over print bomber jacket</p>
      <p class="sc-shop-product-description">Black zip-up jacket featuring the Steel Crown emblem and optional personalized lettering across the upper back.</p>
      <form class="sc-shop-form" autocomplete="off" inert>
        <fieldset class="sc-shop-field">
          <legend>Size</legend>
          <div class="sc-shop-sizes">
            <label><input type="radio" name="size" value="XS" required><span>XS</span></label>
            <label><input type="radio" name="size" value="S" required><span>S</span></label>
            <label><input type="radio" name="size" value="M" required><span>M</span></label>
            <label><input type="radio" name="size" value="L" required><span>L</span></label>
            <label><input type="radio" name="size" value="XL" required><span>XL</span></label>
            <label><input type="radio" name="size" value="2XL" required><span>2XL</span></label>
            <label><input type="radio" name="size" value="3XL" required><span>3XL</span></label>
          </div>
        </fieldset>
        <div class="sc-shop-field">
          <label for="sc-shop-last-name">Last name on back <span class="sc-shop-optional">(optional)</span></label>
          <input id="sc-shop-last-name" type="text" placeholder="e.g. MINEWEASER" maxlength="18" aria-describedby="sc-shop-name-note" spellcheck="false" autocapitalize="characters">
          <div class="sc-shop-name-note" id="sc-shop-name-note"><span>Uppercase lettering · gray preview</span><span data-name-count>0/18</span></div>
          <button type="button" class="sc-shop-view-name" data-view-name>See your name</button>
        </div>
        <div class="sc-shop-field sc-shop-quantity">
          <label for="sc-shop-quantity">Quantity</label>
          <select id="sc-shop-quantity" name="quantity">
            <option value="1">1</option><option value="2">2</option><option value="3">3</option><option value="4">4</option><option value="5">5</option>
          </select>
        </div>
        <div class="sc-shop-total">
          <span>Price</span><strong>Not set · test only</strong>
        </div>
        <button type="submit" class="sc-shop-test-button" disabled>Create test order</button>
        <div class="sc-shop-test-result" role="status" aria-live="polite" hidden>
          <strong>Test order created</strong>
          <dl>
            <dt>Product</dt><dd>Steel Crown Team Jacket</dd>
            <dt>Size</dt><dd data-order-size></dd>
            <dt>Quantity</dt><dd data-order-quantity></dd>
            <dt>Name on back</dt><dd data-order-name></dd>
          </dl>
          <p>This is an on-screen simulation. No payment, shipment, or Printful order has been created.</p>
          <button type="button" data-reset-order>Start another test</button>
        </div>
      </form>
      <noscript><p>Enable JavaScript to try the name preview and simulated order.</p></noscript>
    </section>
  </div>
</div>
