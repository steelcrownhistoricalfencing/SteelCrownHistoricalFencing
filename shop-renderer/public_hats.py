"""Public hat and jacket checkout. Each product has its own sales switch.

The public UI is on the same TLS backend as the order API. An expiring keyed
form token and a durable single-use claim prevent POST replay from creating
extra sessions. No card data, email or delivery address is stored locally.
"""
import hashlib
import hmac
import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit

from checkout import CheckoutError, PREVIEW, digest
from live_pilot import FIELDS, payment_page
from owner_review import ORIGIN, document, esc
from production_checkout import ProductionCheckout
from production_orders import LIVE_SESSION
from shipping import STATES, full_destination
from named_jacket import FLAG as NAMED_FLAG
from standard_jacket import VARIANTS, jacket_line

SELL_JACKETS = "SHOP_LIVE_SELL_JACKETS"
CHECKOUT_PATH = "/shop/black-hat"
JACKET_PATH = "/shop/team-jacket"
JACKET_STATUS = "/shop/jacket-order"
STATUS_PATH = "/shop/hat-order"
CONFIG_PATH = "/api/live-hats/config"
SHOP = "https://steelcrownhistoricalfencing.com/shop/"
CONTACT = "steelcrownhistoricalfencing@gmail.com"
FORM_RE = re.compile(r"([0-9a-f]{32})\.([0-9]{1,12})\.([1-5])\.([0-9a-f]{64})")
STATUS_RE = re.compile(r"([0-9a-f]{32})\.([0-9a-f]{64})")
HOURLY_MAX = 12
DAILY_MAX = 36
MAX_QUANTITY = 5
MAX_TOTAL = 20000
PUBLIC_FIELDS = FIELDS | {"quantity"}


def signature(secret, text):
    return hmac.new(secret,text.encode(),hashlib.sha256).hexdigest()


