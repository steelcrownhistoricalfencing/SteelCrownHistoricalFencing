/* Tab-scoped carts. Live black hats are isolated from sandbox previews. */
(() => {
  "use strict";
  const api="https://steel-crown-printful-preview.onrender.com";
  const prices={"team-jacket":6900,"dad-hat":2700};
  const titles={"team-jacket":"Team Jacket","dad-hat":"Dad Hat"};
  const base="/shop/";
  // The checkout document has its own CSP. Never load it as an instant
  // navigation fragment; require full navigation in either direction.
  window.addEventListener("click",event=>{
    const anchor=event.target.closest?.("a[href]");
    if(!anchor||event.defaultPrevented||event.button!==0||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey||anchor.target||anchor.hasAttribute("download"))return;
    const target=new URL(anchor.href,location.href);
    if(target.origin!==location.origin)return;
    const checkout=/^\/shop\/checkout\/?$/;
    if(checkout.test(target.pathname)||checkout.test(location.pathname)){
      if(target.pathname===location.pathname&&target.search===location.search&&target.hash)return;
      event.preventDefault();event.stopImmediatePropagation();location.assign(target.href);
    }
  },true);
  const cartKey="sc_cart_v1", attemptKey="sc_attempt_v1", liveKey="sc_live_cart_v1";
  let liveReady=false, storeOpen=false, availabilityPromise;
  function readLive(){
    try {const n=Number(sessionStorage.getItem(liveKey)||0);return Number.isInteger(n)&&n>=0&&n<=5?n:0;}
    catch(_){return 0;}
  }
  function writeLive(n){
    if(!Number.isInteger(n)||n<0||n>5)throw Error("Maximum 5 black hats per order. Review your cart.");
    try{sessionStorage.setItem(liveKey,String(n));}catch(_){throw Error("Your browser blocked the cart. Enable session storage to continue.");}
    updateCount();
  }
  function addLive(n){if(!liveReady||!Number.isInteger(n)||n<1)throw Error("Live checkout is unavailable. Refresh and try again.");writeLive(readLive()+n);}
  // Jackets are bought from their own page; the live cart holds hats only.
  function setLiveReady(hats,open){liveReady=hats===true;storeOpen=liveReady||open===true;updateCount();}
  function checkLiveAvailability(){
    if(!availabilityPromise)availabilityPromise=fetch(api+"/api/live-hats/config",{cache:"no-store",credentials:"omit",referrerPolicy:"no-referrer"})
      .then(r=>r.ok?r.json():null).then(cfg=>{setLiveReady(cfg?.available===true,cfg?.jacket===true);return liveReady;})
      .catch(()=>false).finally(()=>{availabilityPromise=null;});
    return availabilityPromise;
  }
  const money=cents=>new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format(cents/100);
  const total=items=>items.reduce((sum,line)=>sum+prices[line.product]*line.quantity,0);
  const count=items=>items.reduce((sum,line)=>sum+line.quantity,0);
  const identity=item=>JSON.stringify([item.product,item.size||"",item.name||"",item.color||""]);
  const valid=item=>item && Number.isInteger(item.quantity) && item.quantity>=1 && item.quantity<=5 &&
    (item.product==="dad-hat" && ["Black","Dark Grey"].includes(item.color) ||
     item.product==="team-jacket" && ["XS","S","M","L","XL","2XL","3XL"].includes(item.size) &&
     typeof item.name==="string" && Array.from(item.name).length<=18 && (item.name==="" || /^\p{L}[\p{L}\p{M} .’'\-]*$/u.test(item.name)) &&
     typeof item.preview_id==="string" && (!item.preview_id || /^[A-Za-z0-9_-]{32}$/.test(item.preview_id)) && (!item.name || item.preview_id));
  function read() {
    try {
      const items=JSON.parse(sessionStorage.getItem(cartKey)||"[]");
      return Array.isArray(items) && items.length<=10 && items.every(valid) && count(items)<=20 ? items : [];
    } catch (_) { return []; }
  }
  function updateCount() {
    for (const badge of document.querySelectorAll("[data-cart-count]")) badge.textContent=String(storeOpen||readLive()>0?readLive():count(read()));
  }
  function write(items, preserveAttempt=false) {
    try { sessionStorage.setItem(cartKey,JSON.stringify(items)); if(!preserveAttempt)sessionStorage.removeItem(attemptKey); }
    catch (_) { throw new Error("Your browser blocked the test cart. Enable session storage to continue."); }
    updateCount();
  }
  function add(item) {
    if (!valid(item)) throw new Error("Select valid product options and generate the named preview first.");
    const items=read(), existing=items.find(line=>identity(line)===identity(item));
    if (existing) {
      if (existing.quantity+item.quantity>5) throw new Error("Maximum 5 of each configuration. Review your cart to change quantity.");
      existing.quantity+=item.quantity;
      if (item.preview_id) existing.preview_id=item.preview_id;
    } else {
      if (items.length>=10) throw new Error("The test cart supports up to 10 different configurations.");
      items.push(item);
    }
    if (count(items)>20) throw new Error("The test cart supports up to 20 items.");
    write(items);
  }
  window.SteelCrownCart={add,addLive,setLiveReady};
  async function request(path,body) {
    const opts={cache:"no-store",credentials:"omit",referrerPolicy:"no-referrer"};
    if (body!==undefined) Object.assign(opts,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const response=await fetch(api+path,opts);
    const data=await response.json();
    if (!response.ok) throw new Error(data.error || "Test checkout is temporarily unavailable.");
    return data;
  }
  const element=(tag,klass,text)=>{
    const node=document.createElement(tag); if(klass) node.className=klass;
    if(text!==undefined) node.textContent=text; return node;
  };
  function specification(item) {
    return item.product==="dad-hat" ? item.color+" · Adjustable" :
      "Black · "+item.size+" · "+(item.name ? "Name: "+item.name : "No name");
  }
  function imageFor(item) {
    return item.product==="team-jacket" ? "team-jacket-front-hd.webp" :
      item.color==="Black" ? "dad-hat-black-left-front.webp" : "dad-hat-dark-grey-left-front.webp";
  }
  function linkTo(item) {
    const a=element("a",null,titles[item.product]);a.href=base+item.product+"/";return a;
  }
  function initLiveCart(root,available){
    const list=root.querySelector("[data-cart-items]"),next=root.querySelector("[data-cart-next]"),status=root.querySelector("[data-quote-status]");
    root.querySelector("[data-cart-test-notice]").hidden=true;
    root.querySelector("[data-cart-live-notice]").hidden=false;
    root.querySelector("[data-test-cart-shipping-note]").hidden=true;
    root.querySelector("[data-live-cart-shipping-note]").hidden=false;
    root.querySelector("[data-shipping-form]").hidden=true;
    function render(){
      const qty=readLive();list.replaceChildren();next.hidden=true;
      root.querySelector("[data-cart-description]").textContent=qty+" "+(qty===1?"item":"items");
      root.querySelector("[data-cart-total]").textContent=money(qty*prices["dad-hat"]);
      status.textContent="";
      if(!qty){
        const empty=element("div","sc-cart-empty");
        empty.append(element("h2",null,"Your cart is empty"),element("p",null,available?"Add a black Steel Crown dad hat to get started.":"Jackets are ordered from their own page."));
        const a=element("a","sc-checkout-action",available?"Shop hats":"Shop jackets");a.href=base+(available?"dad-hat/":"team-jacket/");empty.append(a);list.append(empty);return;
      }
      const row=element("article","sc-cart-row"),photo=element("img","sc-cart-thumb");
      photo.src="/assets/shop/dad-hat-black-left-front.webp";photo.alt="Black Steel Crown dad hat";photo.width=140;photo.height=140;
      const info=element("div","sc-cart-info"),heading=element("h2");heading.append(linkTo({product:"dad-hat"}));
      info.append(heading,element("p","sc-cart-spec","Black · Adjustable"),element("p","sc-cart-unit",money(prices["dad-hat"])+" each"));
      const controls=element("div","sc-cart-controls"),label=element("label","sc-cart-qty-label","Qty ");
      const select=element("select","sc-cart-qty");select.setAttribute("aria-label","Quantity of black hats");
      for(let n=1;n<=5;n++){const opt=element("option",null,String(n));opt.value=String(n);opt.selected=n===qty;select.append(opt);}
      select.addEventListener("change",()=>{try{writeLive(Number(select.value));render();}catch(e){select.value=String(qty);status.textContent=e.message;}});
      const remove=element("button","sc-cart-remove","Remove");remove.type="button";remove.setAttribute("aria-label","Remove black hats");
      remove.addEventListener("click",()=>{try{writeLive(0);render();}catch(e){status.textContent=e.message;}});
      label.append(select);controls.append(label,remove);info.append(controls);
      row.append(photo,info,element("strong","sc-cart-line-total",money(qty*prices["dad-hat"])));list.append(row);
      next.textContent="Continue to checkout";
      next.href=api+"/shop/black-hat?quantity="+qty;
      next.hidden=!available;
      if(!available)status.textContent="Live checkout is temporarily unavailable. Your cart is saved in this tab.";
    }
    render();
  }
  async function initCart(root) {
    const available=await checkLiveAvailability();
    if(!root.isConnected)return;
    if(storeOpen||readLive()>0){initLiveCart(root,available);return;}
    let revision=0;
    const list=root.querySelector("[data-cart-items]"), next=root.querySelector("[data-cart-next]"),
      status=root.querySelector("[data-quote-status]");
    const shipping=root.querySelector("[data-shipping-form]"),
      shippingStatus=root.querySelector("[data-shipping-status]"),
      shippingRates=root.querySelector("[data-shipping-rates]"),
      shippingSubmit=root.querySelector("[data-shipping-submit]");
    let shippingRevision=0;
    const states="AL:Alabama|AK:Alaska|AZ:Arizona|AR:Arkansas|CA:California|CO:Colorado|CT:Connecticut|DE:Delaware|DC:District of Columbia|FL:Florida|GA:Georgia|HI:Hawaii|ID:Idaho|IL:Illinois|IN:Indiana|IA:Iowa|KS:Kansas|KY:Kentucky|LA:Louisiana|ME:Maine|MD:Maryland|MA:Massachusetts|MI:Michigan|MN:Minnesota|MS:Mississippi|MO:Missouri|MT:Montana|NE:Nebraska|NV:Nevada|NH:New Hampshire|NJ:New Jersey|NM:New Mexico|NY:New York|NC:North Carolina|ND:North Dakota|OH:Ohio|OK:Oklahoma|OR:Oregon|PA:Pennsylvania|RI:Rhode Island|SC:South Carolina|SD:South Dakota|TN:Tennessee|TX:Texas|UT:Utah|VT:Vermont|VA:Virginia|WA:Washington|WV:West Virginia|WI:Wisconsin|WY:Wyoming";
    if(shipping) for(const entry of states.split("|")){
      const [value,name]=entry.split(":");const option=element("option",null,name);
      option.value=value;shipping.elements.state_code.append(option);
    }
    function resetShipping(){
      ++shippingRevision;if(!shipping)return;shippingRates.replaceChildren();shippingStatus.textContent="";
      shippingSubmit.disabled=false;
    }
    shipping?.addEventListener("input",resetShipping);
    shipping?.addEventListener("submit",async event=>{
      event.preventDefault();resetShipping();
      const version=shippingRevision, items=read();
      if(!items.length)return;
      shippingSubmit.disabled=true;shippingStatus.textContent="Getting Printful shipping rates…";
      try {
        const destination={state_code:shipping.elements.state_code.value,
          zip:shipping.elements.zip.value.trim(),city:shipping.elements.city.value.trim()};
        const quote=await request("/api/shipping/quote",{items,destination});
        if(!root.isConnected||version!==shippingRevision)return;
        if(!quote.estimate_only||quote.currency!=="usd"||quote.merchandise_total!==total(items)||!Array.isArray(quote.rates)||!quote.rates.length)throw Error("Invalid shipping estimate.");
        for(const rate of quote.rates){
          const row=element("div","sc-shipping-option");
          const heading=element("div","sc-cart-summary-row");heading.append(element("span",null,rate.name),element("strong",null,money(rate.amount)));
          row.append(heading);
          if(Number.isInteger(rate.min_delivery_days)&&Number.isInteger(rate.max_delivery_days))
            row.append(element("p","sc-cart-note","Estimated delivery: "+rate.min_delivery_days+"–"+rate.max_delivery_days+" days"));
          row.append(element("p","sc-cart-note","Estimated total before tax: "+money(rate.estimated_total)));shippingRates.append(row);
        }
        shippingStatus.textContent="Current Printful estimate. Final shipping depends on the full delivery address.";
      }catch(e){if(root.isConnected&&version===shippingRevision)shippingStatus.textContent="Shipping estimate unavailable. "+e.message;}
      finally{if(root.isConnected&&version===shippingRevision)shippingSubmit.disabled=false;}
    });
    async function render() {
      const items=read(), version=++revision;
      resetShipping();if(shipping)shipping.hidden=true;
      list.replaceChildren();next.hidden=true;
      root.querySelector("[data-cart-description]").textContent=count(items)+" "+(count(items)===1?"item":"items");
      root.querySelector("[data-cart-total]").textContent=money(total(items));
      status.textContent="";
      if(!items.length) {
        const empty=element("div","sc-cart-empty");empty.append(element("h2",null,"Your cart is empty"),element("p",null,"Choose a jacket or hat to start your test order."));
        const a=element("a","sc-checkout-action","Explore apparel");a.href=base;empty.append(a);list.append(empty);return;
      }
      for (const [index,item] of items.entries()) {
        const row=element("article","sc-cart-row");
        const photo=element("img","sc-cart-thumb");photo.src="/assets/shop/"+imageFor(item);photo.alt=titles[item.product];photo.width=140;photo.height=140;
        const info=element("div","sc-cart-info");const heading=element("h2");heading.append(linkTo(item));
        info.append(heading,element("p","sc-cart-spec",specification(item)),element("p","sc-cart-unit",money(prices[item.product])+" each"));
        const controls=element("div","sc-cart-controls");
        const label=element("label","sc-cart-qty-label","Qty ");
        const qty=element("select","sc-cart-qty");qty.setAttribute("aria-label","Quantity of "+titles[item.product]+", "+specification(item));
        for(let n=1;n<=5;n++){const opt=element("option",null,String(n));opt.value=String(n);opt.selected=n===item.quantity;qty.append(opt);}
        qty.addEventListener("change",()=>{
          const updated=read();updated[index].quantity=Number(qty.value);
          if(count(updated)>20){qty.value=String(item.quantity);status.textContent="Maximum 20 items in a test cart.";return;}
          try {write(updated);render();}catch(e){status.textContent=e.message;qty.value=String(item.quantity);}
        });
        label.append(qty);
        const remove=element("button","sc-cart-remove","Remove");remove.type="button";
        remove.setAttribute("aria-label","Remove "+titles[item.product]+", "+specification(item));
        remove.addEventListener("click",()=>{try{const updated=read();updated.splice(index,1);write(updated);render();}catch(e){status.textContent=e.message;}});
        controls.append(label,remove);info.append(controls);
        row.append(photo,info,element("strong","sc-cart-line-total",money(item.quantity*prices[item.product])));list.append(row);
      }
      status.textContent="Checking merchandise prices…";
      try {
        const quote=await request("/api/cart/quote",{items});
        if(!root.isConnected||version!==revision)return;
        root.querySelector("[data-cart-total]").textContent=money(quote.total);
        status.textContent="Merchandise prices verified.";
        next.hidden=false;if(shipping)shipping.hidden=false;
      } catch(e) {
        if(root.isConnected&&version===revision) status.textContent="Unable to verify the cart. "+e.message+" Refresh to retry.";
      }
    }
    render();
  }
  function randomHex(bytes) { return Array.from(crypto.getRandomValues(new Uint8Array(bytes)),b=>b.toString(16).padStart(2,"0")).join(""); }
  function getAttempt(items) {
    const fingerprint=JSON.stringify(items);
    let prior;
    try {prior=JSON.parse(sessionStorage.getItem(attemptKey)||"null");}catch(_){}
    if(prior && prior.fingerprint===fingerprint && /^[a-f0-9]{64}$/.test(prior.access_token) && /^[a-f0-9]{32}$/.test(prior.attempt))return prior;
    const attempt={fingerprint,access_token:randomHex(32),attempt:randomHex(16)};
    sessionStorage.setItem(attemptKey,JSON.stringify(attempt));return attempt;
  }
  let stripeLoad;
  function loadStripe() {
    if(!stripeLoad) stripeLoad=new Promise((resolve,reject)=>{
      const script=document.createElement("script");script.src="https://js.stripe.com/endive/stripe.js";script.async=true;
      script.onload=()=>typeof window.Stripe==="function"?resolve():reject(new Error("Stripe could not load."));
      script.onerror=()=>reject(new Error("Stripe could not load. Try refreshing this page."));
      document.head.append(script);
    }).catch(e=>{stripeLoad=null;throw e;});
    return stripeLoad;
  }
  let currentEmbedded=null;
  function clearEmbedded() {
    if(currentEmbedded){try{currentEmbedded.destroy();}catch(_){}currentEmbedded=null;}
  }
  async function mountShippingForm(stripe, root, items, attempt, status) {
    const session=await request("/api/checkout/shipping-session",{
      items,access_token:attempt.access_token,attempt:attempt.attempt});
    if(!/^cs_test_[A-Za-z0-9]+$/.test(session.session_id||"")||
       !session.client_secret?.startsWith(session.session_id+"_secret_"))
      throw new Error("Unexpected test session.");
    const sdk=await stripe.initCheckoutFormSdk({clientSecret:session.client_secret,
      appearance:{theme:document.body.getAttribute("data-md-color-scheme")==="slate"?"night":"stripe"}});
    // StripeCheckoutFormOptions.expressCheckout is a top-level option,
    // separate from features. Disable express wallets for address-dependent rates.
    const form=sdk.createForm({
      features:{amountSummary:{expanded:"always"}},
      expressCheckout:{paymentMethods:{amazonPay:"never",applePay:"never",googlePay:"never",klarna:"never",link:"never",paypal:"never"}}
    });
    if(!root.isConnected){form.destroy();return;}
    clearEmbedded();currentEmbedded=form;
    form.mount("#sc-stripe-checkout");
    const result=await sdk.loadActions();
    if(result.type!=="success") {clearEmbedded();throw new Error("Could not initialize Stripe shipping checkout.");}
    const actions=result.actions;
    let latest=null, quotedKey=null, pending=false, attemptedKey=null, confirming=false;
    const keyFor=address=>JSON.stringify(["country","state","postal_code","city","line1","line2"]
      .map(k=>String(address[k]||"").normalize("NFC").trim().replace(/\s+/g," ").toLowerCase()));
    async function update(){
      if(pending||confirming||!latest||latest.key===attemptedKey||!root.isConnected)return;
      const current=latest;pending=true;quotedKey=null;attemptedKey=current.key;
      status.textContent="Calculating actual Printful shipping…";
      try{
        let quote;
        const refreshed=await actions.runServerUpdate(async()=>{
          quote=await request("/api/checkout/shipping-update",{session_id:session.session_id,
            access_token:attempt.access_token,shipping_details:{address:current.address}});
          return quote;
        });
        if(refreshed.type!=="success"||!quote||quote.mode!=="test_only"||
          !Number.isInteger(quote.shipping_amount)||quote.shipping_amount<0||
          quote.total!==total(items)+quote.shipping_amount)
          throw new Error("The shipping rate could not be confirmed.");
        if(latest?.key===current.key){
          quotedKey=current.key;
          status.textContent="Shipping: "+money(quote.shipping_amount)+" · Test total: "+money(quote.total)+". No real charges.";
        }
      }catch(_){
        if(latest?.key===current.key)
          status.textContent="Shipping is unavailable. Edit your address or return to the cart and restart checkout. Payment is blocked.";
      }finally{
        pending=false;
        if(latest&&latest.key!==current.key)update();
      }
    }
    form.on("change",event=>{
      const address=event.value?.shippingAddress?.address;
      if(!event.status?.shippingAddress?.complete||!address){
        if(latest){latest=null;quotedKey=null;attemptedKey=null;
          status.textContent="Enter a complete US shipping address to calculate shipping.";}
        return;
      }
      const key=keyFor(address);
      if(latest?.key!==key){latest={key,address:{...address}};quotedKey=null;attemptedKey=null;}
      update();
    });
    form.on("confirm",async event=>{
      if(confirming)return;
      if(pending||!latest||quotedKey!==latest.key){
        status.textContent="Payment blocked until shipping is confirmed. If the form cannot continue, return to cart and restart.";
        return;
      }
      confirming=true;
      try{
        const confirmed=await actions.confirm({formConfirmEvent:event});
        if(confirmed.type==="error")status.textContent="Test payment was not confirmed. Review Stripe's message and try again.";
      }catch(_){status.textContent="Test payment could not be confirmed. No shipment will be created.";}
      finally{confirming=false;}
    });
    if(!root.isConnected){clearEmbedded();return;}
    status.textContent="Enter a fictional US shipping address. Shipping is calculated before test payment.";
  }
  async function initCheckout(root) {
    const items=read(), review=root.querySelector("[data-checkout-review]"),
      status=root.querySelector("[data-checkout-status]"), start=root.querySelector("[data-start-checkout]");
    const sid=new URLSearchParams(location.search).get("session_id");
    if(sid) {
      review.hidden=true;
      status.textContent="Verifying your test payment with Stripe…";
      let attempt;
      try {attempt=JSON.parse(sessionStorage.getItem(attemptKey)||"null");}catch(_){}
      if(!attempt || !/^cs_test_[A-Za-z0-9]{10,200}$/.test(sid)) {
        status.textContent="This test checkout is not available in this tab. No order will be created.";return;
      }
      try {
        for(let i=0;i<4;i++){
          const result=await request("/api/checkout/status",{session_id:sid,access_token:attempt.access_token});
          if(!root.isConnected)return;
          if(result.paid && result.recorded) {
            status.textContent="Test payment confirmed: "+money(result.total)+". No real money was charged and no order or shipment was created.";
            if(attempt.fingerprint===JSON.stringify(read()))write([],true);
            // Keep the access token for refreshing the confirmed test result.
            return;
          }
          if(!result.paid){
            if(result.status==="complete"){
              status.textContent="Test payment was submitted but is not confirmed paid. No order or shipment has been created.";
            }else{
              status.textContent=result.status==="expired"?"This test checkout expired. Return to the cart to start again.":"Test payment is not complete. Return to your cart to continue.";
            }return;}
          status.textContent="Stripe reports a successful test payment. Waiting for the signed webhook confirmation…";
          await new Promise(resolve=>setTimeout(resolve,2000));
        }
        status.textContent="Stripe reports a successful test payment; webhook confirmation is still pending. No order or shipment was created. Refresh to check again.";
      }catch(e){status.textContent=e.message+" No order or shipment was created.";}
      return;
    }
    if(!items.length){review.hidden=true;status.textContent="Your cart is empty. Add a product to start a test checkout.";return;}
    for(const item of items){
      const line=element("div","sc-cart-summary-row");line.append(element("span",null,item.quantity+" × "+titles[item.product]+" · "+specification(item)),
        element("strong",null,money(item.quantity*prices[item.product])));root.querySelector("[data-checkout-lines]").append(line);
    }
    root.querySelector("[data-checkout-total]").textContent=money(total(items));
    let config;
    try {
      const quote=await request("/api/cart/quote",{items});
      config=await request("/api/checkout/config");
      if(!root.isConnected)return;
      root.querySelector("[data-checkout-total]").textContent=money(quote.total);
      if(config.mode!=="test_only"||!config.connected||!/^pk_test_/.test(config.publishable_key||"")){
        status.textContent="Stripe test checkout is awaiting account setup. You can still build and edit your cart. No payments are enabled.";return;
      }
      if(config.shipping_form===true)
        root.querySelector("[data-checkout-note]").textContent="Enter a complete fictional US delivery address in Stripe to calculate the actual Printful shipping rate. Sales tax is excluded in this sandbox.";
      status.textContent="Stripe test mode is available. Use only a Stripe test card and fictional details.";
      start.disabled=false;
    }catch(e){status.textContent="Unable to verify test checkout. "+e.message;return;}
    start.addEventListener("click",async()=>{
      start.disabled=true;status.textContent="Opening Stripe's secure test form…";
      try{
        const attempt=getAttempt(items);
        await loadStripe();
        if(!root.isConnected)return;
        const stripe=window.Stripe(config.publishable_key);
        if(config.shipping_form===true){
          await mountShippingForm(stripe,root,items,attempt,status);
          start.hidden=true;return;
        }
        const checkout=await stripe.createEmbeddedCheckoutPage({fetchClientSecret:async()=>{
          const result=await request("/api/checkout/session",{items,access_token:attempt.access_token,attempt:attempt.attempt});
          if(!/^cs_test_/.test(result.session_id||"")||typeof result.client_secret!=="string")throw new Error("Unexpected test session.");
          return result.client_secret;
        }});
        if(!root.isConnected){checkout.destroy();return;}
        clearEmbedded();currentEmbedded=checkout;
        checkout.mount("#sc-stripe-checkout");
        start.hidden=true;status.textContent="Secure Stripe test form · No real charges.";
      }catch(e){if(root.isConnected){status.textContent=e.message||"Could not start test checkout.";start.disabled=false;}}
    });
  }
  function init() {
    if(new URLSearchParams(location.search).get("clear_live_cart")==="1"){
      try{writeLive(0);const url=new URL(location.href);url.searchParams.delete("clear_live_cart");history.replaceState(history.state,"",url);}catch(_){}
    }
    updateCount();
    const checkout=document.querySelector("[data-sc-checkout]");
    if(!checkout)clearEmbedded();
    for(const root of document.querySelectorAll("[data-sc-cart],[data-sc-checkout]")) {
      if(root.dataset.initialized)continue;
      root.dataset.initialized="true";
      if(root.hasAttribute("data-sc-cart"))initCart(root);else {clearEmbedded();initCheckout(root);}
    }
  }
  if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",init,{once:true});else init();
  if(typeof document$!=="undefined"&&typeof document$.subscribe==="function")document$.subscribe(init);
})();
