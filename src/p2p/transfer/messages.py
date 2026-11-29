import struct

ERR_NOT_FOUND, ERR_BUSY, ERR_UNKNOWN_FILE = 1, 2, 3
REPLICA_ADD, REPLICA_REMOVE = 1, 2


def pack_chunk(fid, idx, data):
    """CHUNK_STORE / CHUNK_DATA payload."""
    return fid + struct.pack(">II", idx, len(data)) + data


def unpack_chunk(p):
    fid = p[:16]
    idx, n = struct.unpack(">II", p[16:24])
    data = p[24:24 + n]
    if len(data) != n:
        raise ValueError("bad chunk length")
    return fid, idx, data


def pack_request(fid, idx):
    return fid + struct.pack(">I", idx)


def unpack_request(p):
    return p[:16], struct.unpack(">I", p[16:20])[0]


def pack_error(fid, idx, code):
    return fid + struct.pack(">IB", idx, code)


def unpack_error(p):
    idx, code = struct.unpack(">IB", p[16:21])
    return p[:16], idx, code


def pack_replica(fid, idx, action, holder):
    return fid + struct.pack(">IBI", idx, action, holder)


def unpack_replica(p):
    idx, action, holder = struct.unpack(">IBI", p[16:25])
    return p[:16], idx, action, holder