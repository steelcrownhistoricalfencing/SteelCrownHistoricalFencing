"""The Stripe payment form shown after the address step."""
from owner_review import esc


def dollars(cents):
    return f"${cents / 100:,.2f}"


def payment_page(result, pk, nonce, *, return_path, frame):
    """Order totals and Stripe's payment form, laid out by `frame`."""
    totals = "".join(f'<li>{label}: <strong id="order-{key}">{dollars(result[key])}</strong></li>'
                     for key,label in (("subtotal","Merchandise"),("shipping","Shipping"),("tax","Sales tax"),("total","Total")))
    # Only Stripe-hosted fields receive card data. No form submission to our backend.
    content = (f'<article class="card"><ul class="totals-list totals">{totals}</ul><form id="pay" method="post">'
                f'<div id="payment-element" data-publishable="{esc(pk)}" data-client-secret="{esc(result["client_secret"])}" data-return="{esc(return_path)}" data-total="{result["total"]}" data-theme="night"></div>'
                '<p id="notice" role="status" aria-live="polite">Loading secure payment fields…</p>'
                f'<button id="pay-button" type="submit" class="primary button" disabled>Pay {dollars(result["total"])}</button></form></article>'
                f'<script nonce="{nonce}" src="https://js.stripe.com/endive/stripe.js"></script>'
                f'<script nonce="{nonce}">' + """
(async function(){
 const el=document.getElementById("payment-element"), form=document.getElementById("pay"),
 btn=document.getElementById("pay-button"), notice=document.getElementById("notice"),
 orderTotal=document.getElementById("order-total");
 let actions=null, ready=false, submitting=false;
 const statusLink=document.getElementById("check-payment-status");
 function uncertain(){ if(statusLink) statusLink.hidden=false; notice.textContent="Stripe has not confirmed the payment. Check payment status before trying again."; }
 // Stripe.js refuses to confirm (it throws) unless the page has read and shown
 // the session's own total. Also never let a customer pay an amount that
 // differs from the total our server verified.
 function showTotal(session){
   const total=session.total.total;
   if(total.minorUnitsAmount!==Number(el.dataset.total)) return false;
   orderTotal.textContent=total.amount; btn.textContent="Pay "+total.amount;
   return true;
 }
 function changed(){ready=false;btn.disabled=true;notice.textContent="The order total changed, so payment is blocked. You have not been charged. Return to the shop and start again.";}
 form.addEventListener("submit", async function(e){
   e.preventDefault();
   if(!actions || !ready || btn.disabled || submitting) return;
   submitting=true; btn.disabled=true; notice.textContent="Confirming payment…";
   try {
     const validated=await actions.validateElements();
     if(validated.type==="error"){
       notice.textContent=validated.error.message || "Check your payment details.";
       submitting=false; btn.disabled=false; return;
     }
     if(validated.type!=="success" || validated.session.status.type!=="open"){uncertain(); return;}
     if(!showTotal(validated.session)){changed(); return;}
     const result=await actions.confirm({redirect:"if_required"});
     if(result.type==="error"){
       notice.textContent=result.error.message || "Payment could not be confirmed.";
       submitting=false; btn.disabled=false;
       if(statusLink) statusLink.hidden=false;
     }else if(result.type==="success" && result.session && result.session.status.type==="complete"){
       location.replace(el.dataset.return);
     }else{ uncertain(); }
   }catch(e){ console.error("Payment confirmation failed:",e&&e.message); uncertain(); }
 });
 function update(){ if(ready && actions && !submitting){btn.disabled=false;notice.textContent="Enter your payment details, then select Pay.";} }
 try{
   const stripe=Stripe(el.dataset.publishable);
   const checkout=stripe.initCheckoutElementsSdk({clientSecret:Promise.resolve(el.dataset.clientSecret),
     elementsOptions:{appearance:{theme:el.dataset.theme,variables:{colorPrimary:"#b9475c",borderRadius:"8px"}}}});
   const payment=checkout.createPaymentElement();
   payment.on("ready",()=>{ready=true;update();});
   payment.mount("#payment-element");
   const result=await checkout.loadActions();
   if(result.type!=="success") throw new Error();
   // Our server saved the shipping address and only it may change it. Stripe.js
   // does not see that address until the session is refreshed this way, and
   // confirm() throws without one.
   const synced=await result.actions.runServerUpdate(async()=>{});
   if(synced.type!=="success" || !synced.session.shippingAddress) throw new Error("Shipping address not available.");
   if(!showTotal(synced.session)){changed(); return;}
   actions=result.actions; update();
 }catch(e){console.error("Payment form failed to load:",e&&e.message);notice.textContent="Secure payment fields could not load. No new checkout will be created.";}
})();
</script>""")
    return frame(content + f'<p><a id="check-payment-status" hidden href="{esc(return_path)}">Check payment status</a></p>')
