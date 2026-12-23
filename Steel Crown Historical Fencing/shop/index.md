---
title: Shop
description: Steel Crown team apparel preview.
hide:
  - toc
  - navigation
---

# Steel Crown Shop

<div class="sc-shop" data-sc-shop data-preview-api="https://steel-crown-printful-preview.onrender.com" markdown="0">
  <p class="sc-shop-notice"><strong>Store preview</strong> · No payments or shipments.</p>
  <div class="sc-shop-grid">
    <section class="sc-shop-gallery" aria-label="Jacket photography">
      <div class="sc-shop-stage">
        <img data-main-photo src="../assets/shop/team-jacket-model-back.webp" alt="Steel Crown jacket on a model, rear view" width="800" height="800" fetchpriority="high">
      </div>
      <div class="sc-shop-gallery-options" role="group" aria-label="Product photos">
        <button type="button" data-photo="../assets/shop/team-jacket-model-back.webp" aria-pressed="true" aria-label="Model back"><img src="../assets/shop/team-jacket-model-back.webp" alt="" width="800" height="800"><span>Model back</span></button>
        <button type="button" data-photo="../assets/shop/team-jacket-flat-front.webp" aria-pressed="false" aria-label="Front"><img src="../assets/shop/team-jacket-flat-front.webp" alt="" width="800" height="800"><span>Front</span></button>
        <button type="button" data-photo="../assets/shop/team-jacket-back-sample.webp" aria-pressed="false" aria-label="Back"><img src="../assets/shop/team-jacket-back-sample.webp" alt="" width="800" height="800"><span>Back</span></button>
        <button type="button" data-photo="../assets/shop/team-jacket-front.webp" aria-pressed="false" aria-label="Model front"><img src="../assets/shop/team-jacket-front.webp" alt="" width="400" height="400"><span>Model front</span></button>
      </div>
      <p class="sc-shop-gallery-note" data-gallery-caption>Original Printful product images. Sample lettering shows where names will appear.</p>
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
          <div class="sc-shop-name-note" id="sc-shop-name-note"><span>Uppercase lettering</span><span data-name-count>0/18</span></div>
          <button type="button" class="sc-shop-render-button" data-generate-preview disabled>Generate Printful preview</button>
          <p class="sc-shop-render-status" data-render-status role="status" aria-live="polite">Preview service is being connected.</p>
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
      <noscript><p>Enable JavaScript to request a Printful preview and try a simulated order.</p></noscript>
    </section>
  </div>
</div>
