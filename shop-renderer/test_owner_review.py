"""Synthetic order fixtures only; no external API call."""
import base64
from copy import deepcopy
import io
import hashlib
import hmac
import time
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from checkout import Checkout, CheckoutError, StripeTest, MARKER, cart_quote, digest
from owner_review import OwnerReview, ORIGIN, PATH, draft_request, verified_state
from shipping_checkout import FORM_MARKER, address_hash
from test_shipping_checkout import ADDRESS
from server import application_factory

OWNER = {"SHOP_OWNER_CHRIS_PASSWORD": "fictional_test_only_" + "A" * 32,
         "SHOP_OWNER_JENNIFER_PASSWORD": "fictional_test_only_" + "B" * 32}
HAT = {"product":"dad-hat", "quantity":1, "color":"Black"}
JACKET = {"product":"team-jacket", "quantity":1, "size":"M", "name":"SANDBOX",
          "preview_id":"z"*32}
SID = "cs_test_fakeownerhat12345"
JID = "cs_test_fakeownerjacket67890"
KEY = "whsec_fake_owner_test_only"
SHIPPING = 469


def paid_session(sid=SID, items=None, price_version="v1"):
    items = items or [HAT]
    amount = cart_quote(items, price_version)["total"]
    meta = {"sc_mode":MARKER, "sc_shipping_mode":FORM_MARKER, "sc_total":str(amount),
            "sc_shipping_cents":str(SHIPPING), "sc_shipping_method":"STANDARD",
            "sc_shipping_hash":address_hash(KEY,sid,ADDRESS), "sc_test_recorded":"1",
            "sc_fulfillment":"sandbox_review_only", "sc_draft_ref":"sc-"+digest(sid)[:24]}
    if price_version != "v1":
        meta["sc_price_version"] = price_version
    for i,item in enumerate(items):
        meta["sc_line_"+str(i)] = json.dumps(item)
    return {"id":sid,"livemode":False,"ui_mode":"form","status":"complete","payment_status":"paid",
            "created":1798060000,"currency":"usd","amount_subtotal":amount,"amount_total":amount+SHIPPING,
            "total_details":{"amount_discount":0,"amount_tax":0,"amount_shipping":SHIPPING},
            "shipping_cost":{"amount_total":SHIPPING,"amount_tax":0},
            "metadata":meta, "customer_details":{"email":"sandbox@example.com"},
            "client_secret":"never-show-test-secret",
            "collected_information":{"shipping_details":{"name":"Synthetic recipient","address":ADDRESS}}}


class ReviewStripe:
    webhook=KEY
    def __init__(self):
        self.sessions={SID:paid_session(),JID:paid_session(JID,[JACKET,HAT])}
        self.writes=[]
        self.reads=0
    def connected(self):return True
    def review_page(self, after=None):
        self.reads+=1
        return deepcopy(list(self.sessions.values())),False
    def call(self,method,path,fields=None,key=None):
        sid=path.rsplit("/",1)[-1]
        if method=="POST":
            assert set(fields)=={"metadata"}
            self.writes.append(deepcopy(fields["metadata"]))
            self.sessions[sid]["metadata"].update(fields["metadata"])
        return deepcopy(self.sessions[sid])


class HatRenderer:
    def __init__(self):
        self.calls=[]
        self.variant=888
        self.costs={"currency":"USD","subtotal":12,"shipping":4.69,"total":16.69}
    def review_template(self):
        self.calls.append(("GET", "/product-templates/112524645", None))
        return 112524645, {"M":10879}
    def remote(self, method, path, body=None):
        self.calls.append((method,path,body))
        if (method,path)==("POST","/orders/estimate-costs"):
            return {"costs":deepcopy(self.costs)}
        if method!="GET" or path!="/store/products/@6b2967b4a1dbf2":
            raise AssertionError("Never dispatch an actual order")
        return {"sync_product":{"external_id":"6b2967b4a1dbf2"},
                "sync_variants":[{"id":self.variant,"variant_id":101,"synced":True,
                                  "external_id":"6b2967b4a1dc75"}]}


def signed_review_event(sid=SID, *, live=False, kind="checkout.session.completed"):
    tick = int(time.time())
    raw = json.dumps({"id":"evt_test_owner_auto","object":"event","type":kind,"livemode":live,
                      "data":{"object":{"id":sid,"metadata":{"sc_mode":MARKER}}}}).encode()
    sig = hmac.new(KEY.encode(),str(tick).encode()+b"."+raw,hashlib.sha256).hexdigest()
    return raw, f"t={tick},v1={sig}"


