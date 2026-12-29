"""Owner-only, one-session live hat checkout. Public checkout stays sandbox."""
import hmac
import re
import secrets
from urllib.parse import parse_qs

from checkout import CheckoutError
from owner_review import ORIGIN, LIVE_READINESS_PATH, document, esc
from production_checkout import ProductionCheckout
from production_orders import LIVE_SESSION
from production_preflight import ProductionHold
from shipping import STATES, full_destination

PATH = "/owner/live-pilot"
CAP = 6000
FIELDS = {"csrf", "color", "name", "email", "line1", "line2", "city", "state", "postal_code"}


class PilotSlot:
    """A single irreversible reservation; no retry after ambiguous provider IO."""
    def __init__(self, ledger):
        self.ledger = ledger
        with ledger.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS live_pilot_slot(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                session_id TEXT UNIQUE)""")

    def reserve(self):
        with self.ledger.transaction() as db:
            return db.execute("INSERT OR IGNORE INTO live_pilot_slot VALUES (1,NULL)").rowcount == 1

    def attach(self, sid):
        if not isinstance(sid,str) or not LIVE_SESSION.fullmatch(sid):
            raise ProductionHold("Invalid pilot session.")
        with self.ledger.transaction() as db:
            if db.execute("UPDATE live_pilot_slot SET session_id=? WHERE singleton=1 AND session_id IS NULL",
                          (sid,)).rowcount != 1:
                raise ProductionHold("Pilot reservation not verified.")

    def status(self):
        with self.ledger.transaction() as db:
            row = db.execute("SELECT session_id FROM live_pilot_slot WHERE singleton=1").fetchone()
            if row is None:
                return "available"
            if row[0] is None:
                return "reserved"
            queue = db.execute("SELECT state FROM live_payment_queue WHERE session_id=?", (row[0],)).fetchone()
            return queue[0] if queue else "awaiting_payment"


def dollars(cents):
    return f"${cents / 100:.2f}"


def page(content):
    return document("Live hat pilot", '<p class="brand">STEEL CROWN</p><h1>Live hat pilot</h1>'
        + content + f'<nav><a href="{LIVE_READINESS_PATH}">Live readiness</a></nav>')


def form_page(user, owner, colors):
    def field(name, label, autocomplete, maxlen=160, kind="text", required=True):
        return (f'<p><label for="{name}">{label}</label><br><input id="{name}" name="{name}" '
                f'type="{kind}" autocomplete="{autocomplete}" maxlength="{maxlen}" '
                f'{"required" if required else ""} style="font:inherit;width:100%;padding:10px"></p>')
    states = "".join(f'<option>{s}</option>' for s in sorted(STATES))
    choices = "".join(f'<option>{esc(c)}</option>' for c in sorted(colors))
    return page('<p class="banner"><strong>Real payment and automatic Printful fulfillment.</strong> '
        'Limited to one approved hat and one checkout attempt, up to $60 including shipping and tax. '
        'Only create checkout when you are ready to buy. A failed or abandoned attempt requires reconciliation.</p>'
        f'<article><form method="post" action="{PATH}">'
        f'<input type="hidden" name="csrf" value="{esc(owner.csrf(user,"live-pilot","create"))}">'
        f'<p><label for="color">Hat color · $27.00</label><br><select required id="color" name="color">{choices}</select></p>'
        + field("name","Recipient name","shipping name")
        + field("email","Receipt email","email",254,"email")
        + field("line1","Street address","shipping address-line1")
        + field("line2","Apartment or suite (optional)","shipping address-line2",required=False)
        + field("city","City","shipping address-level2",80)
        + f'<p><label for="state">State</label><br><select required name="state" id="state"><option value="">Select state</option>{states}</select></p>'
        + field("postal_code","ZIP code","shipping postal-code",10)
        + '<p>United States only. Review your exact total before paying.</p>'
        '<button class="primary">Calculate total and open checkout</button></form></article>')


def payment_page(result, pk, nonce, *, return_path=PATH, frame=None):
    """The Stripe payment form. `frame` lays it out for the public shop."""
    totals = "".join(f'<li>{label}: <strong id="order-{key}">{dollars(result[key])}</strong></li>'
                     for key,label in (("subtotal","Merchandise"),("shipping","Shipping"),("tax","Sales tax"),("total","Total")))
    # Only Stripe-hosted fields receive card data. No form submission to our backend.
    content = (f'<article class="card"><ul class="totals-list totals">{totals}</ul><form id="pay" method="post">'
                f'<div id="payment-element" data-publishable="{esc(pk)}" data-client-secret="{esc(result["client_secret"])}" data-return="{esc(return_path)}" data-total="{result["total"]}" data-theme="{"night" if frame else "stripe"}"></div>'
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
    if frame:
        return frame(content + f'<p><a id="check-payment-status" hidden href="{esc(return_path)}">Check payment status</a></p>')
    return page('<p class="banner">Check the total below before paying. '
                'Do not reload or leave this payment page until the payment finishes.</p>' + content)


class LivePilot:
    def __init__(self, owner, runtime, shipping, producer=ProductionCheckout):
        self.owner, self.runtime, self.shipping, self.producer = owner, runtime, shipping, producer

    def released(self):
        env = self.runtime.env
        return (env.get("SHOP_LIVE_OWNER_PILOT") == "enabled"
                and env.get("SHOP_LIVE_CHECKOUT") == "enabled"
                and self.runtime.enabled()
                and re.fullmatch(r"pk_live_[A-Za-z0-9_]{16,}",env.get("STRIPE_LIVE_PUBLISHABLE_KEY","")) is not None)

    def handle(self, environ, start_response):
        nonce = secrets.token_urlsafe(24)
        payment = False
        def respond(code, body, extra=()):
            data = body.encode()
            csp = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            if payment:
                csp += (f"; script-src 'nonce-{nonce}' https://js.stripe.com https://*.stripe.com;"
                        " frame-src https://js.stripe.com https://*.stripe.com https://*.link.com;"
                        " connect-src https://*.stripe.com https://*.link.com https://*.stripe.network;"
                        " img-src data: https://*.stripe.com https://*.link.com;"
                        " font-src https://*.stripe.com https://*.link.com")
            headers = [("Cache-Control","no-store, private"),("X-Content-Type-Options","nosniff"),
                       ("X-Frame-Options","DENY"),("X-Robots-Tag","noindex, nofollow"),
                       ("Referrer-Policy","same-origin" if not payment else "no-referrer"),("Content-Security-Policy",csp),
                       ("Content-Type","text/html; charset=utf-8"),("Content-Length",str(len(data)))]
            phrases = {200:"OK",400:"Bad Request",401:"Unauthorized",403:"Forbidden",404:"Not Found",
                       409:"Conflict",429:"Too Many Requests",503:"Service Unavailable"}
            start_response(f"{code} {phrases.get(code,'Error')}",headers+list(extra))
            return [data]
        try:
            user = self.owner.authenticate(environ.get("HTTP_AUTHORIZATION"))
            method = environ.get("REQUEST_METHOD")
            if method not in {"GET","POST"}:
                raise CheckoutError(404,"Not found.")
            if not self.released():
                if method == "POST":
                    raise CheckoutError(503,"Live pilot is not released.")
                return respond(200,page('<article><h2>Not released yet</h2><p>Real payment remains disabled. '
                    'A verified live catalog, approved hat sample, dedicated Printful credentials and a working webhook are required. '
                    'Public checkout remains sandbox-only.</p></article>'))
            if method == "POST" and environ.get("HTTP_ORIGIN") != ORIGIN:
                raise CheckoutError(403,"Invalid request origin.")
            if not self.runtime.start() or self.runtime.queue is None:
                raise CheckoutError(503,"Live prerequisites are not verified.")
            queue = self.runtime.queue
            slot = PilotSlot(queue.ledger)
            status = slot.status()
            if method == "GET":
                if status == "available":
                    return respond(200,form_page(user,self.owner,queue.worker.approved))
                states = {"reserved":"Checkout reservation needs reconciliation. No second attempt is permitted.",
                          "awaiting_payment":"Checkout created; waiting for independently verified payment.",
                          "queued":"Signed payment event recorded; awaiting independent verification.",
                          "processing":"Verifying payment and Printful fulfillment.",
                          "submitted_verified":"Printful order submission verified.",
                          "review_required":"Order requires review.",
                          "reconcile_required":"Provider state requires reconciliation."}
                return respond(200,page('<article><h2>Pilot status</h2><p>'+esc(states.get(status,"Needs review."))
                                        +'</p><p>A second checkout is disabled.</p></article>'))
            if status != "available":
                raise CheckoutError(409,"The one-checkout pilot slot is already reserved.")
            length = int(environ.get("CONTENT_LENGTH") or 0)
            if not 0 < length <= 4096 or environ.get("CONTENT_TYPE","").split(";")[0] != "application/x-www-form-urlencoded":
                raise CheckoutError(400,"Invalid pilot request.")
            fields = parse_qs(environ["wsgi.input"].read(length).decode(),max_num_fields=len(FIELDS),
                              strict_parsing=True,keep_blank_values=True)
            if set(fields) != FIELDS or any(len(v)!=1 for v in fields.values()):
                raise CheckoutError(400,"Invalid pilot request.")
            f = {k:v[0].strip() for k,v in fields.items()}
            if not hmac.compare_digest(f["csrf"].encode(),self.owner.csrf(user,"live-pilot","create").encode()):
                raise CheckoutError(403,"Invalid request token.")
            if f["color"] not in queue.worker.approved:
                raise CheckoutError(400,"Choose an approved hat color.")
            if not 1<=len(f["name"])<=160 or any(ord(c)<32 or ord(c)==127 for c in f["name"]):
                raise CheckoutError(400,"Enter a valid name.")
            if not 1<=len(f["email"])<=254 or not re.fullmatch(r"[^\s@\x00-\x1f\x7f]+@[^\s@\x00-\x1f\x7f]+\.[^\s@\x00-\x1f\x7f]+",f["email"]):
                raise CheckoutError(400,"Enter a valid email address.")
            address = {"country":"US",**{k:f[k] for k in ("line1","line2","city","state","postal_code")}}
            full_destination(address)
            if not slot.reserve():
                raise CheckoutError(409,"The one-checkout pilot slot is already reserved.")
            producer = self.producer(queue.reader,queue.worker.provider,self.shipping,queue.worker.approved,
                                     env=self.runtime.env)
            lines = [{"product":"dad-hat","color":f["color"],"quantity":1}]
            result = producer.create(lines,f["name"],address,customer_email=f["email"],max_total=CAP)
            slot.attach(result["session_id"])
            body = payment_page(result,self.runtime.env["STRIPE_LIVE_PUBLISHABLE_KEY"],nonce)
            payment = True
            return respond(200,body)
        except CheckoutError as exc:
            extra = [("WWW-Authenticate",'Basic realm="Steel Crown owner review", charset="UTF-8"')] if exc.code==401 else []
            return respond(exc.code,page(f'<article><p>{esc(exc.message)}</p></article>'),extra)
        except Exception:
            # The slot is intentionally not released after any uncertain attempt.
            return respond(503,page('<article><p>Pilot preparation could not be verified. '
                'If a checkout was reserved, it requires reconciliation before any retry.</p></article>'))

