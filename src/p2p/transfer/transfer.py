import hashlib
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from p2p.common.protocol import MsgType
from p2p.storage.chunker import build_manifest, read_chunk
from p2p.storage.placement import holders
from p2p.transfer import messages as M

log = logging.getLogger("transfer")


class TransferError(Exception):
    pass


class _Waiter:
    """One outstanding CHUNK_REQUEST."""
    def __init__(self):
        self.event = threading.Event()
        self.data = None       # bytes on success
        self.error = None      # error code on CHUNK_ERROR


class TransferService:
    """Share, store, serve, download chunks and hand chunks over to joiners."""

    MAX_SERVES = 8
    REQUEST_TIMEOUT = 5.0      # seconds to wait for one chunk
    MAX_TRIES = 3              # tries per holder per chunk
    PER_PEER_OUTSTANDING = 4
    HANDOVER_WINDOW = 60.0     # seconds after a join during which ADDs trigger rebalancing

    def __init__(self, transport, membership, storage, my_id):
        self.t = transport
        self.membership = membership
        self.storage = storage
        self.my_id = my_id
        self.pool = ThreadPoolExecutor(max_workers=6)
        self._serve_slots = threading.Semaphore(self.MAX_SERVES)
        self._waiters = {}                  # (fid, idx, peer) -> _Waiter
        self._wlock = threading.Lock()
        self._source_paths = {}             # fid -> path of file I shared
        self._peer_sems = {}                # peer id -> Semaphore (max outstanding)
        self.last_sources = {}              # peer id -> chunks served in last download
        self._src_lock = threading.Lock()

        # handover on join
        self._handover_delay = 1.5
        self._last_join = 0.0
        self._rebalance_lock = threading.Lock()
        self._timer_lock = threading.Lock()
        self._timer = None
        self._stopped = False
        try:
            self.membership.on_change(self._on_member_change)
        except Exception:
            log.exception("[%s] cannot subscribe to membership changes", my_id)

    # ---------- lifecycle ----------
    def start(self):
        for mt, h in ((MsgType.FILE_MANIFEST, self._on_manifest),
                      (MsgType.CHUNK_STORE, self._on_store),
                      (MsgType.CHUNK_REQUEST, self._on_request),
                      (MsgType.CHUNK_DATA, self._on_data),
                      (MsgType.CHUNK_ERROR, self._on_error),
                      (MsgType.REPLICA_UPDATE, self._on_replica)):
            self.t.register_handler(mt, h)

    def stop(self):
        self._stopped = True
        with self._timer_lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        self.pool.shutdown(wait=False, cancel_futures=True)

    # ---------- helpers ----------
    def _alive(self):
        return dict(self.membership.alive_peers())     # excludes me

    def _send_all(self, mtype, payload):
        for addr in self._alive().values():
            self.t.send_reliable(addr, mtype, payload)

    def _announce(self, fid, idx, action):
        p = M.pack_replica(fid, idx, action, self.my_id)
        self._send_all(MsgType.REPLICA_UPDATE, p)

    def expect(self, fid, idx, peer):
        """Register interest in a reply from `peer` for (fid, idx)."""
        w = _Waiter()
        with self._wlock:
            self._waiters[(fid, idx, peer)] = w
        return w

    def forget(self, fid, idx, peer):
        with self._wlock:
            self._waiters.pop((fid, idx, peer), None)

    # ---------- public API ----------
    def list_files(self):
        with self.storage.lock:
            return [f"{m.name} ({m.size} bytes, {m.n_chunks} chunks, id {fid.hex()[:8]})"
                    for fid, m in self.storage.manifests.items()]

    def chunk_holders(self, name):
        m = self.storage.get_manifest(name)
        if m is None:
            return {}
        with self.storage.lock:
            return {i: sorted(self.storage.chunk_map.get((m.file_id, i), set()))
                    for i in range(m.n_chunks)}

    def share_file(self, path):
        """Split a file and spread each chunk to its 2 HRW holders."""
        if not os.path.isfile(path):
            raise TransferError(f"no such file: {path}")
        alive = self._alive()
        ids = list(alive) + [self.my_id]
        if len(ids) < 3:
            raise TransferError("need at least 3 alive peers (including me) to share a file")
        m = build_manifest(path)
        self.storage.add_manifest(m)
        self._source_paths[m.file_id] = path
        self._send_all(MsgType.FILE_MANIFEST, m.pack())
        for idx in range(m.n_chunks):
            data = read_chunk(path, idx, m.chunk_size)
            for h in holders(m.file_id, idx, ids):
                if h == self.my_id:
                    self._store_local(m.file_id, idx, data)
                else:
                    self.t.send_reliable(alive[h], MsgType.CHUNK_STORE,
                                         M.pack_chunk(m.file_id, idx, data))
            time.sleep(0.01)                 # pace sending
        log.info("[%s] shared %s (%d chunks)", self.my_id, m.name, m.n_chunks)
        return m

    # ---------- holder side ----------
    def _store_local(self, fid, idx, data):
        self.storage.store.put(fid, idx, data)
        self.storage.add_holder(fid, idx, self.my_id)
        self._announce(fid, idx, M.REPLICA_ADD)

    def _on_manifest(self, sender, addr, mtype, payload):
        try:
            from p2p.storage.manifest import Manifest
            self.storage.add_manifest(Manifest.unpack(payload))
        except Exception:
            log.exception("[%s] bad manifest from %s", self.my_id, sender)

    def _on_store(self, sender, addr, mtype, payload):
        self.pool.submit(self._store_job, payload, sender)

    def _store_job(self, payload, sender):
        try:
            fid, idx, data = M.unpack_chunk(payload)
            m = self.storage.get_manifest(fid.hex())
            if m is None or idx >= m.n_chunks:
                log.warning("[%s] CHUNK_STORE for unknown file/chunk", self.my_id)
                return
            if hashlib.sha256(data).digest() != m.chunk_hashes[idx]:
                log.warning("[%s] rejected corrupt chunk %d from %s", self.my_id, idx, sender)
                return
            self._store_local(fid, idx, data)
        except Exception:
            log.exception("[%s] store job failed", self.my_id)

    def _on_replica(self, sender, addr, mtype, payload):
        try:
            fid, idx, action, holder = M.unpack_replica(payload)
        except Exception:
            return
        if action == M.REPLICA_ADD:
            self.storage.add_holder(fid, idx, holder)
            # shortly after a join, a new ADD may allow deleting a surplus copy
            if time.monotonic() - self._last_join < self.HANDOVER_WINDOW:
                self._schedule_rebalance(0.5)
        elif action == M.REPLICA_REMOVE:
            self.storage.remove_holder(fid, idx, holder)

    # ---------- handover on join ----------
    def _on_member_change(self, event, peer_id):
        """Membership callback: on join, rebalance after a short settle delay."""
        if event == "join":
            self._last_join = time.monotonic()
            self._schedule_rebalance(self._handover_delay)

    def _schedule_rebalance(self, delay):
        """Debounced: at most one pending rebalance at a time."""
        if self._stopped:
            return
        with self._timer_lock:
            if self._timer is not None:
                return
            t = threading.Timer(delay, self._run_rebalance)
            t.daemon = True
            self._timer = t
            t.start()

    def _run_rebalance(self):
        with self._timer_lock:
            self._timer = None
        if self._stopped:
            return
        try:
            self.rebalance()
        except Exception:
            log.exception("[%s] rebalance failed", self.my_id)

    def rebalance(self):
        """Push chunks to peers that are now HRW holders; drop surplus copies.

        A copy is deleted only after every wanted holder is confirmed, so the
        number of copies never drops below the replication factor.
        """
        with self._rebalance_lock:
            alive = self._alive()
            ids = sorted(list(alive) + [self.my_id])
            with self.storage.lock:
                manifests = list(self.storage.manifests.values())
            for m in manifests:
                for idx in range(m.n_chunks):
                    if self._stopped:
                        return
                    want = holders(m.file_id, idx, ids)
                    have = self.storage.holders_alive(m.file_id, idx, ids)
                    mine = self.storage.store.has(m.file_id, idx)
                    if not mine or not have:
                        continue
                    missing = [p for p in want if p not in have]
                    if missing and min(have) == self.my_id:
                        # lowest-id current holder pushes to each missing wanted peer
                        data = self.storage.store.get(m.file_id, idx)
                        if data is None:
                            continue
                        for p in missing:
                            if p in alive:
                                self.t.send_reliable(alive[p], MsgType.CHUNK_STORE,
                                                     M.pack_chunk(m.file_id, idx, data))
                                time.sleep(0.005)
                    elif self.my_id not in want and not missing:
                        # surplus copy and all wanted holders confirmed
                        self.storage.store.delete(m.file_id, idx)
                        self.storage.remove_holder(m.file_id, idx, self.my_id)
                        self._announce(m.file_id, idx, M.REPLICA_REMOVE)

    # ---------- server side ----------
    def _on_request(self, sender, addr, mtype, payload):
        try:
            fid, idx = M.unpack_request(payload)
        except Exception:
            return
        if not self._serve_slots.acquire(blocking=False):
            self.t.send_reliable(addr, MsgType.CHUNK_ERROR,
                                 M.pack_error(fid, idx, M.ERR_BUSY))
            return
        self.pool.submit(self._serve_job, addr, fid, idx)

    def _serve_job(self, addr, fid, idx):
        try:
            data = self.storage.store.get(fid, idx)
            if data is not None:
                self.t.send_reliable(addr, MsgType.CHUNK_DATA, M.pack_chunk(fid, idx, data))
            else:
                known = self.storage.get_manifest(fid.hex()) is not None
                code = M.ERR_NOT_FOUND if known else M.ERR_UNKNOWN_FILE
                self.t.send_reliable(addr, MsgType.CHUNK_ERROR, M.pack_error(fid, idx, code))
        except Exception:
            log.exception("[%s] serve failed", self.my_id)
        finally:
            self._serve_slots.release()

    # ---------- replies (used by download) ----------
    def _on_data(self, sender, addr, mtype, payload):
        try:
            fid, idx, data = M.unpack_chunk(payload)
        except Exception:
            return
        with self._wlock:
            w = self._waiters.get((fid, idx, sender))
        if w:
            w.data = data
            w.event.set()

    def _on_error(self, sender, addr, mtype, payload):
        try:
            fid, idx, code = M.unpack_error(payload)
        except Exception:
            return
        with self._wlock:
            w = self._waiters.get((fid, idx, sender))
        if w:
            w.error = code
            w.event.set()

    # ---------- download (multi-source, hash check, failover) ----------
    def _peer_sem(self, peer):
        with self._wlock:
            return self._peer_sems.setdefault(
                peer, threading.Semaphore(self.PER_PEER_OUTSTANDING))

    def download(self, name_or_fid_hex, dest_dir, progress_cb=None):
        """Fetch all chunks in parallel from alive replicas, verify, assemble."""
        m = self.storage.get_manifest(name_or_fid_hex)
        if m is None:
            raise TransferError(f"unknown file: {name_or_fid_hex}")
        os.makedirs(dest_dir, exist_ok=True)
        final = os.path.join(dest_dir, m.name)
        part = final + ".part"
        with open(part, "wb") as f:
            f.truncate(m.size)
        self.last_sources = {}
        stop = threading.Event()
        wlock = threading.Lock()
        done = [0]

        def job(idx):
            data, src = self._fetch_chunk(m, idx, stop)
            with wlock:
                with open(part, "r+b") as f:
                    f.seek(idx * m.chunk_size)
                    f.write(data)
                done[0] += 1
                n = done[0]
            with self._src_lock:
                self.last_sources[src] = self.last_sources.get(src, 0) + 1
            log.info("[%s] chunk %d from peer %s", self.my_id, idx, src)
            if progress_cb:
                progress_cb(n, m.n_chunks)

        pool = ThreadPoolExecutor(max_workers=6)     # separate from the serving pool
        futures = [pool.submit(job, i) for i in range(m.n_chunks)]
        try:
            for fut in futures:
                fut.result()
        except Exception:
            stop.set()
            pool.shutdown(wait=False, cancel_futures=True)
            try:
                os.remove(part)
            except OSError:
                pass
            raise
        pool.shutdown(wait=True)

        h = hashlib.sha256()
        with open(part, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        if h.digest() != m.file_hash:
            os.remove(part)
            raise TransferError("file hash mismatch after download")
        os.replace(part, final)
        return final

    def _fetch_chunk(self, m, idx, stop):
        """Return (verified bytes, source peer id). Fails over between replicas."""
        fid = m.file_id
        tries, attempt = {}, 0
        while not stop.is_set():
            local = self.storage.store.get(fid, idx)
            if local is not None and hashlib.sha256(local).digest() == m.chunk_hashes[idx]:
                return local, self.my_id
            alive = self._alive()
            cands = [p for p in self.storage.holders_alive(fid, idx, alive)
                     if tries.get(p, 0) < self.MAX_TRIES]
            if not cands:
                raise TransferError(f"no alive replica left for chunk {idx}")
            peer = cands[(idx + attempt) % len(cands)]     # alternate holders
            attempt += 1
            data = self._request(m, idx, peer, alive[peer], stop)
            if data is not None:
                return data, peer
            tries[peer] = tries.get(peer, 0) + 1
            time.sleep(0.05)
        raise TransferError("download cancelled")

    def _request(self, m, idx, peer, addr, stop):
        """Ask one peer for one chunk. None on error, timeout, bad hash or peer death."""
        fid = m.file_id
        sem = self._peer_sem(peer)
        sem.acquire()
        w = self.expect(fid, idx, peer)
        try:
            self.t.send_reliable(addr, MsgType.CHUNK_REQUEST, M.pack_request(fid, idx))
            deadline = time.monotonic() + self.REQUEST_TIMEOUT
            while time.monotonic() < deadline and not stop.is_set():
                if w.event.wait(0.2):
                    break
                if peer not in self._alive():       # failover: peer left or crashed
                    log.warning("[%s] peer %s gone, switching replica", self.my_id, peer)
                    return None
            if w.data is not None and hashlib.sha256(w.data).digest() == m.chunk_hashes[idx]:
                return w.data
            if w.data is not None:
                log.warning("[%s] corrupt chunk %d from peer %s", self.my_id, idx, peer)
            return None
        finally:
            self.forget(fid, idx, peer)
            sem.release()