import io, json, os, unittest, hashlib
from unittest.mock import patch
from server import printful, Renderer, ApiError, application_factory, normalized_name, mockup_images, TEMPLATE_REVISION, PANEL_PLACEMENTS

PANELS={p:f"https://shop.example/{p}.png" for p in PANEL_PLACEMENTS if p!="back"}

class FakePrintful:
    def __init__(self): self.calls = []
    def __call__(self, method, path, body=None):
        self.calls.append((method,path,body))
        if path.startswith("/product-templates/"): return {"product_id":390,"available_variant_ids":[10879,10880],"updated_at":TEMPLATE_REVISION}
        if path.startswith("/mockup-generator/printfiles/"): 
            return {"variant_printfiles":[{"variant_id":v,"placements":{p:204 for p in PANEL_PLACEMENTS}} for v in (10879,10880)],
                    "printfiles":[{"printfile_id":204,"width":4650,"height":5400}],
                    "option_groups":["Flat","Men's","Men's 2"],"options":["Front","Back"]}
        if path=="/mockup-generator/create-task/390": return {"task_key":"private-task"}
        if path.startswith("/mockup-generator/task?"): return {"status":"completed","mockups":[{"placement":"back","variant_ids":[10879,10880],"mockup_url":"https://files.cdn.printful.com/test.jpg","extra":[{"url":"https://files.cdn.printful.com/test2.jpg","title":"Model back"}]}]}
        raise AssertionError(path)

