import io, json, os, unittest, hashlib
from unittest.mock import patch
from PIL import Image, ImageDraw, ImageChops
from server import printful, Renderer, ApiError, application_factory, normalized_name, mockup_images, personalize_back, panel_refs, TEMPLATE_REVISION, PANEL_PLACEMENTS

class FakePrintful:
    def __init__(self): self.calls = []
    def __call__(self, method, path, body=None):
        self.calls.append((method,path,body))
        if path.startswith("/product-templates/"): return {"product_id":390,"available_variant_ids":[10880]}
        if path.startswith("/mockup-generator/printfiles/"): return {"option_groups":["Flat","Model"],"options":["Front","Back"]}
        if path=="/mockup-generator/create-task/390": return {"task_key":"private-task"}
        if path.startswith("/mockup-generator/task?"): return {"status":"completed","mockups":[{"placement":"back","variant_ids":[10880],"mockup_url":"https://files.cdn.printful.com/test.jpg","extra":[{"url":"https://files.cdn.printful.com/test2.jpg","title":"Model back"}]}]}
        raise AssertionError(path)

class RendererTest(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.remote = FakePrintful()
        self.renderer = Renderer(self.remote, lambda:self.now)
    def test_template_real_payload_and_poll(self):
        j=self.renderer.start("L","")
        payload=self.remote.calls[-1][2]
        self.assertEqual(payload["product_template_id"],112524645)
        self.assertEqual(payload["width"],2000)
        self.assertNotIn("files",payload)
        self.assertNotIn("task_key",j)
        self.assertEqual(self.renderer.start("L","")["id"],j["id"])
        self.assertEqual(self.renderer.status(j["id"])["status"],"pending")
        self.now+=12
        final=self.renderer.status(j["id"])
        self.assertEqual(final["status"],"completed")
        self.assertEqual(len(final["images"]),2)
        self.assertEqual(final["images"][1]["label"],"Model back")
    def test_template_only_does_not_require_printfile_metadata(self):
        fake = self.remote
        def unavailable_prints(method, path, body=None):
            if path.startswith("/mockup-generator/printfiles/"):
                raise ApiError(502, "Printfile metadata unavailable")
            return fake(method, path, body)
        renderer = Renderer(unavailable_prints, lambda:self.now)
        self.assertEqual(renderer.start("L","")["status"],"pending")
        self.assertEqual(fake.calls[-1][2]["variant_ids"],[10880])
        self.assertNotIn("option_groups",fake.calls[-1][2])
        with self.assertRaises(ApiError):
            renderer.start("M","")
    def test_missing_artwork_blocks_personal_name(self):
        with self.assertRaises(ApiError) as ctx: self.renderer.start("L","MINEWEASER")
        self.assertEqual(ctx.exception.code,409)
        self.assertEqual(self.remote.calls,[])
    def test_genuine_personalized_two_stage_task(self):
        refs={p:f"https://printful-upload.s3-accelerate.amazonaws.com/tmp/{p}.png" for p in PANEL_PLACEMENTS}
        calls=[]
        def fake(method,path,body=None):
            calls.append((method,path,body))
            if path.startswith("/product-templates/"):
                return {"product_id":390,"available_variant_ids":[10880],"updated_at":TEMPLATE_REVISION}
            if path.startswith("/mockup-generator/printfiles/"):
                return {"variant_printfiles":[{"variant_id":10880,"placements":{p:204 for p in PANEL_PLACEMENTS}}],
                        "printfiles":[{"printfile_id":204,"width":4650,"height":5400}],
                        "option_groups":["Flat","Ghost","Men's"],"options":["Front","Back"]}
            if method=="POST":
                return {"task_key":"named" if "files" in body else "seed"}
            if "task_key=seed" in path:
                return {"status":"completed","mockups":[{"mockup_url":"https://files.cdn.printful.com/blank.jpg"}],
                        "printfiles":[{"variant_ids":[10880],"placement":p,"url":url} for p,url in refs.items()]}
            if "task_key=named" in path:
                return {"status":"completed","mockups":[{"mockup_url":"https://files.cdn.printful.com/named.jpg"}]}
            raise AssertionError(path)
        renderer=Renderer(fake,lambda:self.now,downloader=lambda u:b"original back",composer=lambda b,n:b"personalized back")
        with patch.dict(os.environ,{"PERSONALIZATION_TEST_SIZES":"L","PUBLIC_BASE_URL":"https://steel-crown-printful-preview.onrender.com"}):
            j=renderer.start("L","Mineweaser")
            self.assertTrue(j["personalized"])
            self.assertEqual(calls[-1][2]["product_template_id"],112524645)
            self.assertEqual(j["images"],[])
            self.now+=12
            j=renderer.status(j["id"])
            self.assertEqual(j["status"],"pending")
            self.assertEqual(j["images"],[])
            self.assertEqual(j["artwork_source"],"template_preview")
            payload=calls[-1][2]
            self.assertNotIn("product_template_id",payload)
            self.assertEqual(payload["product_options"],{"stitch_color":"black"})
            files={f["placement"]:f for f in payload["files"]}
            self.assertEqual(set(files),PANEL_PLACEMENTS)
            self.assertTrue(files["back"]["image_url"].endswith("/back.png"))
            self.assertEqual(renderer.artwork(j["id"],"back"),b"personalized back")
            for p in PANEL_PLACEMENTS-{"back"}:
                self.assertEqual(files[p]["image_url"],refs[p])
            self.now+=12
            j=renderer.status(j["id"])
            self.assertEqual(j["status"],"completed")
            self.assertEqual(j["images"][0]["url"],"https://files.cdn.printful.com/named.jpg")
            self.assertIsNone(renderer.artwork(j["id"],"back"))
    def test_original_source_candidate_is_verified_and_cached(self):
        raw=b"original file"; url="https://printful-upload.s3-accelerate.amazonaws.com/art.png"
        info={"id":123,"url":url,"width":3000,"height":3000,"mime_type":"image/png","status":"ok","is_temporary":False}
        calls=[]
        def fetch(method,path,body=None):
            calls.append((method,path))
            return info.copy()
        renderer=Renderer(fetch,lambda:self.now,downloader=lambda u:raw,
                          candidate_composer=lambda data,name:b"full resolution proof")
        job={"revision":TEMPLATE_REVISION,"variant":10880,"design":("L","TEST"),
             "prints":{"variant_printfiles":[{"variant_id":10880,"placements":{"back":204}}],
                       "printfiles":[{"printfile_id":204,"width":4650,"height":5400,"dpi":150}]}}
        with patch.dict(os.environ,{"PRINTFUL_BACK_SOURCE_FILE_ID":"123"}), patch("server.SOURCE_SHA256",hashlib.sha256(raw).hexdigest()):
            self.assertEqual(renderer.original_back_candidate(job),b"full resolution proof")
            self.assertEqual(renderer.original_back_candidate(job),b"full resolution proof")
            self.assertEqual(calls,[("GET","/files/123")])
            self.now+=901
            info["url"]="https://evil.example/private"
            self.assertIsNone(renderer.original_back_candidate(job))
            # A native upload may have no source URL; only an allowlisted
            # preview URL that returns the exact original bytes is accepted.
            info["url"]=None
            info["preview_url"]="https://files.cdn.printful.com/original.png"
            self.assertEqual(renderer.original_back_candidate(job),b"full resolution proof")
            self.now+=901
            renderer.downloader=lambda u:b"changed"
            self.assertIsNone(renderer.original_back_candidate(job))
            renderer.downloader=lambda u:raw
            job["prints"]["printfiles"][0]["dpi"]=300
            self.assertIsNone(renderer.original_back_candidate(job))
            job["prints"]["printfiles"][0]["dpi"]=150
            renderer.source_lock.acquire()
            try: self.assertIsNone(renderer.original_back_candidate(job))
            finally: renderer.source_lock.release()
        with patch.dict(os.environ,{"PRINTFUL_BACK_SOURCE_FILE_ID":""}):
            self.assertIsNone(renderer.original_back_candidate(job))
    def test_file_and_order_write_protection(self):
        for method,path in (("POST","/files"),("DELETE","/files/123"),("GET","/files"),("POST","/orders"),("POST","/orders/123/confirm")):
            with self.assertRaises(ApiError) as ctx:
                printful(method,path)
            self.assertEqual(ctx.exception.code,403)
    def test_order_estimate_credential_is_isolated(self):
        env = {"PRINTFUL_TOKEN":"fictional_preview_token",
               "PRINTFUL_ESTIMATE_TOKEN":"fictional_estimate_token",
               "PRINTFUL_STORE_ID":"12345"}
        with patch.dict(os.environ,env,clear=True), patch("server.urlopen") as network:
            network.return_value.__enter__.return_value.read.return_value = b'{"code":200,"result":{}}'
            for method,path,token in (
                ("POST","/orders/estimate-costs","fictional_estimate_token"),
                ("GET","/store/products/@abc","fictional_preview_token"),
                ("GET","/product-templates/123","fictional_preview_token"),
                ("POST","/shipping/rates","fictional_preview_token"),
            ):
                printful(method,path,{})
                request=network.call_args[0][0]
                self.assertEqual(request.get_header("Authorization"),"Bearer "+token)
                self.assertNotIn("Authorization",request.headers)
            printful("GET","/products/390")
            self.assertIsNone(network.call_args[0][0].get_header("Authorization"))
            network.reset_mock()
            for method,path in (("POST","/orders?confirm=false"),("POST","/orders/123/confirm"),
                                ("GET","/orders/estimate-costs"),("POST","/orders/estimate-costs?x=1")):
                with self.assertRaises(ApiError):
                    printful(method,path,{})
            network.assert_not_called()
            os.environ.pop("PRINTFUL_ESTIMATE_TOKEN")
            printful("POST","/orders/estimate-costs",{})
            self.assertEqual(network.call_args[0][0].get_header("Authorization"),"Bearer fictional_preview_token")
    def test_name_compositor_only_changes_blank_upper_back(self):
        im=Image.new("RGBA",(1722,2000),(0,0,0,255))
        ImageDraw.Draw(im).rectangle((446,614,1274,1472),fill=(182,182,182,255))
        buf=io.BytesIO();im.save(buf,"PNG")
        edited=Image.open(io.BytesIO(personalize_back(buf.getvalue(),"PELÓN"))).convert("RGBA")
        diff=ImageChops.difference(im.convert("RGB"),edited.convert("RGB")).getbbox()
        self.assertIsNotNone(diff)
        self.assertLess(diff[3],614)
        self.assertEqual(im.crop((0,614,1722,2000)).tobytes(),edited.crop((0,614,1722,2000)).tobytes())
        with self.assertRaises(ApiError):
            personalize_back(io.BytesIO(b"not an image").getvalue(),"TEST")
        ImageDraw.Draw(im).rectangle((600,440,900,495),fill=(182,182,182,255))
        buf=io.BytesIO();im.save(buf,"PNG")
        with self.assertRaises(ApiError):
            personalize_back(buf.getvalue(),"TEST")
    def test_expired_job(self):
        j=self.renderer.start("L","")
        self.now+=1801
        with self.assertRaises(ApiError) as ctx: self.renderer.status(j["id"])
        self.assertEqual(ctx.exception.code,404)
    def test_safety(self):
        for name in ("<script>","123","A"*19):
            with self.assertRaises(ApiError): normalized_name(name)
        self.assertEqual(normalized_name(" o’brien "),"O’BRIEN")
        self.assertEqual(mockup_images({"mockups":[{"mockup_url":"http://localhost/test"}]},1),[])
    def test_wsgi_gates(self):
        app=application_factory(self.renderer)
        def call(method,path,origin=None,body=None):
            data=json.dumps(body).encode() if body is not None else b""
            env={"REQUEST_METHOD":method,"PATH_INFO":path,"CONTENT_LENGTH":str(len(data)),
                 "CONTENT_TYPE":"application/json","wsgi.input":io.BytesIO(data)}
            if origin: env["HTTP_ORIGIN"]=origin
            status=[]
            response=app(env,lambda s,h:status.append((s,h)))
            return status[0], json.loads(b"".join(response))
        self.assertEqual(call("GET","/healthz")[0][0],"200 OK")
        self.assertEqual(call("POST","/api/previews","https://evil.test",{"size":"L"})[0][0],"403 Forbidden")
        self.assertEqual(call("POST","/api/previews","https://steelcrownhistoricalfencing.com",{"size":"L"})[0][0],"503 Service Unavailable")
        self.assertEqual(call("POST","/api/orders","https://steelcrownhistoricalfencing.com",{})[0][0],"404 Not Found")
        with patch.dict(os.environ,{"PRINTFUL_TOKEN":"fake","PRINTFUL_STORE_ID":"1"}):
            status,job=call("POST","/api/previews","https://steelcrownhistoricalfencing.com",{"size":"L","name":""})
            self.assertEqual(status[0],"202 Accepted")
            self.assertEqual(job["status"],"pending")
            self.assertNotIn("task_key",job)

if __name__ == "__main__": unittest.main()
