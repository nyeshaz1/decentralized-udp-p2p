import threading

from p2p.storage.manifest import Manifest
from p2p.storage.store import ChunkStore


class StorageManager:
    """Manifests, chunk location map and local chunk store for one peer."""

    def __init__(self, data_dir, my_id):
        self.my_id = my_id
        self.store = ChunkStore(data_dir)
        self.manifests = {}          # fid -> Manifest
        self.chunk_map = {}          # (fid, idx) -> set(holder ids)
        self.lock = threading.RLock()
        for fid, idx in self.store.list():     # chunks already on disk
            self.chunk_map.setdefault((fid, idx), set()).add(my_id)

    def add_manifest(self, m: Manifest):
        with self.lock:
            self.manifests.setdefault(m.file_id, m)

    def get_manifest(self, name_or_fid_hex):
        with self.lock:
            for fid, m in self.manifests.items():
                if m.name == name_or_fid_hex or fid.hex() == name_or_fid_hex:
                    return m
        return None

    def add_holder(self, fid, idx, pid):
        with self.lock:
            self.chunk_map.setdefault((fid, idx), set()).add(pid)

    def remove_holder(self, fid, idx, pid):
        with self.lock:
            s = self.chunk_map.get((fid, idx))
            if s:
                s.discard(pid)

    def holders_alive(self, fid, idx, alive_ids):
        with self.lock:
            return sorted(self.chunk_map.get((fid, idx), set()) & set(alive_ids))

    def export_state(self):
        """-> (manifest payloads, [(fid, idx, [holder ids])])"""
        with self.lock:
            mans = [m.pack() for m in self.manifests.values()]
            cmap = [(fid, idx, sorted(h)) for (fid, idx), h in self.chunk_map.items() if h]
        return mans, cmap

    def import_state(self, manifests, chunk_map):
        """Merge remote knowledge (idempotent, only adds)."""
        for raw in manifests:
            try:
                self.add_manifest(Manifest.unpack(raw))
            except Exception:
                continue
        for fid, idx, hs in chunk_map:
            for h in hs:
                self.add_holder(fid, idx, h)