"""The saved Printful jacket proves size and stock; tests are synthetic."""
from unittest import TestCase

from production_preflight import ProductionHold
from standard_jacket import EXTERNAL_ID, FILES, PRODUCT_ID, VARIANTS, match_design, saved_item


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
        for size,(_,sid) in VARIANTS.items():
            self.assertEqual(saved_item(dict(variant=size,quantity=1),catalog()),dict(sync_variant_id=sid,quantity=1))
        for field,value in [("id",1),("width",1),("dpi",72),("status","waiting"),("type","unknown")]:
            v=variant("M");v["files"][0][field]=value
            self.assertFalse(match_design(v))

    def test_stock_price_and_identity(self):
        for change in (dict(availability_status="discontinued"),dict(retail_price="70.00"),dict(synced=False),dict(is_ignored=True),dict(variant_id=1)):
            c=catalog();c["sync_variants"][2].update(change)
            with self.assertRaises(ProductionHold):saved_item(dict(variant="M",quantity=1),c)
            saved_item(dict(variant="L",quantity=1),c)
        c=catalog();c["sync_product"]["external_id"]="other"
        with self.assertRaises(ProductionHold):saved_item(dict(variant="M",quantity=1),c)
