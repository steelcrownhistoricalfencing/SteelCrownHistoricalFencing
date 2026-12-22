import io, json, os, unittest
from unittest.mock import patch
from PIL import Image
from server import Renderer, ApiError, application_factory, normalized_name, mockup_images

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
