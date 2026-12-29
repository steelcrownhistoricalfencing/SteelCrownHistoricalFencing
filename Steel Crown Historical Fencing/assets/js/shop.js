/* Product pages: photos, jacket previews and ordering. Needs cart.js. */
(() => {
  "use strict";
  const api="https://shop.steelcrownhistoricalfencing.com";
  const validName=/^\p{L}[\p{L}\p{M} .’'\-]*$/u;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const {money,onSale}=window.SteelCrownCart;

  function initGallery(shop) {
    const gallery=shop.querySelector(".sc-shop-gallery-options"), photo=shop.querySelector("[data-main-photo]"), dialog=shop.querySelector("[data-photo-dialog]");
    function select(button) {
      for (const b of gallery.querySelectorAll("button")) b.setAttribute("aria-pressed",String(b===button));
      photo.src=button.dataset.photo;
      photo.alt=button.getAttribute("aria-label") || "Product photo";
    }
    gallery.addEventListener("click",event=>{ const button=event.target.closest("button[data-photo]"); if (button) select(button); });
    shop.querySelector("[data-photo-zoom]").addEventListener("click",()=>{
      const zoom=dialog.querySelector("[data-zoom-photo]");
      zoom.src=photo.currentSrc || photo.src; zoom.alt=photo.alt;
      dialog.querySelector("[data-zoom-caption]").textContent=photo.alt;
      dialog.showModal();
    });
    dialog.querySelector("[data-close-zoom]").addEventListener("click",()=>dialog.close());
    dialog.addEventListener("click",event=>{ if (event.target===dialog) dialog.close(); });
    return {gallery,photo,select};
  }

  function initHat(shop) {
    const form=shop.querySelector("form"), quantity=form.elements.quantity, status=shop.querySelector("[data-order-status]");
    const total=()=>{ shop.querySelector("[data-subtotal]").textContent=money(shop.dataset.priceCents*quantity.value); };
    quantity.addEventListener("change",()=>{ total(); status.textContent=""; });
    form.addEventListener("submit",event=>{
      event.preventDefault();
      try { window.SteelCrownCart.add(Number(quantity.value)); status.textContent="Added to your cart."; shop.querySelector("[data-view-cart]").hidden=false; }
      catch (e) { status.textContent=e.message; }
    });
    total();
    onSale().then(sale=>{ for (const part of shop.querySelectorAll("[data-buying]")) part.hidden=!sale.hats; showNotice(shop,sale.hats,"Hats are coming soon."); });
  }

  function showNotice(shop,open,text) {
    const notice=shop.querySelector("[data-shop-notice]");
    notice.hidden=open; notice.textContent=text;
  }

  function initJacket(shop,{gallery,photo,select}) {
    const form=shop.querySelector("form"), input=form.querySelector("#sc-shop-last-name"), find=s=>shop.querySelector(s);
    const render=find("[data-generate-preview]"), status=find("[data-render-status]"), progress=find("[data-render-progress]"),
      caption=find("[data-gallery-caption]"), order=find("[data-order-button]"), note=find("[data-order-note]");
    const originalGallery=gallery.innerHTML, originalCaption=caption.textContent;
    let sale={}, connected=false, sizes=[], busy=false, revision=0, preview=null;
    const name=()=>input.value.normalize("NFC").trim().replace(/\s+/g," ").toLocaleUpperCase("en-US");
    const size=()=>form.querySelector("[name=size]:checked")?.value || "";
    const letters=()=>Array.from(name()).length;
    const valid=()=>!name() || (letters()<=18 && validName.test(name()));
    const matches=()=>preview && preview.size===size() && preview.name===name();

    function refresh(message) {
      input.setCustomValidity(valid() ? "" : "Use up to 18 letters, spaces, hyphens, periods or apostrophes.");
      find("[data-name-count]").textContent=letters()+"/18";
      find("[data-subtotal]").textContent=money(shop.dataset.priceCents*form.elements.quantity.value);
      progress.hidden=!busy;
      render.textContent=name() ? "See your name on the jacket" : "Preview without a name";
      render.disabled=busy || !connected || !size() || !valid() || (!!name() && !sizes.includes(size()));
      order.disabled=busy || !size() || !valid() || (!!name() && !(sale.names && matches()));
      order.textContent=name() ? "Order with this name" : "Order without a name";
      note.textContent=!size() ? "Choose your size to continue."
        : !name() ? "Shipping and sales tax are added before you pay."
        : !sale.names ? "Names aren't available to order yet. Clear the name to order a plain jacket."
        : !matches() ? "Preview your name above before you order."
        : "Check the spelling. Jackets with a name can't be returned.";
      if (message!==undefined) status.textContent=message;
      else if (!busy && !matches()) status.textContent=!connected ? "Previews aren't available right now. Refresh the page to try again."
        : !valid() ? "Use up to 18 letters, spaces, hyphens, periods or apostrophes."
        : !size() ? "Choose a size to see your preview."
        : "Previews usually take under a minute.";
    }
    async function request(path,options={}) {
      const response=await fetch(api+path,{...options,credentials:"omit",cache:"no-store"});
      const data=await response.json();
      if (!response.ok) throw new Error(data.error || "The preview couldn't be made. Please try again.");
      return data;
    }
    function showPhotos(images,named) {
      const usable=images.filter(i=>typeof i.url==="string" && i.url.startsWith("https://"));
      if (!usable.length) throw new Error("The preview couldn't be made. Please try again.");
      gallery.replaceChildren(...usable.map(image=>{
        const button=document.createElement("button"), thumb=document.createElement("img"), label=document.createElement("span");
        button.type="button"; button.dataset.photo=image.url; button.setAttribute("aria-label",image.label || "Jacket"); button.setAttribute("aria-pressed","false");
        thumb.src=image.url; thumb.alt=""; thumb.loading="lazy"; thumb.referrerPolicy="no-referrer"; label.textContent=image.label || "Jacket";
        button.append(thumb,label);
        return button;
      }));
      const views=Array.from(gallery.children), label=b=>b.getAttribute("aria-label");
      select((named && (views.find(b=>/men/i.test(label(b)) && /back/i.test(label(b))) || views.find(b=>/back/i.test(label(b))))) || views[0]);
      caption.textContent="Digital preview. Printed colors and placement can vary slightly.";
    }
    render.addEventListener("click",async()=>{
      if (render.disabled || !form.reportValidity()) return;
      const chosen={size:size(),name:name()}, mine=++revision, current=()=>shop.isConnected && mine===revision;
      let message;
      busy=true; preview=null; refresh("Starting your preview…");
      try {
        let job=await request("/api/previews",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(chosen)});
        // Waiting in line has no fixed limit; rendering itself does.
        for (let rendering=0; job.status==="pending" && rendering<25;) {
          if (!current()) return;
          if (job.phase==="waiting") {
            const place=Number(job.place_in_line)||1, minutes=Math.ceil(place/2);
            status.textContent=place>1 ? "You're number "+place+" in line, about "+minutes+(minutes===1 ? " minute" : " minutes")+". Please keep this page open."
              : "You're next. Please keep this page open…";
          } else { rendering++; status.textContent="Creating your photos. This usually takes under a minute…"; }
          await wait(Math.max(12000,Number(job.poll_after_seconds||12)*1000));
          if (!current()) return;
          job=await request("/api/previews/"+encodeURIComponent(job.id));
        }
        if (!current()) return;
        if (job.status!=="completed") throw new Error("Your preview isn't ready. Please try again.");
        showPhotos(job.images,!!chosen.name);
        preview={...chosen,id:job.id};
        message=chosen.name ? "Your preview is ready. Check the spelling." : "Your preview is ready.";
        if (window.innerWidth<=760) photo.scrollIntoView({block:"center",behavior:"smooth"});
      } catch (e) { message=e.message || "The preview couldn't be made. Please try again."; }
      finally { if (current()) { busy=false; refresh(message); } }
    });
    function changed() {
      revision++;
      if (preview || busy) { gallery.innerHTML=originalGallery; select(gallery.querySelector("button")); caption.textContent=originalCaption; }
      preview=null; busy=false; refresh();
    }
    input.addEventListener("input",changed);
    for (const radio of form.querySelectorAll("[name=size]")) radio.addEventListener("change",changed);
    form.elements.quantity.addEventListener("change",()=>refresh(status.textContent));
    form.addEventListener("submit",event=>{
      event.preventDefault();
      if (order.disabled || !sale.jackets || !form.reportValidity()) return;
      const query={size:size(),quantity:form.elements.quantity.value};
      // Buy exactly the preview the customer approved, never an unnamed jacket.
      if (name()) query.preview=preview.id;
      location.href=api+"/shop/team-jacket?"+new URLSearchParams(query);
    });
    shop.querySelector("[data-size-guide-link]").addEventListener("click",()=>{ document.getElementById("jacket-size-guide").open=true; });
    form.inert=false; status.textContent="Getting previews ready…";
    onSale().then(result=>{
      sale=result;
      for (const part of shop.querySelectorAll("[data-buying]")) part.hidden=!sale.jackets;
      showNotice(shop,sale.jackets,"Jackets are coming soon. You can try your name on one now.");
      refresh(status.textContent);
    });
    request("/api/config").then(c=>{ connected=c.connected===true; sizes=Array.isArray(c.personalized_sizes) ? c.personalized_sizes : []; }).catch(()=>{}).then(()=>refresh());
  }

  function init() {
    for (const shop of document.querySelectorAll("[data-sc-shop]:not([data-initialized])")) {
      shop.dataset.initialized="true";
      const photos=initGallery(shop);
      if (shop.dataset.product==="team-jacket") initJacket(shop,photos); else initHat(shop);
    }
    const catalog=document.querySelector(".sc-catalog");
    if (catalog) onSale().then(sale=>showNotice(catalog,sale.hats && sale.jackets,
      sale.hats ? "Hats are available now. Jackets are coming soon." : sale.jackets ? "Jackets are available now. Hats are coming soon."
        : "Our store is opening soon. Have a look around."));
  }
  if (typeof document$!=="undefined" && typeof document$.subscribe==="function") document$.subscribe(init);
  else if (document.readyState==="loading") document.addEventListener("DOMContentLoaded",init,{once:true});
  else init();
})();
