import struct
from dataclasses import dataclass, field
from typing import List

from p2p.common.config import CHUNK_SIZE


@dataclass
class Manifest:
    """FILE_MANIFEST payload (protocol.md section 3)."""
    file_id: bytes
    size: int
    chunk_size: int
    n_chunks: int
    file_hash: bytes
    name: str
    chunk_hashes: List[bytes] = field(default_factory=list)

    def pack(self) -> bytes:
        name = self.name.encode("utf-8")
        if len(name) > 255:
            raise ValueError("file name too long")
        out = self.file_id + struct.pack(">QII", self.size, self.chunk_size, self.n_chunks)
        out += self.file_hash + bytes([len(name)]) + name
        return out + b"".join(self.chunk_hashes)

    @staticmethod
    def unpack(data: bytes) -> "Manifest":
        fid = data[:16]
        size, csize, n = struct.unpack(">QII", data[16:32])
        fhash = data[32:64]
        nl = data[64]
        name = data[65:65 + nl].decode("utf-8")
        pos = 65 + nl
        hashes = [data[pos + 32 * i: pos + 32 * (i + 1)] for i in range(n)]
        if len(data) != pos + 32 * n:
            raise ValueError("bad manifest length")
        return Manifest(fid, size, csize, n, fhash, name, hashes)

    def chunk_len(self, idx: int) -> int:
        """Expected length of chunk idx (last one may be shorter)."""
        if idx < self.n_chunks - 1:
            return self.chunk_size
        return self.size - self.chunk_size * (self.n_chunks - 1)