/* A strictly local shop demo. No network requests, storage, payment, or fulfillment. */
(() => {
  "use strict";

  const alsoAllowed = /^\p{L}[\p{L}\p{M} .’'\-]*$/u;
  const sizes = new Set(["XS", "S", "M", "L", "XL", "2XL", "3XL"]);
  const quantities = new Set(["1", "2", "3", "4", "5"]);
  const limit = 18;

  function initShop() {
    for (const shop of document.querySelectorAll("[data-sc-shop]")) {
      if (shop.dataset.initialized) continue;
      shop.dataset.initialized = "true";
      const form = shop.querySelector(".sc-shop-form");
      const input = form.querySelector("#sc-shop-last-name");
      const preview = shop.querySelector(".sc-shop-name-preview");
      const counter = shop.querySelector("[data-name-count]");
      const result = shop.querySelector(".sc-shop-test-result");
      const stage = shop.querySelector(".sc-shop-stage");

      const selectView = (view) => {
        stage.dataset.view = view;
        for (const panel of shop.querySelectorAll("[data-gallery-panel]")) {
          panel.hidden = panel.dataset.galleryPanel !== view;
        }
        for (const button of shop.querySelectorAll("[data-gallery-view]")) {
          button.setAttribute("aria-pressed", String(button.dataset.galleryView === view));
        }
        if (view === "personalized") fitName();
      };

      function normalizedName() {
        return input.value.normalize("NFC").trim().replace(/\s+/g, " ").toLocaleUpperCase("en-US");
      }

      function validateName() {
        const name = normalizedName();
        const valid = !name || (Array.from(name).length <= limit && alsoAllowed.test(name));
        input.setCustomValidity(valid ? "" : "Enter up to 18 letters, spaces, hyphens, periods or apostrophes.");
        return valid;
      }

      function updateName({ showBack = false } = {}) {
        const name = normalizedName();
        const valid = validateName();
        counter.textContent = `${Array.from(name).length}/${limit}`;
        preview.textContent = valid ? name : "";
        if (showBack) selectView("personalized");
        else fitName();
      }

      function fitName() {
        // Match the sample mockup's letter height, shrinking longer names to fit.
        preview.style.fontSize = "5.2cqw";
        if (stage.dataset.view !== "personalized" || !preview.clientWidth || !preview.textContent) return;
        const css = getComputedStyle(preview);
        const ctx = document.createElement("canvas").getContext("2d");
        ctx.font = `${css.fontWeight} ${css.fontSize} ${css.fontFamily}`;
        const textWidth = ctx.measureText(preview.textContent).width;
        if (textWidth > preview.clientWidth * .97) {
          preview.style.fontSize = `${5.2 * preview.clientWidth * .97 / textWidth}cqw`;
        }
      }

      function clearResult() {
        result.hidden = true;
      }

      for (const button of shop.querySelectorAll("[data-gallery-view]")) {
        button.addEventListener("click", () => selectView(button.dataset.galleryView));
      }

      shop.querySelector("[data-view-name]").addEventListener("click", () => {
        selectView("personalized");
        stage.scrollIntoView({ block: "center", behavior: "instant" });
        shop.querySelector('[data-gallery-view="personalized"]').focus({ preventScroll: true });
      });

      input.addEventListener("input", () => {
        updateName({ showBack: true });
        clearResult();
      });
      form.addEventListener("change", clearResult);

      form.addEventListener("submit", (event) => {
        event.preventDefault();
        const data = new FormData(form);
        const size = data.get("size");
        const quantity = data.get("quantity");
        if (!validateName() || !form.reportValidity() || !sizes.has(size) || !quantities.has(quantity)) return;
        shop.querySelector("[data-order-size]").textContent = size;
        shop.querySelector("[data-order-quantity]").textContent = quantity;
        shop.querySelector("[data-order-name]").textContent = normalizedName() || "None";
        result.hidden = false;
      });

      shop.querySelector("[data-reset-order]").addEventListener("click", () => {
        form.reset();
        updateName();
        selectView("back");
        clearResult();
        form.querySelector("[name=size]").focus();
      });

      if (typeof ResizeObserver === "function") {
        const observer = new ResizeObserver(() => fitName());
        observer.observe(stage);
      }
      updateName();
      form.querySelector("[type=submit]").disabled = false;
      form.inert = false;
    }
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initShop, { once: true });
  } else {
    initShop();
  }
  // Material's navigation.instant replaces the page without a full reload.
  if (typeof document$ !== "undefined" && typeof document$.subscribe === "function") {
    document$.subscribe(initShop);
  }
})();
