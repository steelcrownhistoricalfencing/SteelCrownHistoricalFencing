"""Private, digest-pinned sandbox artwork storage, never a fulfillment store."""
import hashlib
import os
import stat
import tempfile
from pathlib import Path

from checkout import CheckoutError
from production_art import SOURCE_SHA256

LIMIT = 4 * 1024 * 1024
FILENAME = "jacket-back-original.png"


class ArtworkStore:
    filename = FILENAME
    def __init__(self, directory=None):
        self.directory = Path(directory or os.environ.get("SHOP_ARTWORK_DIR")
                              or (Path(tempfile.gettempdir()) / "steel-crown-private-artwork"))
        self.path = self.directory / self.filename

    def _check_directory(self, create=False):
        if create:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = self.directory.lstat()
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid()
                or stat.S_IMODE(st.st_mode) & 0o077):
            raise OSError("Unsafe artwork directory")

    @staticmethod
    def validate(data):
        # Pin the exact approved bytes, not a filename, URL, claimed DPI or
        # user-provided digest. This accepts only one pre-reviewed file.
        if (not isinstance(data, bytes) or not 0 < len(data) <= LIMIT
                or hashlib.sha256(data).hexdigest() != SOURCE_SHA256):
            raise CheckoutError(409, "This is not the reviewed original jacket artwork.")

    def read(self):
        try:
            self._check_directory()
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as source:
                st = os.fstat(source.fileno())
                if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                        or stat.S_IMODE(st.st_mode) & 0o077):
                    return None
                data = source.read(LIMIT + 1)
            self.validate(data)
            return data
        except (OSError, CheckoutError):
            return None

    def save(self, data):
        self.validate(data)
        self._check_directory(create=True)
        # No user-supplied pathname; only a private, atomically replaced file.
        # A rejected upload cannot overwrite the already verified artwork.
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory, prefix=".art-", delete=False) as out:
                temp = out.name
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, self.path)
            temp = None
            if self.read() != data:
                raise OSError("Artwork did not verify after writing")
        finally:
            if temp is not None:
                os.unlink(temp)


class FrontArtworkStore(ArtworkStore):
    """The original crown file; isolated from the existing back upload."""
    filename = "jacket-front-original.png"

    @staticmethod
    def validate(data):
        from jacket_artwork_proof import FRONT_SOURCE_SHA256
        if (not isinstance(data, bytes) or not 0 < len(data) <= LIMIT
                or hashlib.sha256(data).hexdigest() != FRONT_SOURCE_SHA256):
            raise CheckoutError(409, "This is not the reviewed original crown artwork.")
