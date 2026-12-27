import hashlib
import unittest
from unittest.mock import Mock, patch

from jacket_artwork_proof import PANEL_SPECS
from jacket_print_files import JacketPrintFiles, proof_url, verified_file
from production_preflight import ProductionHold

TOKEN = "a"*64
DATA = b"synthetic-candidate"

class PrintFileTests(unittest.TestCase):
    def setUp(self):
        self.file = {"id": 123,"status":"ok","url":proof_url(TOKEN,"front"),
                     "visible":False,"is_temporary":False,"mime_type":"image/png",
                     "size":len(DATA),"width":4650,"height":5400,"dpi":150,
                     "hash":hashlib.md5(DATA,usedforsecurity=False).hexdigest()}
        self.store = Mock()
        self.store.read.return_value = DATA
        self.env={"SHOP_JACKET_FILE_PROOF":"enabled","PRINTFUL_JACKET_FILE_TOKEN":"f"*32,
                  "PRINTFUL_STORE_ID":"123","PRINTFUL_PRODUCTION_TOKEN":"p"*32}
        self.api = JacketPrintFiles(self.store,self.env,sleep=lambda _:None)

    def verify(self, file):
        return verified_file(file,file_id=123,token=TOKEN,placement="front",data=DATA)

    def test_hash_dimensions_status_and_privacy(self):
        self.assertEqual(self.verify(self.file)["sha256"], hashlib.sha256(DATA).hexdigest())
        for changes in ({"hash":"0"*32},{"width":1722},{"dpi":72},{"status":"waiting"},
                        {"visible":True},{"is_temporary":True},{"size":42},{"id":124},
                        {"url":"https://wrong.example/front.png"},{"mime_type":"image/jpeg"}):
            with self.subTest(changes=changes), self.assertRaises(ProductionHold):
                self.verify({**self.file,**changes})

    def test_recheck_after_wait(self):
        with patch.object(self.api,"_call",side_effect=[{"id":123},{"id":123,"status":"waiting"},self.file]) as call:
            self.assertEqual(self.api.register(TOKEN,"front")["id"],123)
            self.assertEqual(call.call_count,3)
            self.assertEqual(call.call_args_list[0].args[2]["visible"],False)
            self.assertEqual(call.call_args_list[2].args,("GET","/files/123"))

    def test_failed_or_expired_proof_cannot_ingest(self):
        self.store.read.return_value=None
        with patch.object(self.api,"_call") as call, self.assertRaises(ProductionHold):
            self.api.register(TOKEN,"front")
        call.assert_not_called()

    def test_path_and_transport_guards(self):
        for t,p in (("https://evil.example", "front"),(TOKEN,"../front"),(TOKEN,"bad")):
            with self.assertRaises(ProductionHold):
                proof_url(t,p)
        for method,path in (("POST","/orders"),("GET","/files"),("GET","/files/123?x=1"),("DELETE","/files/123")):
            with self.assertRaises(ProductionHold):
                self.api._call(method,path)

    def test_partial_bundle_not_approved(self):
        with patch.object(self.api,"register",side_effect=[{"id":123},ProductionHold("failed")]),self.assertRaises(ProductionHold):
            self.api.register_bundle(TOKEN)
        with patch.object(self.api,"register",return_value={"id":123}):
            manifest=self.api.register_bundle(TOKEN)
            self.assertFalse(manifest["production_approved"])
            self.assertEqual(set(manifest["panels"]),set(PANEL_SPECS))

    def test_tokens_isolated_and_flag(self):
        for env in ({**self.env,"SHOP_JACKET_FILE_PROOF":"disabled"},
                    {**self.env,"PRINTFUL_JACKET_FILE_TOKEN":self.env["PRINTFUL_PRODUCTION_TOKEN"]}):
            with self.assertRaises(ProductionHold):
                JacketPrintFiles(self.store,env)
