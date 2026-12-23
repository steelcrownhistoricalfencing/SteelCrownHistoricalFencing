import hashlib
import hmac
import io
import json
import unittest
from checkout import Checkout, CheckoutError, StripeTest, cart_quote, MARKER
from server import application_factory

TOKEN = "a"*64
ATTEMPT = "b"*32
PREVIEW = "c"*32
SID = "cs_test_testcheckout123456"
ORIGIN = "https://steelcrownhistoricalfencing.com"
HAT = {"product":"dad-hat","quantity":2,"color":"Dark Grey"}
JACKET = {"product":"team-jacket","quantity":1,"size":"M","name":"MINEWEASER","preview_id":PREVIEW}

class Renderer:
    def approved_preview(self,size,name,key):
        return (size,name,key)==("M","MINEWEASER",PREVIEW)

class FakeStripe:
    public="pk_test_"+"a"*32
    webhook="whsec_"+"b"*32
    def __init__(self):
        self.calls=[]
        self.session={}
        self.ready=True
        self.live=False
    def connected(self):
        return self.ready
    def call(self,method,path,fields=None,key=None):
        self.calls.append((method,path,fields,key))
        if path=="/v1/checkout/sessions":
            self.session={"id":SID,"livemode":self.live,"status":"open","currency":"usd",
                          "payment_status":"unpaid","client_secret":SID+"_secret_test",
                          "amount_total":10800,"amount_subtotal":10800,
                          "metadata":{k[9:-1]:v for k,v in fields.items() if k.startswith("metadata[")}}
        elif method=="POST":
            self.session["metadata"]["sc_test_recorded"]="1"
        return self.session

class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.stripe=FakeStripe()
        self.checkout=Checkout(Renderer(),self.stripe,clock=lambda:1000)
        self.request={"items":[JACKET,HAT],"access_token":TOKEN,"attempt":ATTEMPT}
    def create(self):
        return self.checkout.create(self.request,ORIGIN)
    def event(self,live=False,t=1000):
        raw=json.dumps({"type":"checkout.session.completed","livemode":live,
                        "data":{"object":{"id":SID,"metadata":{"sc_mode":MARKER}}}}).encode()
        sig=hmac.new(self.stripe.webhook.encode(),str(t).encode()+b"."+raw,hashlib.sha256).hexdigest()
        return raw,f"t={t},v1={sig}"
    def test_server_prices(self):
        self.assertEqual(cart_quote([JACKET,HAT])["total"],10800)
        for bad in [{**HAT,"price":1},{**HAT,"quantity":True},{**HAT,"quantity":6},{**HAT,"color":"red"},
                    {**JACKET,"name":"<script>"},{**JACKET,"preview_id":""}]:
            with self.assertRaises(CheckoutError):cart_quote([bad])
        with self.assertRaises(CheckoutError):cart_quote([HAT,HAT])
    def test_creation_and_idempotency(self):
        result=self.create()
        self.assertEqual(result["session_id"],SID)
        fields=self.stripe.calls[-1][2]
        self.assertEqual(fields["line_items[0][price_data][unit_amount]"],"6900")
        self.assertEqual(fields["line_items[1][price_data][unit_amount]"],"1950")
        self.assertEqual(json.loads(fields["metadata[sc_line_0]"])["name"],"MINEWEASER")
        self.assertEqual(fields["ui_mode"],"embedded_page")
        self.assertTrue(fields["return_url"].startswith(ORIGIN))
        self.assertNotIn(TOKEN,str(fields))
        self.create()
        self.assertEqual(self.stripe.calls[0][3],self.stripe.calls[1][3])
    def test_expired_or_mismatched_proof(self):
        self.request["items"]=[{**JACKET,"size":"L"}]
        with self.assertRaisesRegex(CheckoutError,"expired"):self.create()
        self.assertEqual(self.stripe.calls,[])
    def test_no_keys_or_live_keys(self):
        self.stripe.ready=False
        self.assertFalse(self.checkout.config()["connected"])
        with self.assertRaises(CheckoutError):self.create()
        for prefix in ("sk_live_",""):
            stripe=StripeTest({"STRIPE_TEST_SECRET_KEY":prefix+"a"*40,
                               "STRIPE_TEST_PUBLISHABLE_KEY":"pk_test_"+"a"*40,
                               "STRIPE_TEST_WEBHOOK_SECRET":"whsec_"+"a"*40})
            self.assertFalse(stripe.connected())
        self.stripe.ready=True
        self.stripe.live=True
        with self.assertRaises(CheckoutError):self.create()
    def test_status_access(self):
        self.create()
        response=self.checkout.status({"session_id":SID,"access_token":TOKEN})
        self.assertFalse(response["paid"])
        self.assertEqual(set(response),{"mode","status","paid","recorded","total"})
        with self.assertRaises(CheckoutError):self.checkout.status({"session_id":SID,"access_token":"f"*64})
        with self.assertRaises(CheckoutError):self.checkout.status({"session_id":"cs_live_"+SID,"access_token":TOKEN})
    def test_signed_webhook_and_replay(self):
        self.create()
        raw,sig=self.event()
        for args in [(raw,sig+"wrong"),self.event(t=600),self.event(live=True)]:
            with self.assertRaises(CheckoutError):self.checkout.webhook(*args)
        self.checkout.webhook(raw,sig)
        self.assertNotIn("sc_test_recorded",self.stripe.session["metadata"])
        self.stripe.session.update(status="complete",payment_status="paid")
        self.checkout.webhook(raw,sig)
        self.checkout.webhook(raw,sig)
        updates=[r for r in self.stripe.calls if r[0]=="POST" and r[1].endswith(SID)]
        self.assertEqual(len(updates),1)
        self.assertEqual(updates[0][2],{"metadata[sc_test_recorded]":"1"})
        self.assertTrue(self.checkout.status({"session_id":SID,"access_token":TOKEN})["recorded"])
    def test_mismatched_amount_rejected(self):
        self.create()
        self.stripe.session.update(status="complete",payment_status="paid",amount_total=1)
        with self.assertRaises(CheckoutError):self.checkout.webhook(*self.event())
    def test_http_origin_and_quote(self):
        app=application_factory(Renderer(),self.checkout)
        def post(origin,path,body):
            raw=json.dumps(body).encode();status=[]
            env={"REQUEST_METHOD":"POST","PATH_INFO":path,"HTTP_ORIGIN":origin,
                 "CONTENT_TYPE":"application/json","CONTENT_LENGTH":str(len(raw)),"wsgi.input":io.BytesIO(raw)}
            response=b"".join(app(env,lambda code,headers:status.append(code)))
            return status[0],json.loads(response)
        self.assertTrue(post("https://evil.test","/api/cart/quote",{"items":[HAT]})[0].startswith("403"))
        code,body=post(ORIGIN,"/api/cart/quote",{"items":[HAT]})
        self.assertTrue(code.startswith("200"));self.assertEqual(body["total"],3900)
        self.stripe.ready=False
        self.assertTrue(post(ORIGIN,"/api/checkout/session",self.request)[0].startswith("503"))

if __name__=="__main__":unittest.main()
