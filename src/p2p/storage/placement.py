import hashlib
import struct

from p2p.common.config import REPLICATION


def holders(file_id: bytes, idx: int, alive_ids, r: int = REPLICATION):
    """Rendezvous (HRW) placement, protocol.md 6.2. Same result on every peer."""
    def score(p):
        d = hashlib.sha256(file_id + struct.pack(">II", idx, p)).digest()
        return int.from_bytes(d[:8], "big")
    ranked = sorted(set(alive_ids), key=lambda p: (-score(p), p))
    return ranked[:r]