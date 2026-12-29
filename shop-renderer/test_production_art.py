"""Offline candidates only: no private logos or customer artwork committed."""
import hashlib
import io
import unittest
from unittest.mock import patch
from PIL import Image, ImageDraw
from checkout import CheckoutError
from production_art import build_back_candidate, CANVAS_SIZE


class ProductionCandidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Synthetic transparent source of identical geometry, not club artwork.
        logo=Image.new("RGBA",(3000,3000))
        ImageDraw.Draw(logo).rectangle((124,84,2873,2922),fill=(192,192,192,255))
        buf=io.BytesIO()
        logo.save(buf,"PNG")
        cls.source=buf.getvalue()
        cls.digest=hashlib.sha256(cls.source).hexdigest()

    def test_reject_unverified_source(self):
        with self.assertRaises(CheckoutError):
            build_back_candidate(self.source,"SANDBOX")

    def test_full_resolution_name_preserves_original(self):
        with patch("production_art.SOURCE_SHA256", self.digest):
            blank=Image.open(io.BytesIO(build_back_candidate(self.source,"")))
            named=Image.open(io.BytesIO(build_back_candidate(self.source,"SANDBOX")))
        self.assertEqual(named.size,CANVAS_SIZE)
        self.assertEqual(named.mode,"RGB")
        self.assertAlmostEqual(named.info["dpi"][0],150,places=1)
        # Name is above the logo; pixels in logo area are bit-for-bit identical.
        x0,y0,x1,y1=(v/150 for v in blank.convert("L").point(lambda p:255*(p>70)).getbbox())
        self.assertAlmostEqual(x1-x0,13,delta=.1)  # inches, owner's choice
        self.assertAlmostEqual(y0,11.05,delta=.1)
        self.assertLess(y1,24.7)  # leaves room for patches
        region=(0,1600,CANVAS_SIZE[0],CANVAS_SIZE[1])
        self.assertEqual(named.crop(region).tobytes(),blank.crop(region).tobytes())
        self.assertTrue(named.crop((0,1000,CANVAS_SIZE[0],1600)).getbbox())
        self.assertIsNone(blank.crop((0,1000,CANVAS_SIZE[0],1600)).getbbox())

    def test_geometry_drift_and_invalid_text(self):
        with patch("production_art.SOURCE_SHA256",self.digest):
            with self.assertRaises(CheckoutError):build_back_candidate(self.source,"BAD123")
            with patch("production_art.TARGET",(0.1,0.1,0.2,0.2)):
                with self.assertRaises(CheckoutError):build_back_candidate(self.source,"SANDBOX")


if __name__=="__main__":unittest.main()