class PublicSlots:
    def __init__(self,ledger):
        self.ledger=ledger
        with ledger.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS public_hat_checkouts(
                nonce TEXT PRIMARY KEY, created_at INTEGER NOT NULL, session_id TEXT UNIQUE)""")

    def reserve(self,nonce,now):
        with self.ledger.transaction() as db:
            if db.execute("SELECT 1 FROM public_hat_checkouts WHERE nonce=?",(nonce,)).fetchone():
                return "duplicate"
            hour,day=db.execute("""SELECT
                COUNT(CASE WHEN created_at>=? THEN 1 END),COUNT(*)
                FROM public_hat_checkouts WHERE created_at>=?""",(now-3600,now-86400)).fetchone()
            if hour>=HOURLY_MAX or day>=DAILY_MAX:
                return "limited"
            db.execute("INSERT INTO public_hat_checkouts VALUES (?,?,NULL)",(nonce,now))
            return "reserved"

    def attach(self,nonce,sid):
        if not isinstance(sid,str) or not LIVE_SESSION.fullmatch(sid):
            raise ValueError("Invalid session")
        with self.ledger.transaction() as db:
            if db.execute("""UPDATE public_hat_checkouts SET session_id=?
                        WHERE nonce=? AND session_id IS NULL""",(sid,nonce)).rowcount!=1:
                raise ValueError("Invalid checkout reservation")

    def status(self,nonce):
        with self.ledger.transaction() as db:
            row=db.execute("SELECT session_id FROM public_hat_checkouts WHERE nonce=?",(nonce,)).fetchone()
            if row is None:
                return None,None
            if row[0] is None:
                return "reserved",None
            queued=db.execute("SELECT state FROM live_payment_queue WHERE session_id=?",(row[0],)).fetchone()
            return (queued[0] if queued else "awaiting_payment"),row[0]


def shell(title,body):
    return document(title,'<p class="brand">STEEL CROWN</p><h1>'+esc(title)+'</h1>'+body+
                    f'<nav><a href="{SHOP}">Return to shop</a></nav>')


def split_jacket(key):
    """Size, preview ID and name from a signed jacket selection."""
    size,_,rest=key.partition(":")
    preview,_,name=rest.partition(":")
    return size,preview,name


def order_form(token, quantity, key=None):
    size,_,lettering=split_jacket(key) if key else (None,"","")
    def field(name,label,autocomplete,maxlen=160,kind="text",required=True):
        return (f'<p><label for="{name}">{label}</label><br><input id="{name}" name="{name}" '
                f'type="{kind}" autocomplete="{autocomplete}" maxlength="{maxlen}" '
                f'{"required" if required else ""} style="font:inherit;width:100%;padding:10px"></p>')
    states="".join(f'<option>{s}</option>' for s in sorted(STATES))
    title="Steel Crown Team Jacket" if size else "Black dad hat"
    label=f"{title} · {size}" if size else title
    path=JACKET_PATH if size else CHECKOUT_PATH
    selector=f"Jacket:{key}" if size else "Black"
    price=69 if size else 27
    desc=(f"Name on the back: {lettering}. It will be printed exactly as shown, so check the spelling." if lettering else "Standard jacket, no personalized lettering.") if size else "Embroidered crown, adjustable fit."
    return shell("Order your Steel Crown jacket" if size else "Order your Steel Crown hat",
        f'<article><h2>{quantity} × {esc(label)} · ${quantity*price:.2f}</h2><p>{esc(desc)} '
        'US delivery only. Shipping and applicable sales tax are added before payment.</p>'
        f'<p><a href="{SHOP}{"team-jacket/" if size else "cart/"}">Edit your selection</a></p></article>'
        f'<article><form method="post" action="{path}">'
        f'<input type="hidden" name="csrf" value="{esc(token)}"><input type="hidden" name="color" value="{esc(selector)}"><input type="hidden" name="quantity" value="{quantity}">'
        +field("name","Recipient name","shipping name")+field("email","Receipt email","email",254,"email")
        +field("line1","Street address","shipping address-line1")+field("line2","Apartment or suite (optional)","shipping address-line2",required=False)
        +field("city","City","shipping address-level2",80)
        +f'<p><label for="state">State</label><br><select required id="state" name="state"><option value="">Select state</option>{states}</select></p>'
        +field("postal_code","ZIP code","shipping postal-code",10)
        +f'<p>Our products are made to order. Contact <a href="mailto:{CONTACT}">{CONTACT}</a> for problems with an order, cancellation or return questions. '
        'We use your email only for your receipt and messages about this order. Payment details are processed by Stripe; your name and shipping address are shared with Printful for delivery. '
        'Review the final total before paying.</p><button class="primary">Continue to secure payment</button></form></article>')


class PublicHats:
    def __init__(self,runtime,shipping,*,clock=time.time,producer=ProductionCheckout,previews=None):
        self.previews=previews
        self.runtime,self.shipping,self.clock,self.producer=runtime,shipping,clock,producer

    def _open(self):
        """Everything needed to take any order, whichever product is on sale."""
        env=self.runtime.env
        if not (env.get("SHOP_LIVE_CHECKOUT")=="enabled"
                and self.runtime.enabled()
                and re.fullmatch(r"pk_live_[A-Za-z0-9_]{16,}",env.get("STRIPE_LIVE_PUBLISHABLE_KEY",""))):
            return False
        try:
            queue=self.runtime.queue
            if queue is None:
                return False
            # Pause new purchases when an existing paid order needs reconciliation.
            counts=queue.status_counts()
            return not (counts.get("review_required",0) or counts.get("reconcile_required",0))
        except Exception:
            return False

    def ready(self):
        """Hats are on sale."""
        return (self.runtime.env.get("SHOP_LIVE_PUBLIC_HATS")=="enabled" and self._open()
                and "Black" in self.runtime.queue.worker.approved)

    def jacket_ready(self):
        # SHOP_LIVE_PUBLIC_JACKETS lets paid jackets be made; SELL opens sales.
        # Closing sales must never strand an order that is already paid.
        return (self.runtime.env.get(SELL_JACKETS)=="enabled" and self._open()
                and self.runtime.env.get("SHOP_LIVE_PUBLIC_JACKETS")=="enabled"
                and getattr(self.runtime.queue.worker,"art",None) is not None)

    def named_ready(self):
        return (self.jacket_ready() and self.runtime.env.get(NAMED_FLAG)=="enabled"
                and self.previews is not None)

    def _form_token(self,secret,quantity,size=None):
        now=int(self.clock())
        nonce=secrets.token_hex(16)
        return f"{nonce}.{now}.{quantity}.{signature(secret,'public-form:'+nonce+':'+str(now)+':'+str(quantity)+((':jacket:'+size) if size else ''))}"

    def _check_token(self,secret,token,quantity,size=None):
        m=FORM_RE.fullmatch(token)
        if m is None:
            raise CheckoutError(403,"Invalid checkout form. Open the store again.")
        nonce,ts,qty,sig=m.groups()
        if qty!=str(quantity) or not 0<=int(self.clock())-int(ts)<=900 or not hmac.compare_digest(sig,signature(secret,'public-form:'+nonce+':'+ts+':'+qty+((':jacket:'+size) if size else ''))):
            raise CheckoutError(403,"Checkout form expired. Open the store again.")
        return nonce

    @staticmethod
    def status_token(secret,nonce):
        return nonce+"."+signature(secret,"public-status:"+nonce)

    def _status_page(self,queue,token,jacket=False,*,resume=False,nonce=None):
        m=STATUS_RE.fullmatch(token)
        if not m or not hmac.compare_digest(token,self.status_token(queue.reader.secret,m[1])):
            raise CheckoutError(404,"Order reference not found.")
        state,sid=PublicSlots(queue.ledger).status(m[1])
        if state is None:
            raise CheckoutError(404,"Order reference not found.")
        result=None
        status_path=(JACKET_STATUS if jacket else STATUS_PATH)+"?token="+token
        if state=="awaiting_payment" and sid:
            try:
                stripe_state,result=queue.reconcile_public_status(sid,jacket=jacket)
                if stripe_state=="paid":
                    state,_=PublicSlots(queue.ledger).status(m[1])
                else:
                    state=stripe_state
            except Exception:
                state="status_unavailable"
        can_resume=(state=="open_unpaid" and result is not None and
                    (self.jacket_ready() if jacket else self.ready()))
        if resume and can_resume:
            return payment_page(result,self.runtime.env["STRIPE_LIVE_PUBLISHABLE_KEY"],nonce,
                                public=True,return_path=status_path),True
        labels={"reserved":"Checkout was not completed. Contact us before starting another order.",
                "awaiting_payment":"Payment status is unavailable. Please check again.",
                "open_unpaid":"Stripe has not received a completed payment for this checkout.",
                "expired":"This checkout expired without a completed payment.",
                "payment_pending":"Stripe is still processing your payment. Do not pay again.",
                "status_unavailable":"We could not verify payment with Stripe. Do not pay again yet.",
                "queued":"Payment notification received. We are verifying your order.",
                "processing":"Your order is being verified for production.",
                "submitted_verified":"Your order has been submitted to Printful for fulfillment.",
                "review_required":"Your order needs review. Please contact us.",
                "reconcile_required":"Your order needs review. Please contact us."}
        extra=""
        if can_resume:
            extra+=f'<p><a class="primary" href="{esc(status_path)}&amp;resume=1">Resume secure payment</a></p><p>This reopens the same checkout, not a second order.</p>'
        elif state=="expired":
            extra+="<p>No completed payment is recorded for this checkout. You can return to the shop to start a new order.</p>"
        elif state in {"status_unavailable","payment_pending","awaiting_payment","queued","processing"}:
            extra+=f'<p><a href="{esc(status_path)}">Refresh status</a></p>'
        if state=="submitted_verified" and sid:
            try:
                ref="sc-"+digest("live:"+sid)[:24]
                order=queue.worker.provider.lookup(ref)
                if order and order.get("external_id")==ref and str(order.get("store"))==queue.worker.provider.store:
                    for shipment in order.get("shipments",[])[:5]:
                        url=shipment.get("tracking_url","")
                        parsed=urlsplit(url)
                        if parsed.scheme=="https" and parsed.hostname and not parsed.username and not parsed.password:
                            extra+=f'<p><a href="{esc(url)}" rel="noreferrer noopener">Track shipment</a></p>'
                    if not extra:
                        extra="<p>Tracking will appear here once Printful provides it.</p>"
            except Exception:
                extra="<p>Tracking is not available yet. Please check again later.</p>"
        if not jacket and state in {"submitted_verified","queued","processing","review_required","reconcile_required"}:
            extra+=f'<p><a href="{SHOP}?clear_live_cart=1">Return to shop and clear your cart</a></p>'
        return shell("Order status",f'<article><h2>{esc(labels.get(state,"Your order needs review."))}</h2>{extra}'
                     f'<p>Bookmark this page to check fulfillment and tracking. Contact <a href="mailto:{CONTACT}">{CONTACT}</a> for help.</p></article>'),False

    def handle(self,environ,start_response):
        nonce=secrets.token_urlsafe(24);payment=False;form_page=False
        def respond(code,body):
            data=body.encode()
            csp="default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
            if payment:
                csp+= (f"; script-src 'nonce-{nonce}' https://js.stripe.com https://*.stripe.com;"
                       " frame-src https://js.stripe.com https://*.stripe.com https://*.link.com;"
                       " connect-src https://*.stripe.com https://*.link.com https://*.stripe.network;"
                       " img-src data: https://*.stripe.com https://*.link.com; font-src https://*.stripe.com https://*.link.com")
            phrases={200:"OK",400:"Bad Request",403:"Forbidden",404:"Not Found",409:"Conflict",429:"Too Many Requests",503:"Service Unavailable"}
            start_response(f"{code} {phrases.get(code,'Error')}",[("Content-Type","text/html; charset=utf-8"),
                ("Content-Length",str(len(data))),("Cache-Control","no-store, private"),("X-Content-Type-Options","nosniff"),
                ("Referrer-Policy","same-origin" if form_page else "no-referrer"),("X-Robots-Tag","noindex, nofollow"),("X-Frame-Options","DENY"),
                ("Content-Security-Policy",csp)])
            return [data]
        try:
            method,path=environ.get("REQUEST_METHOD"),environ.get("PATH_INFO")
            queue=self.runtime.queue
            # Existing customer status remains accessible if new checkout is paused.
            if path in {STATUS_PATH,JACKET_STATUS} and method=="GET" and queue is not None:
                # Stripe may append redirect parameters; they are never used
                # to establish payment, a session ID, or a customer identity.
                query=parse_qs(environ.get("QUERY_STRING","")[:4096],max_num_fields=12)
                if len(query.get("token",[]))!=1:
                    raise CheckoutError(404,"Order reference not found.")
                body,payment=self._status_page(queue,query["token"][0],path==JACKET_STATUS,
                                               resume=query.get("resume")==["1"],nonce=nonce)
                return respond(200,body)
            jacket=path==JACKET_PATH
            if path not in {CHECKOUT_PATH,JACKET_PATH} or not (self.jacket_ready() if jacket else self.ready()) or queue is None:
                raise CheckoutError(503,"Real merchandise orders are not available at the moment.")
            secret=queue.reader.secret
            if method=="GET":
                query=parse_qs(environ.get("QUERY_STRING","")[:256],max_num_fields=4)
                qty=query.get("quantity",["1"])
                if len(qty)!=1 or not re.fullmatch(r"[1-5]",qty[0]):
                    raise CheckoutError(400,"Choose between 1 and 5 items.")
                quantity=int(qty[0]);form_page=True
                size=None
                if jacket:
                    sizes=query.get("size",[""])
                    if len(sizes)!=1 or sizes[0] not in VARIANTS:raise CheckoutError(400,"Choose a valid jacket size.")
                    size=sizes[0]
                    preview=query.get("preview",[""])[0]
                    if preview:
                        if not self.named_ready():raise CheckoutError(503,"Personalized jackets are not available at the moment.")
                        design=self.previews(preview) if PREVIEW.fullmatch(preview) else None
                        if design is None or design[0]!=size or not design[1]:
                            raise CheckoutError(409,"Your jacket preview has expired. Return to the shop and create it again.")
                        size=f"{size}:{preview}:{design[1]}"
                return respond(200,order_form(self._form_token(secret,quantity,size),quantity,size))
            if method!="POST" or environ.get("HTTP_ORIGIN")!=ORIGIN:
                raise CheckoutError(403,"Invalid checkout request.")
            length=int(environ.get("CONTENT_LENGTH") or 0)
            if not 0<length<=4096 or environ.get("CONTENT_TYPE","").split(";")[0]!="application/x-www-form-urlencoded":
                raise CheckoutError(400,"Invalid checkout request.")
            fields=parse_qs(environ["wsgi.input"].read(length).decode(),max_num_fields=len(PUBLIC_FIELDS),
                            strict_parsing=True,keep_blank_values=True)
            if set(fields)!=PUBLIC_FIELDS or any(len(v)!=1 for v in fields.values()):
                raise CheckoutError(400,"Invalid checkout request.")
            f={k:v[0].strip() for k,v in fields.items()}
            if not re.fullmatch(r"[1-5]",f["quantity"]):
                raise CheckoutError(400,"Choose between 1 and 5 items.")
            quantity=int(f["quantity"])
            size=f["color"].removeprefix("Jacket:") if jacket and f["color"].startswith("Jacket:") else None
            if jacket and (size is None or split_jacket(size)[0] not in VARIANTS):raise CheckoutError(400,"Choose a valid jacket size.")
            form_nonce=self._check_token(secret,f["csrf"],quantity,size)
            if (not jacket and f["color"]!="Black") or not 1<=len(f["name"])<=160 or any(ord(c)<32 or ord(c)==127 for c in f["name"]):
                raise CheckoutError(400,"Enter a valid recipient name and product selection.")
            if not 1<=len(f["email"])<=254 or not re.fullmatch(r"[^\s@\x00-\x1f\x7f]+@[^\s@\x00-\x1f\x7f]+\.[^\s@\x00-\x1f\x7f]+",f["email"]):
                raise CheckoutError(400,"Enter a valid receipt email.")
            if jacket and split_jacket(size)[2] and not self.named_ready():
                raise CheckoutError(503,"Personalized jackets are not available at the moment.")
            address={"country":"US",**{k:f[k] for k in ("line1","line2","city","state","postal_code")}}
            full_destination(address)
            slots=PublicSlots(queue.ledger)
            result=slots.reserve(form_nonce,int(self.clock()))
            if result=="limited":
                raise CheckoutError(429,"The store is busy. Please try again later.")
            if result!="reserved":
                raise CheckoutError(409,"This checkout was already opened. Do not submit a duplicate order.")
            status_path=(JACKET_STATUS if jacket else STATUS_PATH)+"?token="+self.status_token(secret,form_nonce)
            producer=self.producer(queue.reader,queue.worker.provider,self.shipping,queue.worker.approved,env=self.runtime.env,art=getattr(queue.worker,"art",None))
            jacket_size,preview,lettering=split_jacket(size) if jacket else (None,"","")
            lines=[jacket_line(jacket_size,quantity,lettering,preview)] if jacket else [{"product":"dad-hat","quantity":quantity,"color":"Black"}]
            result=producer.create(lines,f["name"],address,
                                   customer_email=f["email"],max_total=50000 if jacket else MAX_TOTAL,return_url=ORIGIN+status_path)
            slots.attach(form_nonce,result["session_id"])
            body=payment_page(result,self.runtime.env["STRIPE_LIVE_PUBLISHABLE_KEY"],nonce,public=True,return_path=status_path)
            payment=True
            return respond(200,body)
        except CheckoutError as e:
            return respond(e.code,shell("Steel Crown checkout",f'<article><p>{esc(e.message)}</p></article>'))
        except Exception:
            return respond(503,shell("Steel Crown checkout",'<article><p>Checkout could not be prepared. No payment has been taken by this form. Please return to the shop.</p></article>'))

