"""Production adapter contract tests with a synthetic provider (no network)."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError
from io import BytesIO
import json

from draft_ledger import DraftLedger, LookupUnavailable
from production_preflight import ProductionHold
from live_catalog import Approved, LiveCatalog, design_signature
from production_orders import PrintfulProduction, ProductionWorker, VerifiedPlan, CREATE, ORDER_ACCESS
from test_production_preflight import example

SID = "cs_live_syntheticnotarealorder"
ART = {"files":[{"id":789,"type":"embroidery_front","hash":"a"*32,"status":"ok"}],
       "options":[{"id":"embroidery_type","value":"flat"},{"id":"thread_colors","value":["#ffffff"]}]}
HATS = [{"product":"dad-hat","variant":"Black","name":"","quantity":1}]


def held_hat(sent):
    """A hat as Printful returns it in an order: only the options that were sent
    keep their values, and colors come back in capitals (seen December 2026)."""
    values={o["id"]:o["value"] for o in sent.get("options",[])}
    def value(old):
        new=values.get(old["id"],[] if isinstance(old["value"],list) else old["value"])
        return [v.upper() for v in new] if isinstance(new,list) else new
    return {**deepcopy(ART),"options":[{"id":o["id"],"value":value(o)} for o in ART["options"]],
            "sync_variant_id":sent["sync_variant_id"],"variant_id":6789,"quantity":sent["quantity"],"out_of_stock":False,"discontinued":False}


class FakePrintful:
    store="123"
    def __init__(self):
        self.catalog={"sync_product":{"external_id":"6b2967b4a1dbf2"},
               "sync_variants":[{**deepcopy(ART),"external_id":"6b2967b4a1dc75",
                  "id":12345,"variant_id":6789,"synced":True,"is_ignored":False,
                  "availability_status":"active"}]}
        self.order=None
        self.creates=0
        self.confirms=0
        self.estimate_cost={"currency":"USD","total":"27.00","shipping":"5.09"}
        self.final_cost=deepcopy(self.estimate_cost)
        self.create_timeout=False
        self.confirm_timeout=False
        self.skip_creation=False
        self.skip_confirmation=False

    def product(self,path):return deepcopy(self.catalog)
    def lookup(self,_):return deepcopy(self.order)
    def estimate(self,_):return {"costs":deepcopy(self.estimate_cost)}
    def create(self,payload):
        self.creates+=1
        if not self.skip_creation:
            self.order={**deepcopy(payload),"id":900,"store":123,"status":"draft","needs_approval":False,
                     "is_sample":False,"not_synced":False,"has_discontinued_items":False,
                     "items":[held_hat(x) if "sync_variant_id" in x else x for x in payload["items"]],
                     "costs":deepcopy(self.final_cost)}
        if self.create_timeout:
            raise LookupUnavailable()
    def confirm(self,pid):
        self.confirms+=1
        assert pid==900
        if not self.skip_confirmation:
            self.order["status"]="pending"
        if self.confirm_timeout:
            raise LookupUnavailable()


class WorkerTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db=DraftLedger(Path(temp.name))
        self.remote=FakePrintful()
        self.approval=LiveCatalog({},hats={"Black":Approved(12345,6789,design_signature(ART))})
        self.session=example()
        self.session["collected_information"]={"shipping_details":{"name":"Synthetic buyer",
            "address":{"line1":"100 Example Ave","line2":None,"city":"Belmont","state":"NC",
                            "postal_code":"28012","country":"US"}}}
        self.lines=deepcopy(HATS)

    def worker(self):
        return ProductionWorker(self.remote,self.db,self.approval,b"x"*32,
            lambda sid:VerifiedPlan(deepcopy(self.session),deepcopy(self.lines),"STANDARD",509),
            registration_verified=True)

    def test_success_and_replay(self):
        self.assertEqual(self.worker().process(SID),"submitted_verified")
        for _ in range(3):
            self.assertEqual(self.worker().process(SID),"submitted_verified")
        self.assertEqual((self.remote.creates,self.remote.confirms),(1,1))

    def test_ambiguous_create_and_confirm_reconcile_by_get(self):
        self.remote.create_timeout=True
        self.remote.confirm_timeout=True
        self.assertEqual(self.worker().process(SID),"submitted_verified")
        self.assertEqual(self.worker().process(SID),"submitted_verified")
        self.assertEqual((self.remote.creates,self.remote.confirms),(1,1))

    def test_lost_thread_colors_are_never_confirmed(self):
        create=self.remote.create
        def forgetful(payload):
            create({**payload,"items":[{k:v for k,v in x.items() if k!="options"} for x in payload["items"]]})
        self.remote.create=forgetful
        self.assertEqual(self.worker().process(SID),"review_required")
        self.assertEqual(self.remote.confirms,0)

    def test_missing_creation_never_repeats(self):
        self.remote.create_timeout=True
        self.remote.skip_creation=True
        self.assertEqual(self.worker().process(SID),"reconcile_required")
        self.assertEqual(self.worker().process(SID),"reconcile_required")
        self.assertEqual((self.remote.creates,self.remote.confirms),(1,0))

    def test_ambiguous_confirmation_never_repeats(self):
        self.remote.confirm_timeout=True
        self.remote.skip_confirmation=True
        self.assertEqual(self.worker().process(SID),"reconcile_required")
        self.assertEqual(self.worker().process(SID),"reconcile_required")
        self.assertEqual((self.remote.creates,self.remote.confirms),(1,1))

    def test_final_cost_rise_blocks_confirmation(self):
        self.remote.final_cost["total"]="34.00"
        with self.assertRaises(ProductionHold):
            self.worker().process(SID)
        self.assertEqual((self.remote.creates,self.remote.confirms),(1,0))

    def test_unpaid_sandbox_unapproved_and_missing_files_no_orders(self):
        with self.assertRaises(ProductionHold):self.worker().process("cs_test_notarealorder")
        self.session["payment_status"]="unpaid"
        with self.assertRaises(ProductionHold):self.worker().process(SID)
        self.session["payment_status"]="paid"
        self.remote.catalog["sync_variants"][0]["files"][0]["hash"]="b"*32
        with self.assertRaises(ProductionHold):self.worker().process(SID)
        self.remote.catalog["sync_variants"][0]["files"]=deepcopy(ART["files"])
        self.lines=[{"product":"team-jacket","variant":"M","name":"","quantity":1}]
        with self.assertRaises(ProductionHold):self.worker().process(SID)
        self.assertEqual((self.remote.creates,self.remote.confirms),(0,0))

    def test_provider_mutations_fail_closed(self):
        self.remote.final_cost["total"]="34.00"
        with self.assertRaises(ProductionHold):self.worker().process(SID)
        self.remote.order["costs"]["total"]="27.00"
        self.remote.order["recipient"]["address1"]="Different address"
        self.assertEqual(self.worker().process(SID),"review_required")
        self.assertEqual(self.remote.confirms,0)

    def test_estimate_loss_blocks_creation(self):
        self.remote.estimate_cost["total"]="34.00"
        with self.assertRaises(ProductionHold):self.worker().process(SID)
        self.assertEqual(self.remote.creates,0)

    def test_dispute_after_draft_blocks_confirmation(self):
        self.remote.final_cost["total"]="34.00"
        with self.assertRaises(ProductionHold):self.worker().process(SID)
        self.remote.order["costs"]["total"]="27.00"
        self.session["payment_intent"]["latest_charge"]["disputed"]=True
        with self.assertRaises(ProductionHold):self.worker().process(SID)
        self.assertEqual(self.remote.confirms,0)

    def test_existing_unclaimed_provider_draft_never_confirms(self):
        self.remote.order={"id":900,"status":"draft"}
        self.assertEqual(self.worker().process(SID),"review_required")
        self.assertEqual(self.remote.confirms,0)


class Response(BytesIO):
    status=200


class FakeOpener:
    def __init__(self):self.calls=[];self.error=None;self.list_response=b'{"code":200,"result":[]}'
    def open(self,req,timeout):
        self.calls.append((req.get_method(),req.full_url,req.data))
        if req.full_url.endswith(ORDER_ACCESS):
            if self.list_response is None:
                raise HTTPError(req.full_url,403,"",{},BytesIO(b"{}"))
            return Response(self.list_response)
        if self.error:raise self.error
        return Response(b'{"code":200,"result":{}}')


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.env={"SHOP_LIVE_FULFILLMENT":"enabled","PRINTFUL_PRODUCTION_STORE_ID":"123",
                  "PRINTFUL_PRODUCTION_TOKEN":"fictional_prod_token_for_contract_test"}
        self.opener=FakeOpener()
        self.client=PrintfulProduction(self.env,self.opener)

    def test_disable_no_transport_and_fixed_endpoints(self):
        with self.assertRaises(ProductionHold):PrintfulProduction({},self.opener)
        with self.assertRaises(ProductionHold):
            PrintfulProduction({**self.env,"PRINTFUL_ESTIMATE_TOKEN":self.env["PRINTFUL_PRODUCTION_TOKEN"]},self.opener)
        self.client.create({})
        self.client.confirm(900)
        self.assertEqual(self.opener.calls[0][1],"https://api.printful.com"+CREATE)
        self.assertEqual(self.opener.calls[1][1],"https://api.printful.com/orders/900/confirm")
        self.env["SHOP_LIVE_FULFILLMENT"]="paused"
        with self.assertRaises(ProductionHold):self.client.confirm(900)
        self.assertEqual(len(self.opener.calls),2)

    def test_auth_error_or_unrecognized_404_is_not_absence(self):
        for code,body in [(403,{}),(404,{"code":404,"error":{"reason":"NotFound","message":"Store not found"}})]:
            self.opener.error=HTTPError("https://api.printful.com/orders",code,"",{},BytesIO(json.dumps(body).encode()))
            with self.assertRaises(LookupUnavailable):self.client.lookup("sc-"+"a"*24)
        self.opener.error=HTTPError("https://api.printful.com/orders",404,"",{},BytesIO(
            b'{"code":404,"error":{"reason":"NotFound","message":"Order not found"}}'))
        self.assertIsNone(self.client.lookup("sc-"+"a"*24))

    def test_exact_documented_generic_404_requires_verified_order_access(self):
        def absent():
            self.opener.error=HTTPError("https://api.printful.com/orders",404,"",{},BytesIO(
                b'{"code":404,"result":"Not Found","error":{"reason":"NotFound","message":"Not Found"}}'))
        absent()
        self.assertIsNone(self.client.lookup("sc-"+"a"*24))
        self.assertEqual(self.opener.calls[-1][1],"https://api.printful.com"+ORDER_ACCESS)
        absent(); self.opener.list_response=None
        with self.assertRaises(LookupUnavailable):self.client.lookup("sc-"+"a"*24)
        absent(); self.opener.list_response=b'{"code":200,"result":[{"id":1,"store":999}]}'
        with self.assertRaises(LookupUnavailable):self.client.lookup("sc-"+"a"*24)



if __name__=="__main__":unittest.main()
