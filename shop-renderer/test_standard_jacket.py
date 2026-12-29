"""Standard jacket release uses real pinned synchronization; tests are synthetic."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock
from standard_jacket import (FILES,VARIANTS,PRODUCT_ID,EXTERNAL_ID,PRICE_ID,TAX_CODE,
                             match_design,jacket_quote,jacket_line,approved_jacket_items)
from production_payment import verify_paid_plan,sign_checkout_plan,JACKET_MARKER
from production_preflight import ProductionHold
from test_production_payment import fixtures,SECRET,SID,ADDRESS
from test_public_hats import PublicTests
from public_hats import JACKET_PATH,CHECKOUT_PATH
import re

def variant(size):
    vid,sid=VARIANTS[size]
    return dict(id=sid,sync_variant_id=sid,variant_id=vid,synced=True,is_ignored=False,
                availability_status="active",retail_price="69.00",quantity=1,out_of_stock=False,discontinued=False,
                files=[dict(type=p,id=fid,width=w,height=h,dpi=150,status="ok",hash=None)
                       for p,(fid,w,h) in FILES.items()],
                options=[dict(id="stitch_color",value="black"),dict(id="license_type",value=[])])
def catalog():
    return dict(sync_product=dict(id=PRODUCT_ID,external_id=EXTERNAL_ID),
                sync_variants=[variant(s) for s in VARIANTS])

class JacketContract(TestCase):
    def test_every_size_and_artwork_changes(self):
        for size,(vid,sid) in VARIANTS.items():
            quote=jacket_quote([jacket_line(size,1)])
            self.assertEqual(quote["total"],6900)
            self.assertEqual(approved_jacket_items(quote,catalog()),[dict(sync_variant_id=sid,quantity=1)])
            self.assertTrue(match_design(variant(size)))
        for field,value in [("id",1),("width",1),("dpi",72),("status","waiting"),("type","unknown")]:
            v=variant("M");v["files"][0][field]=value
            self.assertFalse(match_design(v))
    def test_personalization_never_uses_the_standard_product(self):
        named=jacket_line("M",1,"EXAMPLE","x"*32)
        with self.assertRaises(ProductionHold):approved_jacket_items(jacket_quote([named]),catalog())
        for bad in (jacket_line("M",1,"EXAMPLE"),jacket_line("M",1,"","x"*32)):
            with self.assertRaises(ProductionHold):jacket_quote([bad])
    def test_signed_live_jacket(self):
        session,items,price=fixtures()
        lines=[jacket_line("M",1)]
        session["metadata"]=sign_checkout_plan(SECRET,SID,PRICE_ID,lines,"STANDARD",869,ADDRESS)
        self.assertEqual(session["metadata"]["sc_live_mode"],JACKET_MARKER)
        session.update(amount_subtotal=6900,amount_total=8369)
        session["shipping_cost"].update(amount_subtotal=869,amount_tax=33,amount_total=902)
        session["total_details"]["amount_shipping"]=869
        price.update(id=PRICE_ID,unit_amount=6900)
        price["product"]["tax_code"]=TAX_CODE
        items["data"][0].update(quantity=1,price={"id":PRICE_ID,"livemode":True},
                amount_subtotal=6900,amount_total=7467)
        args=dict(secret=SECRET,expected_price=PRICE_ID,expected_tax_code=TAX_CODE,jacket=True)
        self.assertEqual(verify_paid_plan(session,items,price,**args).lines,lines)
        session["metadata"]["sc_live_lines"]=session["metadata"]["sc_live_lines"].replace('"M"','"L"')
        with self.assertRaises(ProductionHold):verify_paid_plan(session,items,price,**args)

class JacketPublicContract(PublicTests):
    def test_jacket_form_size_bound_and_gate(self):
        r,_=self.request(path=JACKET_PATH,query="size=M")
        self.assertTrue(r["status"].startswith("503"))
        self.env["SHOP_LIVE_PUBLIC_JACKETS"]="enabled"
        self.env["SHOP_LIVE_SELL_JACKETS"]="enabled"
        self.assertFalse(self.public.jacket_ready())  # no print files, no sale
        self.queue.worker.art=object()
        self.env["SHOP_LIVE_SELL_JACKETS"]="disabled"
        self.assertEqual((self.public.ready(),self.public.jacket_ready()),(True,False))
        self.env.update(SHOP_LIVE_SELL_JACKETS="enabled",SHOP_LIVE_PUBLIC_HATS="disabled")
        self.assertEqual((self.public.ready(),self.public.jacket_ready()),(False,True))
        self.env["SHOP_LIVE_PUBLIC_HATS"]="enabled"
        r,b=self.request(path=JACKET_PATH,query="size=M&quantity=1")
        self.assertTrue(r["status"].startswith("200"),b)
        self.assertIn("$69.00",b)
        token=re.search(r'name="csrf" value="([^"]+)"',b)[1]
        fields={**self.fields,"csrf":token,"color":"Jacket:M"}
        r,b=self.request(path=JACKET_PATH,method="POST",fields={**fields,"color":"Jacket:L"})
        self.assertTrue(r["status"].startswith("403"),b)
        r,b=self.request(path=CHECKOUT_PATH,method="POST",fields={**fields,"color":"Black"})
        self.assertTrue(r["status"].startswith("403"),b)
        r,b=self.request(path=JACKET_PATH,method="POST",fields=fields)
        self.assertTrue(r["status"].startswith("200"),b)
        self.assertEqual(self.producer.return_value.create.call_args.args[0],[jacket_line("M",1)])
