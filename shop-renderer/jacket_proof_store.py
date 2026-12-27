"""Private proof bundles, accessible only to a short-lived opaque capability.

Does not create a Printful order, accept payment, or approve artwork.
A proof never becomes a fulfillment file merely because it is retrievable.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from artwork_store import ArtworkStore, FrontArtworkStore
from checkout import CheckoutError
from jacket_artwork_proof import build_proof, PANEL_SPECS

TOKEN = re.compile(r"[a-f0-9]{64}")
TTL = 2 * 3600
MAX_FILE = 12 * 1024 * 1024
MAX_MANIFEST = 128 * 1024


def safe_read(path, max_size=MAX_FILE):
    fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode)&0o077:
            raise OSError("Unsafe proof file")
        data = f.read(max_size+1)
        if not 0 < len(data) <= max_size:
            raise OSError("Invalid proof file size")
        return data


def private_dir(path, create=False):
    if create:
        path.mkdir(mode=0o700,exist_ok=True)
    st=path.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid()
            or stat.S_IMODE(st.st_mode)&0o077):
        raise OSError("Unsafe proof directory")


def write_new(path,data):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(data);f.flush();os.fsync(f.fileno())


class ProofStore:
    def __init__(self, directory, clock=time.time):
        self.root=Path(directory)
        self.reference=self.root/"jacket-proof"
        self.bundles=self.root/"jacket-proof-bundles"
        self.clock=clock

    def prepare(self, name):
        private_dir(self.root)
        private_dir(self.reference)
        template=json.loads(safe_read(self.reference/"template.json",MAX_MANIFEST))
        specs=json.loads(safe_read(self.reference/"specs.json",MAX_MANIFEST))
        refs={p:safe_read(self.reference/(p+".png")) for p in PANEL_SPECS}
        front=FrontArtworkStore(self.root).read()
        back=ArtworkStore(self.root).read()
        if front is None or back is None:
            raise CheckoutError(409,"Both original jacket artwork files are required.")
        panels,manifest=build_proof(template,specs,refs,front,back,name)
        private_dir(self.bundles,create=True)
        token=secrets.token_hex(32)
        path=self.bundles/token
        path.mkdir(mode=0o700)
        for placement,data in panels.items():
            write_new(path/(placement+".png"),data)
        manifest["expires_at"]=int(self.clock())+TTL
        write_new(path/"manifest.json",json.dumps(manifest,separators=(",",":")).encode())
        return token,manifest

    def read(self, token, placement):
        if not isinstance(token,str) or not TOKEN.fullmatch(token) or placement not in PANEL_SPECS:
            return None
        try:
            path=self.bundles/token
            for directory in (self.root,self.bundles,path):
                private_dir(directory)
            manifest=json.loads(safe_read(path/"manifest.json",MAX_MANIFEST))
            if (manifest.get("production_approved") is not False
                    or type(manifest.get("expires_at")) is not int
                    or not 0 < manifest["expires_at"]-self.clock() <= TTL
                    or set(manifest.get("panels",{})) != set(PANEL_SPECS)):
                return None
            data=safe_read(path/(placement+".png"))
            if hashlib.sha256(data).hexdigest()!=manifest["panels"][placement]["sha256"]:
                return None
            return data
        except (OSError,ValueError,TypeError,KeyError):
            return None