def auth(user="chris",password=None):
    if password is None:password=OWNER["SHOP_OWNER_"+user.upper()+"_PASSWORD"]
    return "Basic "+base64.b64encode((user+":"+password).encode()).decode()


class OwnerReviewTests(unittest.TestCase):
    def setUp(self):
        self.stripe=ReviewStripe();self.renderer=HatRenderer()
        self.checkout=Checkout(self.renderer,self.stripe,shipping_form=True)
        self.owner=OwnerReview(self.checkout,self.renderer,OWNER,clock=lambda:1798060100)
        self.app=application_factory(self.renderer,self.checkout,owner=self.owner)
    def call(self,method="GET",credentials=None,fields=None,origin=ORIGIN,query="",app=None):
        raw=urlencode(fields or {}).encode()
        env={"REQUEST_METHOD":method,"PATH_INFO":PATH,"HTTP_ORIGIN":origin,
             "QUERY_STRING":query,"CONTENT_TYPE":"application/x-www-form-urlencoded",
             "CONTENT_LENGTH":str(len(raw)),"wsgi.input":io.BytesIO(raw)}
        if credentials:env["HTTP_AUTHORIZATION"]=credentials
        status=[]
        body=b"".join((app or self.app)(env,lambda s,h:status.append((s,dict(h))))).decode()
        return int(status[0][0].split()[0]),status[0][1],body
    def submit(self, action, sid=SID, user="chris", **kwargs):
        fields={"sid":sid,"action":action,"csrf":self.owner.csrf(user,sid,action)}
        fields.update(kwargs.pop("fields",{}))
        return self.call("POST",credentials=auth(user),fields=fields,**kwargs)
    def test_disabled_requires_distinct_strong_credentials(self):
        for cfg in ({},{"SHOP_OWNER_CHRIS_PASSWORD":"weak"},
                    {"SHOP_OWNER_CHRIS_PASSWORD":"x"*11},
                    {"SHOP_OWNER_CHRIS_PASSWORD":"x"*129},
                    {"SHOP_OWNER_CHRIS_PASSWORD":"x"*11+" "},
                    {"SHOP_OWNER_CHRIS_PASSWORD":"x"*40,"SHOP_OWNER_JENNIFER_PASSWORD":"x"*40}):
            owner=OwnerReview(self.checkout,self.renderer,cfg)
            app=application_factory(self.renderer,self.checkout,owner=owner)
            self.assertEqual(self.call(credentials=auth(),app=app)[0],404)
        self.assertEqual(self.stripe.reads,0)
    def test_twelve_character_sandbox_password_accepts_punctuation(self):
        password = "TestOnly!9_A"  # fictional fixture, exactly 12 characters
        self.assertEqual(len(password),12)
        owner=OwnerReview(self.checkout,self.renderer,{"SHOP_OWNER_CHRIS_PASSWORD":password})
        app=application_factory(self.renderer,self.checkout,owner=owner)
        self.assertEqual(self.call(app=app)[0],401)
        self.assertEqual(self.call(credentials=auth(password=password),app=app)[0],200)
        self.assertEqual(self.call(credentials=auth(password=password[:-1]),app=app)[0],401)
    def test_access_control_and_no_private_data_leak(self):
        code,headers,body=self.call()
        self.assertEqual(code,401)
        self.assertIn("WWW-Authenticate",headers)
        self.assertEqual(self.call(credentials=auth(password="invalid"))[0],401)
        self.assertEqual(self.stripe.reads,0)
        code,headers,body=self.call(credentials=auth(),origin="https://steelcrownhistoricalfencing.com")
        self.assertEqual(code,200)
        self.assertEqual(headers["Cache-Control"],"no-store, private")
        self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
        self.assertNotIn("Access-Control-Allow-Origin",headers)
        for private in ("Synthetic recipient","100 Example Street","sandbox@example.com",
                        "never-show-test-secret",OWNER["SHOP_OWNER_CHRIS_PASSWORD"]):
            self.assertNotIn(private,body)
        self.assertIn("Jacket production artwork required",body)
        self.assertIn("Run sandbox processing",body)
        self.assertIn("SANDBOX",body)
        self.assertIn("$24.19",body)
        self.assertNotIn("Shipping notification preview",body)
    def test_tracking_parameter_ignored_only_on_authenticated_get(self):
        query="utm_source=chatgpt.com"
        self.assertEqual(self.call(query=query)[0],401)
        code,headers,body=self.call(credentials=auth(),query=query)
        self.assertEqual(code,200)
        self.assertIn("Run sandbox processing",body)
        self.assertNotIn("chatgpt.com",body)
        self.assertNotIn("utm_source",body)
        self.assertEqual(self.call(credentials=auth(),query=query+"&notice=draft_ready")[0],200)
        for invalid in (query+"&utm_source=",query+"&unexpected=1",
                        "after=abc&after=def", "utm_source="+"a"*2048):
            self.assertEqual(self.call(credentials=auth(),query=invalid)[0],400)
        self.assertEqual(self.stripe.writes,[])
    def test_origin_csrf_and_invalid_action_fail_closed(self):
        self.assertEqual(self.submit("prepare",origin="https://evil.invalid")[0],403)
        self.assertEqual(self.submit("prepare",fields={"csrf":"bad"})[0],403)
        self.assertEqual(self.submit("prepare",fields={"action":"actual_order"})[0],403)
        self.assertEqual(self.submit("approve")[0],409)
        self.assertEqual(self.stripe.writes,[])
        self.assertEqual(self.renderer.calls,[])
    def test_paid_webhook_automatically_processes_standard_order_once(self):
        meta=self.stripe.sessions[SID]["metadata"]
        for key in ("sc_test_recorded","sc_fulfillment","sc_draft_ref"):
            meta.pop(key)
        raw,sig=signed_review_event()
        with self.assertRaises(CheckoutError):
            self.checkout.webhook(raw,"invalid")
        self.assertEqual(self.stripe.writes,[])
        self.assertEqual(self.checkout.webhook(raw,sig),{"received":True})
        self.assertEqual(self.checkout.webhook(raw,sig),{"received":True})
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_ready")
        self.assertEqual(len(self.stripe.writes),2) # payment marker + one simulation
        self.assertEqual(len(self.renderer.calls),2)
        self.assertEqual(self.renderer.calls[-1][:2],("POST","/orders/estimate-costs"))
        fields=self.stripe.writes[-1]
        self.assertEqual(fields["sc_cost_state"],"positive")
        self.assertEqual(fields["sc_cost_total"],"1669")
        self.assertEqual(fields["sc_review_auto_by"],"automatic")
        self.assertNotIn(ADDRESS["line1"], str(fields))
        self.assertNotIn("sandbox@example.com", str(fields))
        _,_,body=self.call(credentials=auth())
        self.assertIn("Automatically processed (sandbox)",body)
        self.assertIn("Processed",body)
        self.assertIn("Estimated fulfillment costs",body)
        self.assertIn("$16.69",body)
        self.assertIn("$7.50",body)
        self.assertNotIn("Run sandbox processing",body)
        self.assertNotIn("Shipping notification preview",body)
        self.assertNotIn("Simulate owner approval",body)
        restored=OwnerReview(self.checkout,self.renderer,OWNER)
        self.assertEqual(restored.auto_process(SID),"auto_ready")
        self.assertEqual(len(self.stripe.writes),2)

    def test_checkout_return_recovers_missing_webhook_and_late_event_is_idempotent(self):
        token="a"*64
        meta=self.stripe.sessions[SID]["metadata"]
        meta["sc_access"]=digest(token)
        for key in ("sc_test_recorded","sc_fulfillment","sc_draft_ref"):
            meta.pop(key)
        with self.assertRaises(CheckoutError):
            self.checkout.status({"session_id":SID,"access_token":"b"*64})
        self.assertEqual(self.stripe.writes,[])
        self.assertTrue(self.checkout.status({"session_id":SID,"access_token":token})["recorded"])
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_ready")
        self.assertEqual(len(self.stripe.writes),2)
        self.checkout.webhook(*signed_review_event())
        self.checkout.status({"session_id":SID,"access_token":token})
        self.assertEqual(len(self.stripe.writes),2)
        self.assertEqual(len(self.renderer.calls),2)

    def test_checkout_return_cannot_recover_incorrect_shipping_or_live_session(self):
        token="a"*64
        session=self.stripe.sessions[SID]
        session["metadata"]["sc_access"]=digest(token)
        session["metadata"].pop("sc_test_recorded")
        session["metadata"]["sc_shipping_hash"]="bad"
        with self.assertRaises(CheckoutError):
            self.checkout.status({"session_id":SID,"access_token":token})
        session["metadata"]["sc_shipping_hash"]=address_hash(KEY,SID,ADDRESS)
        session["livemode"]=True
        with self.assertRaises(CheckoutError):
            self.checkout.status({"session_id":SID,"access_token":token})
        self.assertEqual(self.stripe.writes,[])
        self.assertEqual(self.renderer.calls,[])

    def test_checkout_return_blocks_personalized_mixed_order(self):
        token="a"*64
        meta=self.stripe.sessions[JID]["metadata"]
        meta["sc_access"]=digest(token)
        for key in ("sc_test_recorded","sc_fulfillment","sc_draft_ref"):
            meta.pop(key)
        self.assertTrue(self.checkout.status({"session_id":JID,"access_token":token})["recorded"])
        self.assertEqual(verified_state(self.stripe.sessions[JID],KEY),"blocked")
        self.assertEqual(len(self.stripe.writes),1)
        self.assertEqual(self.renderer.calls,[])

    def test_checkout_return_reports_recorded_payment_even_if_review_provider_fails(self):
        token="a"*64
        meta=self.stripe.sessions[SID]["metadata"]
        meta["sc_access"]=digest(token)
        for key in ("sc_test_recorded","sc_fulfillment","sc_draft_ref"):
            meta.pop(key)
        original=self.renderer.remote
        self.renderer.remote=Mock(side_effect=RuntimeError("private provider failure"))
        result=self.checkout.status({"session_id":SID,"access_token":token})
        self.assertTrue(result["recorded"])
        self.assertTrue(result["paid"])
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_error")
        self.renderer.remote=original
        self.checkout.webhook(*signed_review_event())
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_ready")

    def test_checkout_return_does_not_reopen_an_owner_hold(self):
        token="a"*64
        self.stripe.sessions[SID]["metadata"]["sc_access"]=digest(token)
        self.assertEqual(self.submit("hold")[0],303)
        self.assertTrue(self.checkout.status({"session_id":SID,"access_token":token})["recorded"])
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"held")
        self.assertEqual(self.renderer.calls,[])

    def test_unnamed_jacket_and_hat_auto_mixed(self):
        self.stripe.sessions[SID]=paid_session(SID,[{**JACKET,"name":"","preview_id":""},HAT])
        self.checkout.webhook(*signed_review_event())
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_ready")
        self.assertEqual(self.renderer.calls[-1][:2],("POST","/orders/estimate-costs"))
        self.assertEqual(len(self.renderer.calls),3)
        self.assertEqual(self.renderer.calls[-1][2]["items"],[{"product_template_id":112524645,"variant_id":10879,"quantity":1},{"sync_variant_id":888,"quantity":1}])

    def test_readonly_quote_omits_contact_information_and_never_order_id(self):
        self.checkout.webhook(*signed_review_event())
        method,path,payload=self.renderer.calls[-1]
        self.assertEqual((method,path),("POST","/orders/estimate-costs"))
        self.assertEqual(set(payload),{"recipient","shipping","items"})
        self.assertEqual(payload["recipient"]["name"],"Sandbox estimate")
        self.assertNotIn("email",payload["recipient"])
        self.assertNotIn("Synthetic recipient",str(payload))
        self.assertEqual(payload["recipient"]["address1"],ADDRESS["line1"])
        self.assertEqual(payload["items"],[{"sync_variant_id":888,"quantity":1}])
        self.assertEqual(payload["shipping"],"STANDARD")

    def test_quote_problem_never_invents_a_profit_or_dispatches_an_order(self):
        original=self.renderer.remote
        cases=[({"currency":"USD","shipping":"5.00","total":"15.00"},"shipping_mismatch"),
               ({"currency":"USD","shipping":"4.69","total":"25.00"},"no_margin"),
               ({"currency":"EUR","shipping":"4.69","total":"12.00"},"unavailable"),
               ({"currency":"USD","shipping":"4.69","total":"NaN"},"unavailable")]
        for costs,expected in cases:
            self.stripe.sessions[SID]=paid_session()
            self.renderer.calls.clear()
            self.renderer.costs=costs
            self.checkout.webhook(*signed_review_event())
            meta=self.stripe.sessions[SID]["metadata"]
            self.assertEqual(meta["sc_cost_state"],expected)
            self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_ready")
            self.assertEqual(self.renderer.calls[-1][:2],("POST","/orders/estimate-costs"))
            _,_,body=self.call(credentials=auth())
            if expected=="shipping_mismatch":self.assertIn("Shipping estimate differs",body)
            elif expected=="no_margin":self.assertIn("-$0.81",body)
            else:self.assertIn("cost has not been verified",body)

    def test_new_order_cost_guard_stops_before_draft_and_can_recover(self):
        from cost_review import read_cost
        self.stripe.sessions[SID] = paid_session(price_version="v2")
        ledger = Mock()
        self.owner.sandbox_drafts = ledger
        cases = [
            {"currency":"USD","shipping":"4.69","total":"31.45"},
            {"currency":"USD","shipping":"5.09","total":"28.72"},
            {"currency":"USD","shipping":"4.69","total":"NaN"},
        ]
        for costs in cases:
            self.stripe.sessions[SID] = paid_session(price_version="v2")
            self.renderer.costs = costs
            self.checkout.webhook(*signed_review_event())
            self.assertEqual(verified_state(self.stripe.sessions[SID], KEY), "auto_error")
            self.assertEqual(self.stripe.sessions[SID]["metadata"]["sc_review_auto_error"], "cost")
            ledger.process.assert_not_called()
            self.checkout.webhook(*signed_review_event())
            _,_,body = self.call(credentials=auth())
            self.assertIn("Fulfillment simulation stopped", body)
        self.assertEqual(self.submit("prepare")[0],409)
        self.owner.sandbox_drafts = None
        self.renderer.costs = {"currency":"USD","shipping":"4.69","total":"28.72"}
        self.assertEqual(self.submit("auto")[0],303)
        self.assertEqual(verified_state(self.stripe.sessions[SID], KEY), "auto_ready")
        self.assertGreater(read_cost(self.stripe.sessions[SID], KEY)["after_card_fee"], 0)

    def test_transport_rejects_all_actual_order_paths(self):
        from server import printful, ApiError
        with patch("server.urlopen") as network:
            for method,path in (("POST","/orders"),("POST","/orders?confirm=false"),
                                ("POST","/orders/123/confirm"),("PUT","/orders/123"),
                                ("DELETE","/orders/123")):
                with self.assertRaises(ApiError):printful(method,path,{})
            network.assert_not_called()

    def test_binary_float_artifacts_not_subcent_or_nonfinite_values(self):
        from cost_review import cents
        self.assertEqual(cents(4.690000000000001), 469)
        self.assertEqual(cents(16.690000000000005), 1669)
        for value in (4.691, 4.695, "4.690", -0.01, float("inf"), float("nan"), True, 1e10):
            with self.subTest(value=value), self.assertRaises(ValueError):
                cents(value)

    def test_detailed_cost_exception_and_card_fee(self):
        from cost_review import read_cost, needs_attention
        self.renderer.costs = {"currency":"USD", "subtotal":18.05,
            "shipping":4.690000000000001, "digitization":0.0, "tax":1.05, "total":23.79}
        self.checkout.webhook(*signed_review_event())
        cost = read_cost(self.stripe.sessions[SID], KEY)
        self.assertEqual(cost["state"], "positive")
        self.assertEqual(cost["breakdown"], {"subtotal":1805,"digitization":0,"tax":105})
        self.assertEqual(cost["card_fee_estimate"], 100)
        self.assertEqual(cost["after_card_fee"], -60)
        self.assertTrue(needs_attention(cost))
        _,_,body=self.call(credentials=auth())
        self.assertIn("Sandbox processed · cost review required", body)
        self.assertIn("Needs attention", body)
        self.assertIn("Estimated contribution after card fee: <strong>-$0.60", body)
        self.assertIn("Printful tax: $1.05", body)
        self.assertIn("Digitization: $0.00", body)
        self.stripe.sessions[SID]["metadata"]["sc_cost_breakdown"] = "{}"
        self.assertEqual(read_cost(self.stripe.sessions[SID],KEY)["state"],"not_checked")

    def test_original_cost_signature_remains_valid(self):
        from cost_review import signature, read_cost
        meta = self.stripe.sessions[SID]["metadata"]
        fields = {"sc_cost_state":"positive", "sc_cost_total":"1669",
            "sc_cost_shipping":"469", "sc_cost_at":"1798060100"}
        fields["sc_cost_sig"] = signature(SID,fields,KEY)
        meta.update(fields)
        cost = read_cost(self.stripe.sessions[SID], KEY)
        self.assertEqual(cost["state"],"positive")
        self.assertEqual(cost["after_card_fee"],650)
        self.assertEqual(cost["breakdown"],{})

    def test_quote_scope_failure_and_tampered_metadata(self):
        original=self.renderer.remote
        def remote(method,path,body=None):
            if path=="/orders/estimate-costs":
                raise RuntimeError("private scope details")
            return original(method,path,body)
        self.renderer.remote=remote
        self.checkout.webhook(*signed_review_event())
        self.assertEqual(self.stripe.sessions[SID]["metadata"]["sc_cost_state"],"unavailable")
        self.assertNotIn("private scope details",str(self.stripe.writes))
        _,_,body=self.call(credentials=auth())
        self.assertIn("cost has not been verified",body)
        # Must not trust altered provider estimate metadata.
        self.stripe.sessions[SID]=paid_session()
        self.renderer.remote=original
        self.checkout.webhook(*signed_review_event())
        self.stripe.sessions[SID]["metadata"]["sc_cost_total"]="1"
        _,_,body=self.call(credentials=auth())
        self.assertIn("cost has not been verified",body)
        self.assertNotIn("$0.01",body)

    def test_refresh_cost_on_existing_sandbox_draft_without_reprocessing(self):
        self.renderer.costs={"currency":"USD","shipping":"4.69","total":"NaN"}
        self.checkout.webhook(*signed_review_event())
        meta=self.stripe.sessions[SID]["metadata"]
        self.assertEqual(meta["sc_cost_state"],"unavailable")
        fingerprint=meta["sc_review_hash"]
        # Refresh is visible only on a processed standard order.
        _,_,body=self.call(credentials=auth())
        self.assertEqual(body.count("Refresh cost estimate"),1)
        self.renderer.costs={"currency":"USD","shipping":"4.69","total":"16.69"}
        self.renderer.calls.clear()
        with patch.object(self.owner,"local_drafts",side_effect=AssertionError("Do not create another receipt")):
            code,headers,_=self.submit("recheck_cost")
        self.assertEqual(code,303)
        self.assertIn("notice=cost_checked",headers["Location"])
        self.assertEqual(meta["sc_cost_state"],"positive")
        self.assertEqual(meta["sc_review_hash"],fingerprint)
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_ready")
        self.assertEqual([c[:2] for c in self.renderer.calls],[
            ("GET","/store/products/@6b2967b4a1dbf2"),("POST","/orders/estimate-costs")])
        self.assertNotIn("sc_review_state",self.stripe.writes[-1])
        self.assertEqual(self.submit("recheck_cost",sid=JID)[0],409)
        # A change in the synced provider ID invalidates the reviewed draft.
        self.renderer.variant=999
        self.renderer.calls.clear()
        self.assertEqual(self.submit("recheck_cost")[0],409)
        self.assertEqual([c[:2] for c in self.renderer.calls],[("GET","/store/products/@6b2967b4a1dbf2")])
        self.assertEqual(meta["sc_cost_state"],"positive")
        self.assertEqual(self.submit("recheck_cost",fields={"csrf":"invalid"})[0],403)

    def test_refresh_cost_rejects_missing_local_receipt(self):
        self.checkout.webhook(*signed_review_event())
        self.stripe.sessions[SID]["metadata"]["sc_review_ledger"]="simulated_v1"
        self.renderer.calls.clear()
        self.assertEqual(self.submit("recheck_cost")[0],409)
        self.assertEqual(self.renderer.calls,[])
        _,_,body=self.call(credentials=auth())
        self.assertNotIn("Refresh cost estimate",body)

    def test_named_mixed_and_owner_hold_never_auto_process(self):
        self.checkout.webhook(*signed_review_event(JID))
        self.assertEqual(verified_state(self.stripe.sessions[JID],KEY),"blocked")
        self.assertEqual(self.submit("auto",JID)[0],409)
        self.assertEqual(self.submit("hold")[0],303)
        self.checkout.webhook(*signed_review_event())
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"held")
        self.assertEqual(self.renderer.calls,[])
        self.assertEqual(len(self.stripe.writes),1)
        self.assertEqual(self.submit("auto")[0],303)
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_ready")

    def test_mapping_error_only_retried_by_owner(self):
        original=self.renderer.remote
        self.renderer.remote=Mock(return_value={"sync_product":{}})
        self.checkout.webhook(*signed_review_event())
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_error")
        self.checkout.webhook(*signed_review_event())
        self.assertEqual(self.renderer.remote.call_count,1)
        self.assertEqual(len(self.stripe.writes),1)
        _,_,body=self.call(credentials=auth())
        self.assertIn("Retry sandbox processing",body)
        self.renderer.remote=original
        self.assertEqual(self.submit("auto")[0],303)
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_ready")

    def test_transient_provider_failure_retried_by_stripe(self):
        original=self.renderer.remote
        self.renderer.remote=Mock(side_effect=RuntimeError("private upstream error"))
        with self.assertRaisesRegex(CheckoutError,"will be retried"):
            self.checkout.webhook(*signed_review_event())
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_error")
        self.assertNotIn("private upstream error",str(self.stripe.writes))
        self.renderer.remote=original
        self.checkout.webhook(*signed_review_event())
        self.checkout.webhook(*signed_review_event())
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_ready")
        self.assertEqual(len(self.stripe.writes),2)

    def test_unpaid_bad_amount_live_or_failed_event_cannot_auto_process(self):
        for kind in ("checkout.session.async_payment_failed","checkout.session.expired"):
            self.checkout.webhook(*signed_review_event(kind=kind))
        for field in ("amount_total","livemode","payment_status"):
            self.stripe.sessions[SID]=paid_session()
            if field=="amount_total":self.stripe.sessions[SID][field]+=1
            elif field=="livemode":self.stripe.sessions[SID][field]=True
            else:self.stripe.sessions[SID][field]="unpaid"
            try:self.checkout.webhook(*signed_review_event())
            except CheckoutError:pass
        self.stripe.sessions[SID]=paid_session()
        with self.assertRaises(CheckoutError):
            self.checkout.webhook(*signed_review_event(live=True))
        self.assertEqual(self.stripe.writes,[])
        self.assertEqual(self.renderer.calls,[])

    def test_owner_legacy_recovery_one_click_and_csrf(self):
        self.assertEqual(self.submit("prepare")[0],303)
        self.assertEqual(self.submit("auto",fields={"csrf":"bad"})[0],403)
        self.assertEqual(self.submit("auto")[0],303)
        self.assertEqual(self.submit("auto")[0],303)
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"auto_ready")
        self.assertEqual(len(self.stripe.writes),2)

    def test_existing_completed_order_never_overwritten(self):
        self.assertEqual(self.submit("prepare")[0],303)
        self.assertEqual(self.submit("approve")[0],303)
        self.assertEqual(self.submit("ship")[0],303)
        self.checkout.webhook(*signed_review_event())
        self.assertEqual(verified_state(self.stripe.sessions[SID],KEY),"shipped")
        self.assertEqual(len(self.stripe.writes),3)
    def test_complete_simulated_workflow_is_durable_and_replay_safe(self):
        self.assertEqual(self.submit("prepare")[0],303)
        self.assertEqual(self.submit("prepare")[0],303)
        self.assertEqual(len(self.stripe.writes),1)
        self.assertEqual(self.submit("approve",user="jennifer")[0],303)
        self.assertEqual(self.submit("approve",user="jennifer")[0],303)
        self.assertEqual(self.submit("ship")[0],303)
        self.assertEqual(self.submit("ship")[0],303)
        self.assertEqual(len(self.stripe.writes),3)
        review=OwnerReview(self.checkout,self.renderer,OWNER)
        restored=application_factory(self.renderer,self.checkout,owner=review)
        code,_,body=self.call(credentials=auth(),app=restored)
        self.assertEqual(code,200)
        self.assertIn("Shipment simulated",body)
        self.assertIn("Jennifer",body)
        self.assertIn("Shipping notification preview",body)
        self.assertTrue(all(call[0]=="GET" for call in self.renderer.calls))
        for fields in self.stripe.writes:
            self.assertNotIn(ADDRESS["line1"],str(fields))
            self.assertNotIn("sandbox@example.com",str(fields))
    def test_hold_and_drift_prevents_approval(self):
        self.assertEqual(self.submit("prepare")[0],303)
        self.renderer.variant=999
        self.assertEqual(self.submit("approve")[0],409)
        self.assertEqual(self.submit("hold")[0],303)
        self.assertEqual(self.submit("prepare")[0],303)
        self.assertEqual(self.submit("approve")[0],303)
    def test_jacket_and_mixed_orders_blocked(self):
        for action in ("prepare","hold","approve","ship"):
            self.assertEqual(self.submit(action,JID)[0],409)
        self.assertEqual(self.stripe.writes,[])
        self.assertEqual(self.renderer.calls,[])
    def test_invalid_or_unrecorded_payment_and_tampering_blocked(self):
        for field in ("amount_total","livemode","payment_status","metadata"):
            session=paid_session()
            if field=="metadata":session[field]["sc_test_recorded"]="0"
            elif field=="amount_total":session[field]+=10
            elif field=="livemode":session[field]=True
            else:session[field]="unpaid"
            self.stripe.sessions[SID]=session
            self.assertNotEqual(self.submit("prepare")[0],303)
        self.assertEqual(self.stripe.writes,[])
        self.assertEqual(self.renderer.calls,[])
    def test_provider_failure_never_changes_state(self):
        self.renderer.remote=Mock(side_effect=RuntimeError("sensitive provider internals"))
        code,_,body=self.submit("prepare")
        self.assertEqual(code,502)
        self.assertNotIn("sensitive provider internals",body)
        self.assertEqual(self.stripe.writes,[])
    def test_missing_origin_rejected_and_auth_rate_limited(self):
        self.assertEqual(self.submit("prepare",origin="")[0],403)
        for _ in range(12):self.assertEqual(self.call(credentials=auth(password="invalid"))[0],401)
        self.assertEqual(self.call(credentials=auth())[0],429)
        self.assertEqual(self.stripe.reads,0)
    def test_pure_draft_request_explicitly_never_confirms_or_updates(self):
        from fulfillment import draft_review
        plan=draft_review(self.stripe.sessions[SID],KEY,self.renderer)
        request=draft_request(plan)
        self.assertEqual(request["path"],"/orders?confirm=false&update_existing=false")
        self.assertEqual(request["payload"]["items"],[{"sync_variant_id":888,"quantity":1}])
        self.assertEqual(request["payload"]["external_id"],"sc-"+digest(SID)[:24])
        self.assertEqual(len(self.renderer.calls),1)
    def test_unnamed_jacket_uses_saved_template_not_preview_art(self):
        from fulfillment import draft_review
        self.stripe.sessions[SID]=paid_session(SID,[{**JACKET,"name":"","preview_id":""},HAT])
        plan=draft_review(self.stripe.sessions[SID],KEY,self.renderer)
        request=draft_request(plan)
        self.assertEqual(plan["state"],"template_art_review_required")
        self.assertEqual(request["payload"]["items"],[
            {"product_template_id":112524645,"variant_id":10879,"quantity":1},
            {"sync_variant_id":888,"quantity":1}])
        self.assertEqual(self.submit("prepare")[0],303)
        self.assertEqual(self.submit("approve")[0],303)
        self.assertTrue(all(call[0]=="GET" for call in self.renderer.calls))
    def test_template_revision_and_variant_are_verified_fresh(self):
        from server import Renderer, ApiError, TEMPLATE_ID, TEMPLATE_REVISION, BOMBER_PRODUCT_ID, BOMBER_VARIANTS
        data={"id":TEMPLATE_ID,"product_id":BOMBER_PRODUCT_ID,"updated_at":TEMPLATE_REVISION,
              "available_variant_ids":[BOMBER_VARIANTS["M"]]}
        remote=Mock(return_value=data)
        renderer=Renderer(remote)
        self.assertEqual(renderer.review_template(),(TEMPLATE_ID,{"M":BOMBER_VARIANTS["M"]}))
        data["updated_at"]+=1
        with self.assertRaises(ApiError):renderer.review_template()
        self.assertEqual(remote.call_count,2)
    def test_stripe_adapter_list_is_paginated_and_test_only(self):
        env={"STRIPE_TEST_SECRET_KEY":"rk_test_"+"a"*40,
             "STRIPE_TEST_PUBLISHABLE_KEY":"pk_test_"+"b"*40,
             "STRIPE_TEST_WEBHOOK_SECRET":KEY,
             "STRIPE_TEST_JACKET_PRICE_ID":"price_abcdefghijk",
             "STRIPE_TEST_HAT_PRICE_ID":"price_lmnopqrstuvwxyz"}
        with patch("checkout.stripe_sdk.StripeClient") as factory:
            client=factory.return_value
            result=client.v1.checkout.sessions.list.return_value.to_dict
            result.return_value={"data":[paid_session()],"has_more":True}
            adapter=StripeTest(env)
            data,more=adapter.review_page(SID)
            self.assertEqual(data[0]["id"],SID)
            self.assertTrue(more)
            client.v1.checkout.sessions.list.assert_called_once_with(
                {"status":"complete","limit":25,"starting_after":SID})
            result.return_value={"data":[{**paid_session(),"livemode":True}],"has_more":False}
            with self.assertRaises(CheckoutError):adapter.review_page()
            with self.assertRaises(CheckoutError):adapter.review_page("cs_live_invalid")

if __name__=="__main__":unittest.main()
