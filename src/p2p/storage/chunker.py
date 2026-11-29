import hashlib
import os

from p2p.common.config import CHUNK_SIZE
from p2p.storage.manifest import Manifest


def build_manifest(path, chunk_size=CHUNK_SIZE) -> Manifest:
    """Hash a file chunk by chunk and as a whole."""
    whole = hashlib.sha256()
    hashes = []
    size = 0
    with open(path, "rb") as f:
        while True:
            data = f.read(chunk_size)
            if not data:
                break
            size += len(data)
            whole.update(data)
            hashes.append(hashlib.sha256(data).digest())
    fh = whole.digest()
    return Manifest(fh[:16], size, chunk_size, len(hashes), fh,
                    os.path.basename(path), hashes)


def read_chunk(path, idx, chunk_size=CHUNK_SIZE) -> bytes:
    with open(path, "rb") as f:
        f.seek(idx * chunk_size)
        return f.read(chunk_size)


def assemble(chunks, dest) -> None:
    """Write chunks (iterable of bytes, in index order) to dest."""
    with open(dest, "wb") as f:
        for c in chunks:
            f.write(c)