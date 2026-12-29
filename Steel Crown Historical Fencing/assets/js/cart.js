/* Hat cart, kept in this browser tab. Jackets are ordered from their own page. */
(() => {
  "use strict";
  const api="https://shop.steelcrownhistoricalfencing.com", key="sc_live_cart_v1", hatPrice=2700, max=5;
  const money=cents=>new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format(cents/100);

  // What is on sale right now. Anything unverified counts as closed.
  let pending;
  function onSale() {
    if (!pending) pending=fetch(api+"/api/live-hats/config",{cache:"no-store",credentials:"omit",referrerPolicy:"no-referrer"})
      .then(r=>r.ok?r.json():null).catch(()=>null)
      .then(c=>({hats:c?.available===true,jackets:c?.jacket===true,names:c?.jacket===true && c?.named_jacket===true}))
      .finally(()=>setTimeout(()=>{pending=null;},30000));
    return pending;
  }
  function read() {
    try { const n=Number(sessionStorage.getItem(key)||0); return Number.isInteger(n) && n>=0 && n<=max ? n : 0; }
    catch (_) { return 0; }
  }
  function write(n) {
    if (!Number.isInteger(n) || n<0 || n>max) throw new Error("You can order up to "+max+" hats at a time.");
    try { sessionStorage.setItem(key,String(n)); }
    catch (_) { throw new Error("Your browser blocked the cart. Allow site storage and try again."); }
    showCount();
  }
  function showCount() {
    for (const badge of document.querySelectorAll("[data-cart-count]")) badge.textContent=String(read());
  }
  window.SteelCrownCart={add:n=>write(read()+n),onSale,money};

  function element(tag,className,text) {
    const node=document.createElement(tag);
    if (className) node.className=className;
    if (text!==undefined) node.textContent=text;
    return node;
  }
  async function initCart(root) {
    const sale=await onSale();
    if (!root.isConnected) return;
    const list=root.querySelector("[data-cart-items]"), summary=root.querySelector("[data-cart-summary]"),
      next=root.querySelector("[data-cart-next]"), status=root.querySelector("[data-cart-status]");
    function render() {
      const quantity=read();
      list.replaceChildren(); status.textContent="";
      root.querySelector("[data-cart-description]").textContent=quantity===1 ? "1 item" : quantity+" items";
      root.querySelector("[data-cart-total]").textContent=money(quantity*hatPrice);
      summary.hidden=!quantity;
      if (!quantity) {
        const empty=element("div","sc-cart-empty"), shop=element("a","sc-checkout-action","See the shop");
        shop.href="/shop/";
        empty.append(element("h2",null,"Your cart is empty"),
          element("p",null,sale.hats ? "Hats go in this cart. Jackets are ordered from their own page." : "The store is opening soon."),shop);
        list.append(empty);
        return;
      }
      const row=element("article","sc-cart-row"), photo=element("img","sc-cart-thumb"), info=element("div","sc-cart-info");
      photo.src="/assets/shop/dad-hat-black-left-front.webp"; photo.alt="Black Steel Crown dad hat"; photo.width=140; photo.height=140;
      const heading=element("h2"), link=element("a",null,"Dad Hat"); link.href="/shop/dad-hat/"; heading.append(link);
      const controls=element("div","sc-cart-controls"), label=element("label","sc-cart-qty-label","Quantity "), select=element("select","sc-cart-qty");
      for (let n=1; n<=max; n++) { const option=element("option",null,String(n)); option.value=String(n); option.selected=n===quantity; select.append(option); }
      const change=n=>{ try { write(n); render(); } catch (e) { status.textContent=e.message; } };
      select.addEventListener("change",()=>change(Number(select.value)));
      const remove=element("button","sc-cart-remove","Remove"); remove.type="button"; remove.addEventListener("click",()=>change(0));
      label.append(select); controls.append(label,remove);
      info.append(heading,element("p","sc-cart-spec","Black · One size, adjustable"),element("p","sc-cart-unit",money(hatPrice)+" each"),controls);
      row.append(photo,info,element("strong","sc-cart-line-total",money(quantity*hatPrice)));
      list.append(row);
      next.hidden=!sale.hats; next.href=api+"/shop/black-hat?quantity="+quantity;
      if (!sale.hats) status.textContent="Hats aren't on sale right now. Your cart is saved in this tab.";
    }
    render();
  }
  function init() {
    const url=new URL(location.href);
    if (url.searchParams.get("clear_live_cart")==="1") {
      try { write(0); } catch (_) {}
      url.searchParams.delete("clear_live_cart"); history.replaceState(history.state,"",url);
    }
    showCount();
    for (const root of document.querySelectorAll("[data-sc-cart]:not([data-initialized])")) { root.dataset.initialized="true"; initCart(root); }
  }
  if (typeof document$!=="undefined" && typeof document$.subscribe==="function") document$.subscribe(init);
  else if (document.readyState==="loading") document.addEventListener("DOMContentLoaded",init,{once:true});
  else init();
})();
