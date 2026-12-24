import hashlib
import io
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artwork_store import ArtworkStore
from checkout import CheckoutError
from owner_review import ARTWORK_PATH, ORIGIN, OwnerReview
from server import Renderer, application_factory, TEMPLATE_REVISION
from test_owner_review import ReviewStripe, HatRenderer, OWNER, auth
from checkout import Checkout

# Synthetic private file bytes, including binary PNG-like bytes.
ARTWORK = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 3
DIGEST = hashlib.sha256(ARTWORK).hexdigest()


class PrivateArtworkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ArtworkStore(Path(self.tmp.name) / "private")
        self.pin = patch("artwork_store.SOURCE_SHA256", DIGEST)
        self.pin.start()
        self.addCleanup(self.pin.stop)

    def test_storage_is_private_atomic_and_reverified(self):
        self.assertIsNone(self.store.read())
        self.store.save(ARTWORK)
        self.assertEqual(self.store.read(), ARTWORK)
        self.assertEqual(stat.S_IMODE(self.store.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.store.directory.stat().st_mode), 0o700)
        with self.assertRaises(CheckoutError):
            self.store.save(b"bad")
        self.assertEqual(ArtworkStore(self.store.directory).read(), ARTWORK)
        self.store.path.write_bytes(b"tampered")
        self.assertIsNone(self.store.read())

    def test_symlink_and_public_directory_are_rejected(self):
        self.store.save(ARTWORK)
        self.store.path.unlink()
        other = Path(self.tmp.name) / "not-the-private-file"
        other.write_bytes(ARTWORK)
        self.store.path.symlink_to(other)
        self.assertIsNone(self.store.read())
        self.store.save(ARTWORK)
        self.assertFalse(self.store.path.is_symlink())
        self.assertEqual(other.read_bytes(), ARTWORK)
        self.store.directory.chmod(0o755)
        self.assertIsNone(self.store.read())
        with self.assertRaises(OSError):
            self.store.save(ARTWORK)

    def test_renderer_prefers_private_source_without_provider_file_fetch(self):
        self.store.save(ARTWORK)
        def unexpected(*args):
            raise AssertionError("No file API request expected")
        renderer = Renderer(remote=unexpected, artwork_store=self.store,
                            candidate_composer=lambda data,name: b"proof" if data==ARTWORK and name=="TEST" else None)
        job={"revision":TEMPLATE_REVISION,"variant":10880,"design":("L","TEST"),
             "prints":{"variant_printfiles":[{"variant_id":10880,"placements":{"back":204}}],
                       "printfiles":[{"printfile_id":204,"width":4650,"height":5400,"dpi":150}]}}
        self.assertEqual(renderer.original_back_candidate(job), b"proof")

    def test_private_upload_auth_csrf_digest_and_no_public_read(self):
        renderer=HatRenderer()
        renderer.artwork_store=self.store
        checkout=Checkout(renderer,ReviewStripe(),shipping_form=True)
        owner=OwnerReview(checkout,renderer,OWNER)
        app=application_factory(renderer,checkout,owner=owner)
        boundary="steelcrown-test-boundary"
        csrf=owner.csrf("chris","artwork","upload")
        def call(method="GET", credentials=auth(), origin=ORIGIN, token=csrf, data=ARTWORK, path=ARTWORK_PATH):
            raw=(f'--{boundary}\r\nContent-Disposition: form-data; name="csrf"\r\n\r\n{token}\r\n'
                 f'--{boundary}\r\nContent-Disposition: form-data; name="artwork"; filename="evil-path.png"\r\nContent-Type: image/png\r\n\r\n').encode()+data+f'\r\n--{boundary}--\r\n'.encode()
            if method=="GET":raw=b""
            env={"REQUEST_METHOD":method,"PATH_INFO":path,"CONTENT_LENGTH":str(len(raw)),
                 "CONTENT_TYPE":"multipart/form-data; boundary="+boundary,"wsgi.input":io.BytesIO(raw),
                 "HTTP_ORIGIN":origin}
            if credentials:env["HTTP_AUTHORIZATION"]=credentials
            status=[]
            response=b"".join(app(env,lambda s,h:status.append((int(s.split()[0]),dict(h)))))
            return status[0],response
        self.assertEqual(call(credentials=None)[0][0],401)
        self.assertEqual(call("POST", credentials=None)[0][0],401)
        self.assertEqual(call("POST", origin="https://evil.example")[0][0],403)
        self.assertEqual(call("POST", token="bad")[0][0],403)
        self.assertEqual(call("POST", data=b"incorrect")[0][0],409)
        self.assertIsNone(self.store.read())
        self.assertEqual(call("POST")[0][0],303)
        self.assertEqual(self.store.read(),ARTWORK)
        (status,headers),body=call()
        self.assertEqual(status,200)
        self.assertIn(b"Original artwork verified",body)
        self.assertEqual(headers["Cache-Control"],"no-store, private")
        self.assertNotIn(ARTWORK,body)
        self.assertNotIn(b"evil-path",body)
        self.assertEqual(call(path="/jacket-back-original.png")[0][0],404)


if __name__ == "__main__":
    unittest.main()
