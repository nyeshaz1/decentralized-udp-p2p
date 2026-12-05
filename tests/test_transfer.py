import hashlib
import os
import time
from fake_transport import FakeNetwork
from p2p.common.protocol import MsgType
from p2p.storage.manager import StorageManager
from p2p.transfer.transfer import TransferService, TransferError
from p2p.transfer import messages as M


class StubMembership:
    def __init__(self, peers, my_id):
        self.peers, self.my_id = peers, my_id

    def alive_peers(self):
        return {i: a for i, a in self.peers.items() if i != self.my_id}

    def on_change(self, cb):
        pass


def wait_until(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def make_group(tmp_path, n=4):
    net = FakeNetwork()
    peers = {i: ("127.0.0.1", 6000 + i) for i in range(1, n + 1)}
    nodes = {}
    for i in peers:
        t = net.create(i, 6000 + i)
        sm = StorageManager(str(tmp_path / f"n{i}"), i)
        ts = TransferService(t, StubMembership(peers, i), sm, i)
        ts.start(); t.start()
        nodes[i] = (t, sm, ts)
        #also new thing to add it
        net.peers = peers
    return net, nodes


def test_share_spreads_chunks_two_copies_none_complete(tmp_path):
    net, nodes = make_group(tmp_path)
    p = tmp_path / "f.bin"
    p.write_bytes(os.urandom(3 * 1024 * 1024))
    m = nodes[1][2].share_file(str(p))
    assert m.n_chunks == 48

    def settled():
        return all(len(sm.chunk_map.get((m.file_id, i), ())) == 2
                   for _, sm, _ in nodes.values() for i in range(m.n_chunks))
    assert wait_until(settled)
    per_peer = {i: len(sm.store.list()) for i, (_, sm, _) in nodes.items()}
    assert sum(per_peer.values()) == 96          # 48 chunks x 2 copies
    assert all(c < 48 for c in per_peer.values())  # nobody holds the whole file
    assert all(sm.get_manifest("f.bin") for _, sm, _ in nodes.values())


def test_share_needs_three_peers(tmp_path):
    net, nodes = make_group(tmp_path, n=2)
    p = tmp_path / "f.bin"
    p.write_bytes(os.urandom(100000))
    try:
        nodes[1][2].share_file(str(p))
        assert False, "should have raised"
    except TransferError:
        pass


def test_corrupt_chunk_rejected(tmp_path):
    net, nodes = make_group(tmp_path)
    p = tmp_path / "f.bin"
    p.write_bytes(os.urandom(1024 * 1024))
    m = nodes[1][2].share_file(str(p))
    time.sleep(1.5)
    idx = next(i for i in range(m.n_chunks) if not nodes[2][1].store.has(m.file_id, i))
    nodes[1][0].send_reliable(("127.0.0.1", 6002), MsgType.CHUNK_STORE,
                              M.pack_chunk(m.file_id, idx, b"evil" * 100))
    time.sleep(0.5)
    assert not nodes[2][1].store.has(m.file_id, idx)

def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def share_and_settle(nodes, tmp_path, mb=3):
    p = tmp_path / "f.bin"
    p.write_bytes(os.urandom(mb * 1024 * 1024))
    m = nodes[1][2].share_file(str(p))
    assert wait_until(lambda: all(len(sm.chunk_map.get((m.file_id, i), ())) == 2
                                  for _, sm, _ in nodes.values()
                                  for i in range(m.n_chunks)))
    return str(p), m


def test_download_multi_source(tmp_path):
    net, nodes = make_group(tmp_path, n=5)
    src, m = share_and_settle(nodes, tmp_path)
    out = nodes[5][2].download("f.bin", str(tmp_path / "dl"))
    assert sha(out) == sha(src)
    remote = [p for p in nodes[5][2].last_sources if p != 5]
    assert len(remote) >= 2                      # at least two source peers


def test_download_survives_killed_source(tmp_path):
    net, nodes = make_group(tmp_path, n=5)
    src, m = share_and_settle(nodes, tmp_path)
    killed = []

    def progress(done, total):
        if done == 5 and not killed:
            killed.append(2)
            nodes[2][0].kill()
            net.peers.pop(2)                     # membership notices the crash

    out = nodes[5][2].download("f.bin", str(tmp_path / "dl"), progress_cb=progress)
    assert killed and sha(out) == sha(src)


def test_download_recovers_from_corrupt_replica(tmp_path):
    net, nodes = make_group(tmp_path, n=5)
    src, m = share_and_settle(nodes, tmp_path)
    store = nodes[2][1].store
    for fid, idx in store.list():                # corrupt everything peer 2 holds
        path = store._path(fid, idx)
        raw = bytearray(open(path, "rb").read())
        raw[0] ^= 0xFF
        open(path, "wb").write(bytes(raw))
    out = nodes[5][2].download("f.bin", str(tmp_path / "dl"))
    assert sha(out) == sha(src)


def test_download_fails_clearly_when_no_replica(tmp_path):
    from p2p.storage.placement import holders
    net, nodes = make_group(tmp_path, n=5)
    src, m = share_and_settle(nodes, tmp_path)
    h0 = holders(m.file_id, 0, [1, 2, 3, 4, 5])
    d = next(i for i in nodes if i not in h0)
    for h in h0:
        nodes[h][0].kill()
        net.peers.pop(h)
    try:
        nodes[d][2].download("f.bin", str(tmp_path / "dl"))
        assert False, "should have raised"
    except TransferError as e:
        assert "no alive replica" in str(e)   
def test_handover_to_joining_peer(tmp_path):
    net, nodes = make_group(tmp_path, n=4)
    for _, _, ts in nodes.values():
        ts._handover_delay = 0.2
    src, m = share_and_settle(nodes, tmp_path)

    # peer 5 joins: build it and tell everyone
    t5 = net.create(5, 6005)
    sm5 = StorageManager(str(tmp_path / "n5"), 5)
    net.peers[5] = ("127.0.0.1", 6005)
    ts5 = TransferService(t5, StubMembership(net.peers, 5), sm5, 5)
    ts5.start(); t5.start()
    sm5.import_state(*nodes[1][1].export_state())      # as JOIN_ACK would
    for _, _, ts in nodes.values():
        ts._on_member_change("join", 5)

    from p2p.storage.placement import holders
    ids = [1, 2, 3, 4, 5]
    want5 = [i for i in range(m.n_chunks) if 5 in holders(m.file_id, i, ids)]
    assert want5, "peer 5 should own some chunks"
    assert wait_until(lambda: all(sm5.store.has(m.file_id, i) for i in want5), timeout=30)

    # copies never below 2 once things settle
    def copies_ok():
        for i in range(m.n_chunks):
            have = [p for p, (_, sm, _) in {**nodes, 5: (t5, sm5, ts5)}.items()
                    if sm.store.has(m.file_id, i)]
            if len(have) < 2:
                return False
        return True
    time.sleep(2)
    assert copies_ok()         