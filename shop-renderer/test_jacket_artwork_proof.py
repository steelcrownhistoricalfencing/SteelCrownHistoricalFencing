import copy
import hashlib
import io
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
from checkout import CheckoutError
from jacket_artwork_proof import (
    PANEL_SPECS, PLACEMENT_IDS, TEMPLATE_ID, TEMPLATE_REVISION, VARIANTS,
    build_proof, front_candidate, solid_black_candidate, verify_specs,
)

def png(im):
    buffer = io.BytesIO()
    im.save(buffer, "PNG")
    return buffer.getvalue()


class JacketArtworkProofTests(unittest.TestCase):
    def setUp(self):
        self.template = {"id": TEMPLATE_ID, "updated_at": TEMPLATE_REVISION,
                         "product_id":390,"available_variant_ids":list(VARIANTS)}
        self.specs = {"printfiles":[{"printfile_id":file_id,"width":PANEL_SPECS[p][0],
                    "height":PANEL_SPECS[p][1],"dpi":150}
                    for p,file_id in (("front",204),("details",205),("label_inside",64))],
                    "variant_printfiles":[{"variant_id":v,"placements":dict(PLACEMENT_IDS)}
                                           for v in VARIANTS]}

    def test_validates_all_seven_native_sizes_and_placements(self):
        self.assertTrue(verify_specs(self.template, self.specs))
        for mutate in (lambda t,p: t.update(updated_at=0),
                       lambda t,p: t["available_variant_ids"].pop(),
                       lambda t,p: p["variant_printfiles"][-1]["placements"].pop("details"),
                       lambda t,p: p["printfiles"][0].update(width=2000),
                       lambda t,p: p["printfiles"][1].update(dpi=72)):
            t,p=copy.deepcopy((self.template,self.specs))
            mutate(t,p)
            with self.assertRaises(CheckoutError):
                verify_specs(t,p)

    def test_front_uses_original_not_enlarged_reference(self):
        original = Image.new("RGBA",(3000,2143))
        ImageDraw.Draw(original).rectangle((750,500,2250,1560),fill=(182,182,182,255))
        source=png(original)
        ref=Image.new("RGB",(1722,2000))
        ImageDraw.Draw(ref).rectangle((1064,695,1326,880),fill=(182,182,182))
        with patch("jacket_artwork_proof.FRONT_SOURCE_SHA256",hashlib.sha256(source).hexdigest()):
            rendered=front_candidate(source,ref)
            self.assertEqual(rendered.size,PANEL_SPECS["front"])
            self.assertIsNotNone(rendered.getbbox())
            with self.assertRaises(CheckoutError):
                front_candidate(source+b"changed",ref)

    def test_nonblank_sleeve_rejected(self):
        ref=Image.new("RGB",(930,1080))
        self.assertEqual(solid_black_candidate("sleeve_left",ref).size,PANEL_SPECS["sleeve_left"])
        ImageDraw.Draw(ref).rectangle((100,100,140,130),fill="white")
        with self.assertRaises(CheckoutError):
            solid_black_candidate("sleeve_left",ref)

    def test_missing_panel_fails_before_any_generation(self):
        with self.assertRaises(CheckoutError):
            build_proof(self.template, self.specs, {},b"",b"","SAMPLE")

if __name__=="__main__":
    unittest.main()
