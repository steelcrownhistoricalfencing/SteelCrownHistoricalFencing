/* The store's cart. Products, prices and what is on sale come from the order
   server, which checks everything again at checkout. */
(() => {
  "use strict";
  const api="https://shop.steelcrownhistoricalfencing.com", key="sc_cart_v2", maxEach=5, maxLines=8, maxTotal=50000;
  const money=cents=>new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format(cents/100);

  // Anything we can't confirm counts as not on sale.
  let pending;
  function products() {
    if (!pending) pending=fetch(api+"/api/shop",{cache:"no-store",credentials:"omit",referrerPolicy:"no-referrer"})
      .then(r=>r.ok?r.json():null).then(data=>data?.products || {}).catch(()=>({}))
      .finally(()=>setTimeout(()=>{pending=null;},30000));
    return pending;
  }
  const same=(a,b)=>a.product===b.product && a.variant===b.variant && a.name===b.name;
  const text=(value,max)=>typeof value==="string" && value.length<=max;
  const valid=line=>line && text(line.product,40) && text(line.variant,40) && text(line.name,40) && text(line.approval,64) && text(line.photo,2000)
    && Number.isInteger(line.quantity) && line.quantity>=1 && line.quantity<=maxEach;
  function read() {
    try { const lines=JSON.parse(localStorage.getItem(key)||"[]"); return Array.isArray(lines) && lines.length<=maxLines && lines.every(valid) ? lines : []; }
    catch (_) { return []; }
  }
  function write(lines) {
    try { localStorage.setItem(key,JSON.stringify(lines)); }
    catch (_) { throw new Error("Your browser blocked the cart. Allow site storage and try again."); }
    showCount();
  }
  function add(line) {
    const lines=read(), existing=lines.find(other=>same(other,line)), quantity=(existing?.quantity||0)+line.quantity;
    if (quantity>maxEach) throw new Error("You can order up to "+maxEach+" of each item.");
    if (!existing && lines.length>=maxLines) throw new Error("Your cart is full. Check out, then start another order.");
    if (existing) Object.assign(existing,line,{quantity}); else lines.push(line);
    write(lines);
  }
  function showCount() {
    const count=read().reduce((sum,line)=>sum+line.quantity,0);
    for (const badge of document.querySelectorAll("[data-cart-count]")) badge.textContent=String(count);
  }
  window.SteelCrownCart={add,products,money,api};

  function element(tag,className,content) {
    const node=document.createElement(tag);
    if (className) node.className=className;
    if (content!==undefined) node.textContent=content;
    return node;
  }
  // The cart is posted, not put in the address, so names stay out of links.
  function checkOut(lines) {
    const form=element("form"), input=element("input");
    form.method="post"; form.action=api+"/shop/checkout"; form.hidden=true;
    input.type="hidden"; input.name="cart";
    input.value=JSON.stringify(lines.map(({product,variant,name,quantity,approval})=>({product,variant,name,quantity,approval})));
    form.append(input); document.body.append(form); form.submit(); form.remove();
  }
  async function initCart(root) {
    const list=root.querySelector("[data-cart-items]"), summary=root.querySelector("[data-cart-summary]"),
      next=root.querySelector("[data-cart-next]"), status=root.querySelector("[data-cart-status]");
    const catalog=await products();
    if (!root.isConnected) return;
    function change(update) { try { write(update(read())); render(); } catch (e) { status.textContent=e.message; } }
    function row(line,product) {
      const article=element("article","sc-cart-row"), photo=element("img","sc-cart-thumb"), info=element("div","sc-cart-info");
      photo.src=line.photo || "/assets/shop/"+product?.photo; photo.alt=""; photo.width=140; photo.height=140; photo.referrerPolicy="no-referrer";
      photo.addEventListener("error",()=>{ if (product) photo.src="/assets/shop/"+product.photo; },{once:true});
      const heading=element("h2"), link=element("a",null,product?.title || "Item no longer available"); link.href="/shop/"+line.product+"/"; heading.append(link);
      info.append(heading,element("p","sc-cart-spec",product?.variants[line.variant] || line.variant));
      if (line.name) info.append(element("p","sc-cart-spec","Name on the back: "+line.name));
      const problem=!product?.on_sale || !product.variants[line.variant] ? "Not on sale right now. Remove it to check out."
        : line.name && !product.names ? "Names aren't available right now. Remove it to check out." : "";
      if (problem) info.append(element("p","sc-cart-error",problem));
      const controls=element("div","sc-cart-controls"), label=element("label","sc-cart-qty-label","Quantity "), select=element("select","sc-cart-qty");
      for (let n=1; n<=maxEach; n++) { const option=element("option",null,String(n)); option.value=String(n); option.selected=n===line.quantity; select.append(option); }
      select.addEventListener("change",()=>change(lines=>lines.map(other=>same(other,line) ? {...other,quantity:Number(select.value)} : other)));
      const remove=element("button","sc-cart-remove","Remove"); remove.type="button";
      remove.setAttribute("aria-label","Remove "+(product?.title || "item")+" "+line.variant+" "+line.name);
      remove.addEventListener("click",()=>change(lines=>lines.filter(other=>!same(other,line))));
      label.append(select); controls.append(label,remove); info.append(controls);
      article.append(photo,info,element("strong","sc-cart-line-total",product ? money(line.quantity*product.price) : "—"));
      return {article,problem};
    }
    function render() {
      const lines=read(), count=lines.reduce((sum,line)=>sum+line.quantity,0), open=Object.values(catalog).some(p=>p.on_sale);
      status.textContent=""; summary.hidden=!lines.length;
      root.querySelector("[data-cart-description]").textContent=count===1 ? "1 item" : count+" items";
      if (!lines.length) {
        const empty=element("div","sc-cart-empty"), shop=element("a","sc-checkout-action","See the shop"); shop.href="/shop/";
        empty.append(element("h2",null,"Your cart is empty"),element("p",null,open ? "Add something from the shop to get started." : "The store is opening soon."),shop);
        list.replaceChildren(empty);
        return;
      }
      const rows=lines.map(line=>row(line,catalog[line.product])), total=lines.reduce((sum,line)=>sum+line.quantity*(catalog[line.product]?.price||0),0);
      list.replaceChildren(...rows.map(r=>r.article));
      root.querySelector("[data-cart-total]").textContent=money(total);
      const tooMuch=total>maxTotal;
      next.disabled=tooMuch || rows.some(r=>r.problem);
      status.textContent=!Object.keys(catalog).length ? "We couldn't reach the store. Refresh the page to try again. Your cart is saved."
        : !open ? "The store isn't open right now. Your cart is saved on this device."
        : tooMuch ? "Orders are limited to "+money(maxTotal)+". Remove something, or email us about a larger order."
        : count>1 ? "Different items may arrive in separate packages." : "";
    }
    next.addEventListener("click",()=>{ if (!next.disabled) checkOut(read()); });
    render();
  }
  function init() {
    const url=new URL(location.href);
    if (url.searchParams.get("clear_cart")==="1") {
      try { write([]); } catch (_) {}
      url.searchParams.delete("clear_cart"); history.replaceState(history.state,"",url);
    }
    showCount();
    for (const root of document.querySelectorAll("[data-sc-cart]:not([data-initialized])")) { root.dataset.initialized="true"; initCart(root); }
  }
  window.addEventListener("storage",event=>{ if (event.key===key) showCount(); });
  if (typeof document$!=="undefined" && typeof document$.subscribe==="function") document$.subscribe(init);
  else if (document.readyState==="loading") document.addEventListener("DOMContentLoaded",init,{once:true});
  else init();
})();
