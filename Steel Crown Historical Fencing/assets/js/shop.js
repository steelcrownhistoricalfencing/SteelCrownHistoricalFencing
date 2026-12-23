/* Printful preview-only storefront. No payment or fulfillment API. */
(() => {
  "use strict";
  const sizes = new Set(["XS","S","M","L","XL","2XL","3XL"]);
  const quantities = new Set(["1","2","3","4","5"]);
  const validText = /^\p{L}[\p{L}\p{M} .’'\-]*$/u;
  const wait = ms => new Promise(resolve => setTimeout(resolve,ms));

  function initShop() {
    for (const shop of document.querySelectorAll("[data-sc-shop]")) {
      if (shop.dataset.initialized) continue;
      shop.dataset.initialized = "true";
      const form = shop.querySelector(".sc-shop-form");
      const input = form.querySelector("#sc-shop-last-name");
      const counter = shop.querySelector("[data-name-count]");
      const gallery = shop.querySelector(".sc-shop-gallery-options");
      const originalGallery = gallery.innerHTML;
      const photo = shop.querySelector("[data-main-photo]");
      const caption = shop.querySelector("[data-gallery-caption]");
      const render = shop.querySelector("[data-generate-preview]");
      const status = shop.querySelector("[data-render-status]");
      const result = shop.querySelector(".sc-shop-test-result");
      const api = shop.dataset.previewApi.replace(/\/$/,"");
      let connected = false, availableNames = [], busy = false, revision = 0;
      let selectedRender = null;

      function name() { return input.value.normalize("NFC").trim().replace(/\s+/g," ").toLocaleUpperCase("en-US"); }
      function size() { return form.querySelector("[name=size]:checked")?.value || ""; }
      function validate() {
        const text=name();
        const valid=!text || (Array.from(text).length<=18 && validText.test(text));
        input.setCustomValidity(valid ? "" : "Enter up to 18 letters, spaces, hyphens, periods or apostrophes.");
        counter.textContent=Array.from(text).length+"/18";
        return valid;
      }
      function selectPhoto(button) {
        for (const b of gallery.querySelectorAll("button")) b.setAttribute("aria-pressed",String(b===button));
        photo.src=button.dataset.photo;
        photo.alt=button.getAttribute("aria-label") || "Jacket product photo";
      }
      gallery.addEventListener("click",e=>{
        const button=e.target.closest("button[data-photo]");
        if (button && gallery.contains(button)) selectPhoto(button);
      });
      function resetGallery() {
        gallery.innerHTML=originalGallery;
        selectPhoto(gallery.querySelector("button"));
        caption.textContent="Original Printful product images. Sample lettering shows where names will appear.";
        selectedRender=null;
      }
      function refreshButton() {
        const canPersonalize=!name() || availableNames.includes(size());
        render.disabled=busy || !connected || !size() || !canPersonalize || !validate();
        if (!connected) return;
        if (busy) return;
        if (name() && !canPersonalize) status.textContent="Personalized previews are not enabled for this size yet. Leave the name blank to test the original Printful render.";
        else if (!size()) status.textContent="Select a size to request a full-resolution mockup.";
        else if (!selectedRender) status.textContent="Printful generates the preview on request. A first personalized render may take a few minutes.";
      }
      async function request(path,options={}) {
        const response=await fetch(api+path,{...options, credentials:"omit",cache:"no-store"});
        const data=await response.json();
        if (!response.ok) throw new Error(data.error || "Printful could not complete the preview.");
        return data;
      }
      async function connect() {
        if (!api) return;
        status.textContent="Connecting to Printful preview service…";
        try {
          const cfg=await request("/api/config");
          connected=cfg.connected===true;
          availableNames=Array.isArray(cfg.personalized_sizes)?cfg.personalized_sizes:[];
          if (!connected) status.textContent="Printful rendering is awaiting setup. You can still test the order form.";
          refreshButton();
        } catch (_) {
          status.textContent="The preview service is unavailable. Refresh the page to reconnect.";
        }
      }
      function renderPhotos(images,personalized) {
        const valid=images.filter(i=>typeof i.url==="string" && i.url.startsWith("https://"));
        if (!valid.length) throw new Error("Printful returned no preview images.");
        gallery.replaceChildren();
        for (const image of valid) {
          const button=document.createElement("button");
          button.type="button";
          button.dataset.photo=image.url;
          button.setAttribute("aria-label",image.label || "Printful jacket mockup");
          button.setAttribute("aria-pressed","false");
          const thumb=document.createElement("img");
          thumb.src=image.url; thumb.alt=""; thumb.loading="lazy"; thumb.referrerPolicy="no-referrer";
          const label=document.createElement("span"); label.textContent=image.label || "Jacket";
          button.append(thumb,label); gallery.append(button);
        }
        const views=Array.from(gallery.querySelectorAll("button"));
        const bestBack=views.find(b=>/men|model/i.test(b.getAttribute("aria-label")) && /back/i.test(b.getAttribute("aria-label")))
          || views.find(b=>/^back$/i.test(b.getAttribute("aria-label"))) || views.find(b=>/back/i.test(b.getAttribute("aria-label")));
        selectPhoto((personalized && bestBack) || views[0]);
        caption.textContent=personalized
          ? "Personalized mockup rendered by Printful using the configured print artwork."
          : "Original product template rendered by Printful. Any sample lettering is part of the template.";
      }
      render.addEventListener("click",async()=>{
        if (render.disabled || !form.reportValidity()) return;
        const s=size(), n=name(), version=++revision;
        busy=true; refreshButton(); status.textContent="Sending your jacket to Printful for rendering…";
        try {
          let job=await request("/api/previews",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({size:s,name:n})});
          for (let i=0; job.status==="pending" && i<25; i++) {
            status.textContent=job.phase==="preparing_artwork" ? "Preparing your name on the original print artwork…" : "Printful is creating your mockup. Please keep this page open…";
            await wait(Math.max(12000,Number(job.poll_after_seconds||12)*1000));
            if (!shop.isConnected || version!==revision) return;
            job=await request("/api/previews/"+encodeURIComponent(job.id));
          }
          if (!shop.isConnected || version!==revision) return;
          if (job.status!=="completed") throw new Error("Preview not ready. Please try again shortly.");
          renderPhotos(job.images,job.personalized===true);
          selectedRender={size:s,name:n};
          status.textContent="Printful preview ready.";
          if (window.innerWidth<=760) photo.scrollIntoView({block:"center",behavior:"smooth"});
        } catch(e) {
          if (version===revision) status.textContent=e.message || "Preview unavailable. Please try again.";
        } finally {
          if (version===revision) {
            busy=false; render.disabled=!connected || !size() || (name()&&!availableNames.includes(size())) || !validate();
          }
        }
      });
      function invalidate() {
        revision++;busy=false;
        if (selectedRender) resetGallery();
        result.hidden=true;validate();refreshButton();
      }
      input.addEventListener("input",invalidate);
      for(const radio of form.querySelectorAll("[name=size]")) radio.addEventListener("change",invalidate);
      form.addEventListener("change",()=>{result.hidden=true;});
      form.addEventListener("submit",event=>{
        event.preventDefault();
        const data=new FormData(form);
        if (!validate() || !form.reportValidity() || !sizes.has(data.get("size")) || !quantities.has(data.get("quantity"))) return;
        shop.querySelector("[data-order-size]").textContent=data.get("size");
        shop.querySelector("[data-order-quantity]").textContent=data.get("quantity");
        shop.querySelector("[data-order-name]").textContent=name()||"None";
        result.hidden=false;
      });
      shop.querySelector("[data-reset-order]").addEventListener("click",()=>{
        form.reset();invalidate();resetGallery();form.querySelector("[name=size]").focus();
      });
      validate();form.inert=false;form.querySelector("[type=submit]").disabled=false;connect();
    }
  }
  if (document.readyState==="loading") document.addEventListener("DOMContentLoaded",initShop,{once:true});
  else initShop();
  if (typeof document$!=="undefined" && typeof document$.subscribe==="function") document$.subscribe(initShop);
})();