class RendererTest(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.remote = FakePrintful()
        self.renderer = Renderer(self.remote, lambda:self.now, panels=lambda:PANELS)
        self.backs=[]
        self.renderer.original_back_candidate=lambda job:self.backs.append(job["design"][1]) or b"our back"
        env=patch.dict(os.environ,{"PERSONALIZATION_TEST_SIZES":"L,M","PUBLIC_BASE_URL":"https://steel-crown-printful-preview.onrender.com"})
        env.start();self.addCleanup(env.stop)
    def renders(self):
        return [c[2] for c in self.remote.calls if c[0]=="POST"]
    def test_missing_panel_sizes_or_artwork_blocks_preview(self):
        fake=self.remote
        def unavailable_prints(method,path,body=None):
            if path.startswith("/mockup-generator/printfiles/"):
                raise ApiError(502,"Printfile metadata unavailable")
            return fake(method,path,body)
        renderer=Renderer(unavailable_prints,lambda:self.now,panels=lambda:PANELS)
        for size in ("L","S"):
            with self.assertRaises(ApiError): renderer.start(size,"")
        for broken in ("panels","original_back_candidate"):
            with patch.object(self.renderer,broken,lambda *a:None), self.assertRaises(ApiError) as ctx:
                self.renderer.start("L","")
            self.assertEqual(ctx.exception.code,503)
        self.assertEqual(self.renders(),[])
    def test_missing_artwork_blocks_personal_name(self):
        os.environ["PERSONALIZATION_TEST_SIZES"]=""
        with self.assertRaises(ApiError) as ctx: self.renderer.start("L","MINEWEASER")
        self.assertEqual(ctx.exception.code,409)
        self.assertEqual(self.remote.calls,[])
    def test_one_render_shows_our_own_back(self):
        for typed,name in (("Mineweaser","MINEWEASER"),("","")):
            j=self.renderer.start("L",typed)
            self.assertEqual((j["status"],j["phase"],j["personalized"]),("pending","rendering",bool(name)))
            self.assertNotIn("task_key",j)
            self.assertEqual(self.renderer.start("L",typed)["id"],j["id"])
            self.assertEqual(self.backs[-1],name)
            payload=self.renders()[-1]
            self.assertNotIn("product_template_id",payload)
            self.assertEqual((payload["width"],payload["variant_ids"]),(2000,[10880]))
            self.assertEqual(payload["option_groups"],["Flat","Men's 2"])
            self.assertEqual(payload["product_options"],{"stitch_color":"black"})
            files={f["placement"]:f["image_url"] for f in payload["files"]}
            self.assertEqual(set(files),PANEL_PLACEMENTS)
            self.assertTrue(files.pop("back").endswith(f"/art/{j['id']}/back.png"))
            self.assertEqual(files,PANELS)
            self.assertEqual(self.renderer.artwork(j["id"],"back"),b"our back")
            self.assertIsNone(self.renderer.preview_design(j["id"]))
            self.now+=12
            j=self.renderer.status(j["id"])
            self.assertEqual((j["status"],len(j["images"]),j["images"][1]["label"]),("completed",2,"Model back"))
            self.assertIsNone(self.renderer.artwork(j["id"],"back"))
            self.assertEqual(self.renderer.preview_design(j["id"]),("L",name))
            self.assertEqual(self.renderer.preview_photo(name),"https://files.cdn.printful.com/test.jpg")
            self.assertIsNone(self.renderer.preview_photo("SOMEONE ELSE"))
        self.assertEqual(len(self.renders()),2)
    def test_same_name_in_another_size_needs_no_new_render(self):
        first=self.renderer.start("L","SMITH")
        waiting=self.renderer.start("M","SMITH")  # same photos already on the way
        self.assertEqual(waiting["status"],"pending")
        self.now+=12;self.renderer.status(first["id"])
        done=self.renderer.status(waiting["id"])
        self.assertEqual((done["status"],done["size"]),("completed","M"))
        self.assertEqual(self.renderer.preview_design(done["id"]),("M","SMITH"))
        self.assertEqual(len(self.renders()),1)
        self.now+=1801
        self.assertEqual(self.renderer.start("M","SMITH")["status"],"pending")
        self.assertEqual(len(self.renders()),2)
    def test_customers_wait_in_line_in_order(self):
        jobs=[self.renderer.start("L",n)["id"] for n in ("ANN","BOB","CAT","DAN","EVE")]
        status=self.renderer.status
        self.assertEqual([status(j)["place_in_line"] for j in jobs],[0,0,1,2,3])
        for _ in range(5):
            self.now+=12
            for j in reversed(jobs[3:]): status(j)  # Cat closed the page
        self.assertEqual(self.backs[:2],["ANN","BOB"])
        self.assertNotIn("DAN",self.backs)  # Cat's place is kept for a while
        for _ in range(4):
            self.now+=12
            for j in reversed(jobs[3:]): status(j)
        self.assertEqual(self.backs[2:],["DAN","EVE"])
        self.assertEqual(status(jobs[2])["place_in_line"],1)  # and may return
    def test_minute_starts_when_printful_gets_the_request(self):
        fake=self.remote
        def slow(method,path,body=None):
            if method=="POST": self.now+=8  # drawing the back and sending it
            return fake(method,path,body)
        self.renderer.remote=slow
        for n in ("ANN","BOB"): self.renderer.start("L",n)
        cat=self.renderer.start("L","CAT")["id"]
        sent=self.now-8  # Printful received Ann's request
        while self.renderer.status(cat)["phase"]=="waiting": self.now+=1
        self.assertGreater(self.now-8-sent,60)
        self.assertLess(self.now-8-sent,65)
    def test_full_line_and_busy_printful(self):
        with patch("server.MAX_WAITING",1):
            for n in ("ANN","BOB","CAT"): self.renderer.start("L",n)
            with self.assertRaises(ApiError) as ctx: self.renderer.start("L","DAN")
            self.assertEqual(ctx.exception.code,429)
        self.setUp()
        fake=self.remote
        busy=[True]
        def remote(method,path,body=None):
            if method=="POST" and busy: busy.pop();raise ApiError(429,"busy")
            return fake(method,path,body)
        self.renderer.remote=remote
        j=self.renderer.start("L","ANN")
        self.assertEqual((j["status"],j["phase"],j["place_in_line"]),("pending","waiting",1))
        self.now+=63
        self.assertEqual(self.renderer.status(j["id"])["phase"],"rendering")
    def test_failure_is_reported_and_can_be_retried(self):
        with patch.object(self.renderer,"panels",side_effect=RuntimeError("secret detail")), self.assertRaises(ApiError) as ctx:
            self.renderer.start("L","ANN")
        self.assertNotIn("secret",ctx.exception.message)
        self.assertEqual(self.renderer.start("L","ANN")["phase"],"rendering")
    def test_original_source_candidate_is_verified_and_cached(self):
        raw=b"original file"; url="https://printful-upload.s3-accelerate.amazonaws.com/art.png"
        info={"id":123,"url":url,"width":3000,"height":3000,"mime_type":"image/png","status":"ok","is_temporary":False}
        calls=[]
        def fetch(method,path,body=None):
            calls.append((method,path))
            return info.copy()
        renderer=Renderer(fetch,lambda:self.now,downloader=lambda u:raw,
                          candidate_composer=lambda data,name:b"full resolution proof")
        job={"variant":10880,"design":("L","TEST"),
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
            try:
                with patch("server.ARTWORK_WAIT",.01): self.assertIsNone(renderer.original_back_candidate(job))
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
        self.assertIsNone(self.renderer.panels())  # none until fulfillment has started
        self.renderer.panels=lambda:PANELS
        def call(method,path,origin=None,body=None):
            data=json.dumps(body).encode() if body is not None else b""
            env={"REQUEST_METHOD":method,"PATH_INFO":path,"CONTENT_LENGTH":str(len(data)),
                 "CONTENT_TYPE":"application/json","wsgi.input":io.BytesIO(data)}
            if origin: env["HTTP_ORIGIN"]=origin
            status=[]
            response=app(env,lambda s,h:status.append((s,h)))
            return status[0], json.loads(b"".join(response))
        self.assertEqual(call("GET","/healthz")[0][0],"200 OK")
        for host,path,query,to in (("steel-crown-printful-preview.onrender.com","/shop/order","token=x","https://shop.steelcrownhistoricalfencing.com/shop/order?token=x"),
                                   ("shop.steelcrownhistoricalfencing.com","/","","https://steelcrownhistoricalfencing.com/shop/")):
            seen={}
            app({"REQUEST_METHOD":"GET","PATH_INFO":path,"QUERY_STRING":query,"HTTP_HOST":host},lambda s,h:seen.update(h,status=s))
            self.assertEqual((seen["status"],seen["Location"]),("302 Found",to))
        self.assertEqual(call("POST","/api/previews","https://evil.test",{"size":"L"})[0][0],"403 Forbidden")
        self.assertEqual(call("POST","/api/previews","https://steelcrownhistoricalfencing.com",{"size":"L"})[0][0],"503 Service Unavailable")
        self.assertEqual(call("POST","/api/orders","https://steelcrownhistoricalfencing.com",{})[0][0],"404 Not Found")
        with patch.dict(os.environ,{"PRINTFUL_TOKEN":"fake","PRINTFUL_STORE_ID":"1"}):
            status,job=call("POST","/api/previews","https://steelcrownhistoricalfencing.com",{"size":"L","name":""})
            self.assertEqual(status[0],"202 Accepted")
            self.assertEqual(job["status"],"pending")
            self.assertNotIn("task_key",job)
        catalog=call("GET","/api/shop")[1]["products"]
        self.assertEqual(catalog["team-jacket"]["price"],6900)
        self.assertFalse(any(p["on_sale"] for p in catalog.values()))
    def test_finished_named_preview_can_be_ordered(self):
        from production_runtime import ProductionRuntime
        from public_shop import approval
        from types import SimpleNamespace as NS
        runtime=ProductionRuntime({})
        app=application_factory(self.renderer,production=runtime)
        self.renderer.panels=lambda:PANELS
        def get(job):
            seen=[]
            return json.loads(b"".join(app({"REQUEST_METHOD":"GET","PATH_INFO":"/api/previews/"+job},lambda s,h:seen.append(s))))
        named,plain=(self.renderer.start("L",n)["id"] for n in ("SMITH",""))
        runtime.queue=NS(reader=NS(secret=b"s"*32))
        self.assertNotIn("approval",get(named))
        self.now+=12
        self.assertEqual(get(named)["approval"],approval(b"s"*32,"SMITH"))
        self.assertNotIn("approval",get(plain))

if __name__ == "__main__": unittest.main()
