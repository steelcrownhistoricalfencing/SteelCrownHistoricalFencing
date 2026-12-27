import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artwork_store import ArtworkStore, FrontArtworkStore
from checkout import CheckoutError
from jacket_artwork_proof import PANEL_SPECS
from jacket_proof_store import ProofStore, TTL, write_new

class JacketProofStoreTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root))
        self.now=10_000
        self.store=ProofStore(self.root, clock=lambda:self.now)
        self.panels={p:("proof-"+p).encode() for p in PANEL_SPECS}
        self.manifest={"production_approved":False,"panels":{p:{"sha256":hashlib.sha256(b).hexdigest()} for p,b in self.panels.items()}}
        self.store.reference.mkdir(mode=0o700)
        for p in self.panels:
            write_new(self.store.reference/(p+".png"),b"reference")
        for name in ("template.json","specs.json"):
            write_new(self.store.reference/name,b"{}")

    def create_proof(self):
        with patch("jacket_proof_store.FrontArtworkStore.read",return_value=b"front"),patch("jacket_proof_store.ArtworkStore.read",return_value=b"back"),patch("jacket_proof_store.build_proof",return_value=(self.panels,self.manifest)):
            return self.store.prepare("SAMPLE")

    def test_front_store_is_separate_and_digest_pinned(self):
        art=b"crown"
        front=FrontArtworkStore(self.root)
        back=ArtworkStore(self.root)
        self.assertNotEqual(front.path,back.path)
        with patch("jacket_artwork_proof.FRONT_SOURCE_SHA256",hashlib.sha256(art).hexdigest()):
            front.save(art)
            self.assertEqual(front.read(),art)
            with self.assertRaises(CheckoutError):
                front.save(b"changed")
            self.assertEqual(front.read(),art)

    def test_private_capability_expires_and_never_serves_unverified_data(self):
        token,manifest=self.create_proof()
        self.assertFalse(manifest["production_approved"])
        self.assertEqual(self.store.read(token,"front"),self.panels["front"])
        self.assertIsNone(self.store.read("0"*64,"front"))
        self.assertIsNone(self.store.read(token,"../front"))
        path=self.store.bundles/token/"front.png"
        path.write_bytes(b"changed")
        self.assertIsNone(self.store.read(token,"front"))
        self.now+=TTL
        self.assertIsNone(self.store.read(token,"back"))

    def test_missing_original_refused(self):
        with self.assertRaises(CheckoutError):
            self.store.prepare("SAMPLE")

if __name__=="__main__":
    unittest.main()
