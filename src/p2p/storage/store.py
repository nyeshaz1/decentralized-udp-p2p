import os
import time
import threading


class ChunkStore:
    """Chunks on disk: <root>/chunks/<fid hex>_<idx>.chunk"""

    def __init__(self, root):
        self.dir = os.path.join(root, "chunks")
        os.makedirs(self.dir, exist_ok=True)
        self.lock = threading.Lock()

    def _path(self, fid, idx):
        return os.path.join(self.dir, f"{fid.hex()}_{idx}.chunk")

    def put(self, fid, idx, data):
        path = self._path(fid, idx)
        tmp = f"{path}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        for attempt in range(20):               # Windows: target may be open for a moment
            try:
                with self.lock:
                    os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.02 * (attempt + 1))
        os.replace(tmp, path)                   # last try, let the error surface

    def get(self, fid, idx):
        try:
            with open(self._path(fid, idx), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def has(self, fid, idx):
        return os.path.exists(self._path(fid, idx))

    def delete(self, fid, idx):
        try:
            os.remove(self._path(fid, idx))
        except FileNotFoundError:
            pass

    def list(self):
        out = []
        for n in os.listdir(self.dir):
            if n.endswith(".chunk"):
                h, i = n[:-6].split("_")
                out.append((bytes.fromhex(h), int(i)))
        return out