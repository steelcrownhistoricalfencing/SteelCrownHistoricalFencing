/* Printful product gallery and cart. Live hats are separate from previews. */
(() => {
  "use strict";
  const sizes = new Set(["XS","S","M","L","XL","2XL","3XL"]);
  const quantities = new Set(["1","2","3","4","5"]);
  const validText = /^\p{L}[\p{L}\p{M} .’'\-]*$/u;
  const wait = ms => new Promise(resolve => setTimeout(resolve,ms));

  // Gallery and enlargement are independent of personalization, so a standard
  // product (such as a hat) can use the same page presentation without an API.
  function initGallery(shop) {
    const gallery=shop.querySelector(".sc-shop-gallery-options");
    const photo=shop.querySelector("[data-main-photo]");
    const dialog=shop.querySelector("[data-photo-dialog]");
    if (!gallery || !photo) return null;
    function selectPhoto(button) {
      for (const b of gallery.querySelectorAll("button")) b.setAttribute("aria-pressed",String(b===button));
      photo.src=button.dataset.photo;
      photo.alt=button.getAttribute("aria-label") || "Product photo";
    }
    gallery.addEventListener("click",e=>{
      const button=e.target.closest("button[data-photo]");
      if (button && gallery.contains(button)) selectPhoto(button);
    });
    if (dialog) {
      shop.querySelector("[data-photo-zoom]")?.addEventListener("click",()=>{
        const zoom=dialog.querySelector("[data-zoom-photo]");
        zoom.src=photo.currentSrc || photo.src; zoom.alt=photo.alt;
        dialog.querySelector("[data-zoom-caption]").textContent=photo.alt;
        dialog.showModal();
      });
      dialog.querySelector("[data-close-zoom]").addEventListener("click",()=>dialog.close());
      dialog.addEventListener("click",e=>{ if(e.target===dialog) dialog.close(); });
      dialog.addEventListener("close",()=>dialog.querySelector("[data-zoom-photo]").removeAttribute("src"));
    }
    return { gallery, photo, selectPhoto };
  }
  function initShop() {
    for (const shop of document.querySelectorAll("[data-sc-shop]")) {
      if (shop.dataset.initialized) continue;
      shop.dataset.initialized = "true";
      const shared=initGallery(shop);
      const sizeGuide=shop.querySelector("[data-size-guide-link]");
      sizeGuide?.addEventListener("click",()=>{
        const guide=document.getElementById(sizeGuide.hash.slice(1));
        if (guide) guide.open=true;
      });
      const form = shop.querySelector(".sc-shop-form");
      if (!form) continue;
      const result = shop.querySelector(".sc-shop-test-result");
      function addToCart(item) {
        const error=shop.querySelector("[data-cart-error]");
        try {
          if (!window.SteelCrownCart) throw new Error("Cart is unavailable. Refresh this page.");
          window.SteelCrownCart.add(item);
          error.hidden=true;
          return true;
        } catch (e) {
          result.hidden=true; error.textContent=e.message; error.hidden=false;
          return false;
        }
      }
      // A fixed-design item can switch between real color-specific product
      // galleries without calling Printful or creating a live order.
      if (!shop.dataset.previewApi) {
        const {gallery,selectPhoto}=shared;
        const price=Number(shop.dataset.priceCents || 0);
        const colors=new Set(Array.from(form.querySelectorAll("[name=color]")).map(el=>el.value));
        const money=cents=>new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format(cents/100);
        function color() { return form.querySelector("[name=color]:checked")?.value || ""; }
        function subtotal() { return money(price*Number(form.querySelector("[name=quantity]").value)); }
        function updateColor() {
          const selected=color();
          const matching=Array.from(gallery.querySelectorAll("button[data-variant]")).filter(button=>button.dataset.variant===selected);
          for (const button of gallery.querySelectorAll("button[data-variant]")) button.hidden=button.dataset.variant!==selected;
          if (matching.length) selectPhoto(matching[0]);
          shop.querySelector("[data-current-color]").textContent=selected;
          shop.querySelector("[data-gallery-caption]").textContent=selected+" · Original Printful mockups.";
        }
        function updateSubtotal() { shop.querySelector("[data-subtotal]").textContent=subtotal(); }
        form.addEventListener("submit",event=>{
          event.preventDefault();
          const qty=new FormData(form).get("quantity");
          if (!colors.has(color()) || !quantities.has(qty) || !form.reportValidity()) return;
          if (!addToCart({product:"dad-hat",color:color(),quantity:Number(qty)})) return;
          shop.querySelector("[data-order-color]").textContent=color();
          shop.querySelector("[data-order-quantity]").textContent=qty;
          shop.querySelector("[data-order-subtotal]").textContent=subtotal();
          result.hidden=false;
        });
        form.addEventListener("change",event=>{
          if (event.target.name==="color") updateColor();
          updateSubtotal();result.hidden=true;
        });
        shop.querySelector("[data-reset-order]")?.addEventListener("click",()=>{
          form.reset();updateColor();updateSubtotal();result.hidden=true;form.querySelector("[name=color]").focus();
        });
        updateColor();updateSubtotal();form.inert=false;form.querySelector("[type=submit]").disabled=false;
        continue;
      }
      const {gallery,photo,selectPhoto}=shared;
      const input = form.querySelector("#sc-shop-last-name");
      const counter = shop.querySelector("[data-name-count]");
      const originalGallery = gallery.innerHTML;
      const caption = shop.querySelector("[data-gallery-caption]");
      const render = shop.querySelector("[data-generate-preview]");
      const status = shop.querySelector("[data-render-status]");
      const progress = shop.querySelector("[data-render-progress]");
      const orderButton = form.querySelector("[type=submit]");
      const orderNote = shop.querySelector("[data-order-note]");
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
      function resetGallery() {
        gallery.innerHTML=originalGallery;
        selectPhoto(gallery.querySelector("button"));
        caption.textContent="Original Printful product images. Sample lettering shows where names will appear.";
        selectedRender=null;
      }
      function refreshOrder() {
        const matching=selectedRender && selectedRender.size===size() && selectedRender.name===name();
        const valid=validate();
        const live=shop.dataset.liveJacketReady==="yes", liveNames=shop.dataset.liveNamesReady==="yes";
        orderButton.disabled=busy || !size() || !valid || (live && !liveNames ? !!name() : (!!name() && !matching));
        if(live){
          orderButton.textContent=liveNames && name() ? "Buy personalized jacket" : "Buy standard jacket";
          if(orderNote && liveNames && name()){
            orderNote.textContent=busy ? "Wait for your personalized preview to finish."
              : !matching ? "Generate your preview and check the name before ordering."
              : "The name will be printed exactly as shown in your preview. Check the spelling before you buy.";
            return;
          }
          if(orderNote)orderNote.textContent=name()?"Personalized jackets are preview-only for now. Clear the name to order the standard jacket.":"US shipping and applicable sales tax are added before payment. Jacket and hat orders are separate.";
          return;
        }
        if (orderNote) orderNote.textContent=busy
          ? "Wait for your personalized preview to finish."
          : !valid ? "Use up to 18 letters, spaces, hyphens, periods or apostrophes."
          : !size() ? "Select your size to add to the test cart."
          : name() && !matching ? "Generate and review your personalized photos first."
          : "Test cart only. Shipping and taxes are not included.";
      }
      function refreshButton() {
        const canPersonalize=!name() || availableNames.includes(size());
        if (progress) progress.hidden=!busy;
        refreshOrder();
        render.disabled=busy || !connected || !size() || !canPersonalize || !validate();
        if (!connected) return;
        if (busy) return;
        if (!validate()) status.textContent="Please use letters, spaces, hyphens, periods or apostrophes (up to 18 characters).";
        else if (!size()) status.textContent="Choose a size to enable your Printful preview.";
        else if (name() && !canPersonalize) status.textContent="Personalized previews are not enabled for this size yet. Leave the name blank to test the original Printful render.";
        else if (!selectedRender) status.textContent="See your jacket before you order. A preview usually takes under a minute.";
      }
      async function request(path,options={}) {
        const response=await fetch(api+path,{...options, credentials:"omit",cache:"no-store"});
        const data=await response.json();
        if (!response.ok) throw new Error(data.error || "Printful could not complete the preview.");
        return data;
      }
      async function connect() {
        if (!api) return;
        status.textContent="Connecting to Printful. This can take a moment…";
        try {
          const cfg=await request("/api/config");
          connected=cfg.connected===true;
          availableNames=Array.isArray(cfg.personalized_sizes)?cfg.personalized_sizes:[];
          if (!connected) status.textContent="Printful rendering is awaiting setup. You can still add an unpersonalized jacket to the test cart.";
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
        caption.textContent=(personalized ? "Your jacket with your name. " : "Your jacket without a name. ")
          +"Digital preview; printed colors and placement can vary slightly.";
      }
      render.addEventListener("click",async()=>{
        if (render.disabled || !form.reportValidity()) return;
        const s=size(), n=name(), version=++revision;
        busy=true; result.hidden=true; selectedRender=null; refreshButton(); status.textContent="Starting your preview…";
        try {
          let job=await request("/api/previews",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({size:s,name:n})});
          // Waiting in line has no fixed limit; rendering itself does.
          for (let rendering=0; job.status==="pending" && rendering<25;) {
            if (job.phase==="waiting") {
              const place=Number(job.place_in_line)||1, minutes=Math.ceil(place/2);
              status.textContent=place>1 ? "You're number "+place+" in line, about "+minutes+(minutes===1?" minute.":" minutes.")+" Please keep this page open."
                : "You're next. Please keep this page open…";
            } else {
              rendering++;
              status.textContent="Creating your photos. This usually takes under a minute…";
            }
            await wait(Math.max(12000,Number(job.poll_after_seconds||12)*1000));
            if (!shop.isConnected || version!==revision) return;
            job=await request("/api/previews/"+encodeURIComponent(job.id));
          }
          if (!shop.isConnected || version!==revision) return;
          if (job.status!=="completed") throw new Error("Preview not ready. Please try again shortly.");
          renderPhotos(job.images,job.personalized===true);
          selectedRender={size:s,name:n,id:job.id};
          status.textContent=n ? "Your preview is ready. Check the spelling." : "Your preview is ready.";
          if (window.innerWidth<=760) photo.scrollIntoView({block:"center",behavior:"smooth"});
        } catch(e) {
          if (version===revision) status.textContent=e.message || "Preview unavailable. Please try again.";
        } finally {
          if (version===revision) {
            busy=false; if(progress) progress.hidden=true; refreshOrder(); render.disabled=!connected || !size() || (name()&&!availableNames.includes(size())) || !validate();
          }
        }
      });
      function invalidate() {
        revision++;
        if (selectedRender || busy) resetGallery();
        busy=false;
        result.hidden=true;validate();refreshButton();
      }
      input.addEventListener("input",invalidate);
      for(const radio of form.querySelectorAll("[name=size]")) radio.addEventListener("change",invalidate);
      function updateSubtotal() {
        shop.querySelector("[data-subtotal]").textContent=new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format(69*Number(form.querySelector("[name=quantity]").value));
      }
      form.addEventListener("change",()=>{result.hidden=true;updateSubtotal();});
      form.addEventListener("submit",event=>{
        event.preventDefault();
        const data=new FormData(form);
        if (orderButton.disabled || !validate() || !form.reportValidity() || !sizes.has(data.get("size")) || !quantities.has(data.get("quantity"))) return;
        if(shop.dataset.liveJacketReady==="yes"){
          const order={size:data.get("size"),quantity:data.get("quantity")};
          if(name()){
            // Buy the preview the customer approved, never an unnamed jacket.
            if(shop.dataset.liveNamesReady!=="yes" || !selectedRender?.id || selectedRender.name!==name() || selectedRender.size!==order.size)return;
            order.preview=selectedRender.id;
          }
          location.href=api+"/shop/team-jacket?"+new URLSearchParams(order);
          return;
        }
        if (!addToCart({product:"team-jacket",size:data.get("size"),name:name(),quantity:Number(data.get("quantity")),preview_id:selectedRender?.id || ""})) return;
        shop.querySelector("[data-order-size]").textContent=data.get("size");
        shop.querySelector("[data-order-quantity]").textContent=data.get("quantity");
        shop.querySelector("[data-order-name]").textContent=name()||"None";
        result.hidden=false;
      });
      shop.querySelector("[data-reset-order]").addEventListener("click",()=>{
        form.reset();invalidate();resetGallery();updateSubtotal();form.querySelector("[name=size]").focus();
      });
      validate();form.inert=false;refreshOrder();connect();
    }
  }
  async function initLiveMerch() {
    const notice=document.querySelector("[data-live-shop-notice]");
    if(!notice || notice.dataset.liveChecked==="yes")return;
    notice.dataset.liveChecked="yes";
    try {
      const r=await fetch("https://steel-crown-printful-preview.onrender.com/api/live-hats/config",
        {cache:"no-store",credentials:"omit",referrerPolicy:"no-referrer"});
      const config=r.ok?await r.json():null;
      // Hats and jackets are sold separately; the store is live if either is.
      const hats=config?.available===true;
      if(!config || !(hats || config.jacket===true) || !notice.isConnected)return;
      notice.hidden=false;
      window.SteelCrownCart?.setLiveReady(hats,true);
      const testNotice=document.querySelector("[data-test-shop-notice]");
      if(testNotice)testNotice.hidden=true;
      const buy=document.querySelector("[data-live-hat-buy]");
      const jacket=document.querySelector('[data-product="team-jacket"]');
      if(notice.closest(".sc-catalog")){
        const jackets=config.named_jacket===true ? "Team jackets, with or without your name," : "Team jackets without a name";
        notice.textContent=!hats ? jackets+" are available to order. Hats are coming soon."
          : config.jacket!==true ? "Black dad hats are available to order. Jackets are coming soon."
          : jackets+" and black dad hats are available to order.";
      }
      if(jacket){
        const submit=jacket.querySelector('button[type="submit"]');
        const result=jacket.querySelector(".sc-shop-test-result");if(result)result.hidden=true;
        const note=jacket.querySelector("[data-order-note]");
        const previewNote=jacket.querySelector("[data-jacket-preview-note]");
        if(config.jacket===true){
          jacket.dataset.liveJacketReady="yes";
          if(config.named_jacket===true)jacket.dataset.liveNamesReady="yes";
          notice.textContent=config.named_jacket===true ? "Available to order, with or without your name on the back." : "Standard jacket available · Personalized lettering is preview-only.";
          if(submit)submit.hidden=false;
          if(note)note.hidden=false;
          if(previewNote)previewNote.hidden=true;
          jacket.querySelector("#sc-shop-last-name")?.dispatchEvent(new Event("input",{bubbles:true}));
        }else{
          if(submit)submit.hidden=true;
          if(note)note.hidden=true;
          if(previewNote)previewNote.hidden=false;
        }
      }
      if(buy && !hats){
        notice.textContent="Hats are coming soon.";
        const form=document.querySelector("[data-hat-test-form]");
        if(form)for(const part of form.querySelectorAll('[type="submit"],.sc-order-note'))part.hidden=true;
      }
      if(buy && hats){
        buy.hidden=false;
        const form=document.querySelector("[data-hat-test-form]");
        if(form){form.reset();form.querySelector("[name=color]:checked")?.dispatchEvent(new Event("change",{bubbles:true}));form.hidden=true;form.inert=true;}
        const live=buy.querySelector("[data-live-hat-form]");
        const status=buy.querySelector("[data-live-cart-status]");
        const qty=live.elements.quantity;
        const refresh=()=>buy.querySelector("[data-live-subtotal]").textContent=new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format(27*Number(qty.value));
        qty.addEventListener("change",()=>{refresh();status.textContent="";});
        live.addEventListener("submit",event=>{
          event.preventDefault();
          try {window.SteelCrownCart.addLive(Number(qty.value));status.textContent="Added to your cart.";}
          catch(e){status.textContent=e.message || "Unable to add this hat. Refresh and try again.";}
        });
        refresh();
      }
    }catch(_){/* Keep test-only storefront if availability cannot be verified. */}
  }
  function initAll(){initShop();initLiveMerch();}
  if (document.readyState==="loading") document.addEventListener("DOMContentLoaded",initAll,{once:true});
  else initAll();
  if (typeof document$!=="undefined" && typeof document$.subscribe==="function") document$.subscribe(initAll);
})();
