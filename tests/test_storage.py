import os
import threading
from p2p.storage.chunker import build_manifest, read_chunk
from p2p.storage.manifest import Manifest
from p2p.storage.placement import holders
from p2p.storage.store import ChunkStore
from p2p.storage.manager import StorageManager


def make_file(tmp_path, mb=3):
    p = tmp_path / "f.bin"
    p.write_bytes(os.urandom(mb * 1024 * 1024))
    return str(p)


def test_manifest_roundtrip(tmp_path):
    m = build_manifest(make_file(tmp_path))
    assert m.n_chunks == 48 and m.file_id == m.file_hash[:16]
    assert Manifest.unpack(m.pack()) == m


def test_chunk_hash_matches(tmp_path):
    import hashlib
    p = make_file(tmp_path)
    m = build_manifest(p)
    assert hashlib.sha256(read_chunk(p, 5)).digest() == m.chunk_hashes[5]


def test_placement_deterministic_and_balanced(tmp_path):
    m = build_manifest(make_file(tmp_path))
    ids = [1, 2, 3, 4]
    per_peer = {i: 0 for i in ids}
    for idx in range(m.n_chunks):
        h = holders(m.file_id, idx, ids)
        assert h == holders(m.file_id, idx, [4, 3, 2, 1])
        assert len(set(h)) == 2
        for p in h:
            per_peer[p] += 1
    assert all(c < m.n_chunks for c in per_peer.values())   # nobody holds all


def test_hrw_minimal_movement(tmp_path):
    m = build_manifest(make_file(tmp_path))
    for idx in range(m.n_chunks):
        before = holders(m.file_id, idx, [1, 2, 3, 4])
        if 4 not in before:
            assert holders(m.file_id, idx, [1, 2, 3]) == before


def test_store_concurrent_put(tmp_path):
    s = ChunkStore(str(tmp_path))
    fid = b"\x01" * 16
    ts = [threading.Thread(target=s.put, args=(fid, i, b"x" * 100)) for i in range(20)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(s.list()) == 20 and s.get(fid, 3) == b"x" * 100


def test_manager_state_roundtrip(tmp_path):
    p = make_file(tmp_path)
    a = StorageManager(str(tmp_path / "a"), 1)
    m = build_manifest(p)
    a.add_manifest(m)
    a.add_holder(m.file_id, 0, 2)
    b = StorageManager(str(tmp_path / "b"), 2)
    b.import_state(*a.export_state())
    assert b.get_manifest("f.bin") == m
    assert b.holders_alive(m.file_id, 0, [2, 3]) == [2]