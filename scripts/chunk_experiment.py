"""Chunk-size experiment: download time of a 5 MB file vs chunk size.

Runs on the in-process FakeNetwork (no real bandwidth or latency). For each
chunk size a fresh 5-peer group is built, peer 1 shares the file, and peer 5
downloads it; only the download() call is timed. Every downloaded file is
checked against the original SHA-256.

Usage (from the repo root, PowerShell):
    $env:PYTHONPATH="src"
    python scripts/chunk_experiment.py
    python scripts/chunk_experiment.py --latency-ms 5 --mbps 100 --tag emulated
Outputs: results/chunk_size[_tag].csv and results/graphs/chunk_size[_tag].png

Note: 256 KiB is not tested. protocol.md limits one logical message to
256 KiB and a chunk message is chunk + 24 bytes, so it cannot be sent.
"""
import argparse
import csv
import functools
import hashlib
import heapq
import itertools
import os
import statistics
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from fake_transport import FakeNetwork                      # noqa: E402
from p2p.storage.chunker import build_manifest              # noqa: E402
from p2p.storage.manager import StorageManager              # noqa: E402
from p2p.transfer import transfer as transfer_mod           # noqa: E402
from p2p.transfer.transfer import TransferService           # noqa: E402

N_PEERS = 5
SOURCE, DOWNLOADER = 1, 5


class StubMembership:
    """Fixed peer table, same as tests/test_transfer.py."""

    def __init__(self, peers, my_id):
        self.peers, self.my_id = peers, my_id

    def alive_peers(self):
        return {i: a for i, a in self.peers.items() if i != self.my_id}

    def on_change(self, cb):
        pass


class LinkEmulatedNetwork(FakeNetwork):
    """FakeNetwork with a per-link one-way latency and bandwidth limit.

    Each (sender, receiver) link serialises its messages: a message leaves when
    the link is free, takes len*8/bandwidth to transmit, then arrives after the
    latency. One delivery thread releases messages in (arrival time, send
    order), so every link keeps its order exactly (a Timer per message would
    reorder messages that arrive within the same clock tick). With
    latency_ms=0 and mbps=0 it behaves exactly like FakeNetwork.
    """

    def __init__(self, latency_ms=0.0, mbps=0.0):
        super().__init__()
        self.latency, self.mbps = latency_ms / 1000.0, mbps
        self._link_free = {}
        self._heap = []
        self._seq = itertools.count()
        self._cv = threading.Condition()
        self._pump_thread = None

    def _deliver(self, src, dst, msg_type, payload, reliable):
        if self.latency <= 0 and self.mbps <= 0:
            return FakeNetwork._deliver(self, src, dst, msg_type, payload, reliable)
        tx = len(payload) * 8 / (self.mbps * 1e6) if self.mbps > 0 else 0.0
        with self._cv:
            now = time.monotonic()
            start = max(now, self._link_free.get((src.addr, dst), 0.0))
            self._link_free[(src.addr, dst)] = start + tx
            due = start + tx + self.latency
            heapq.heappush(self._heap, (due, next(self._seq),
                                        (src, dst, msg_type, payload, reliable)))
            if self._pump_thread is None:
                self._pump_thread = threading.Thread(target=self._pump, daemon=True)
                self._pump_thread.start()
            self._cv.notify()

    def _pump(self):
        """Release queued messages when they are due, in order."""
        while True:
            with self._cv:
                while not self._heap:
                    self._cv.wait()
                delay = self._heap[0][0] - time.monotonic()
                if delay > 0:
                    self._cv.wait(delay)
                    continue
                _, _, args = heapq.heappop(self._heap)
            FakeNetwork._deliver(self, *args)


def sha256_of(path):
    """SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def make_group(tmp, latency_ms, mbps):
    """Build N_PEERS fake peers with storage and transfer services."""
    net = LinkEmulatedNetwork(latency_ms, mbps)
    peers = {i: ("127.0.0.1", 6000 + i) for i in range(1, N_PEERS + 1)}
    nodes = {}
    for i in peers:
        t = net.create(i, 6000 + i)
        sm = StorageManager(os.path.join(tmp, f"n{i}"), i)
        ts = TransferService(t, StubMembership(peers, i), sm, i)
        ts.start()
        t.start()
        nodes[i] = (t, sm, ts)
    return nodes


def one_run(chunk_kib, size_mb, latency_ms, mbps):
    """Share and download once; return (n_chunks, seconds, sha_ok)."""
    original_builder = transfer_mod.build_manifest
    # share_file() calls build_manifest(path) with the default chunk size, so
    # the script swaps in a version with the chunk size under test.
    transfer_mod.build_manifest = functools.partial(
        build_manifest, chunk_size=chunk_kib * 1024)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            nodes = make_group(tmp, latency_ms, mbps)
            src = os.path.join(tmp, "exp.bin")
            with open(src, "wb") as f:
                f.write(os.urandom(size_mb * 1024 * 1024))
            m = nodes[SOURCE][2].share_file(src)
            deadline = time.time() + 120
            while time.time() < deadline:               # wait until 2 copies everywhere
                if all(len(sm.chunk_map.get((m.file_id, i), ())) == 2
                       for _, sm, _ in nodes.values() for i in range(m.n_chunks)):
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError("chunks did not settle in time")
            t0 = time.perf_counter()
            out = nodes[DOWNLOADER][2].download("exp.bin", os.path.join(tmp, "dl"))
            elapsed = time.perf_counter() - t0
            ok = sha256_of(out) == sha256_of(src)
            for t, _, ts in nodes.values():
                t.stop()
                ts.stop()
            return m.n_chunks, elapsed, ok
    finally:
        transfer_mod.build_manifest = original_builder


def make_graph(rows, sizes, size_mb, runs, path, latency_ms, mbps):
    """Plot mean download time (error bars = std dev) against chunk size."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    means, stds = [], []
    for s in sizes:
        times = [r["download_s"] for r in rows if r["chunk_kib"] == s]
        means.append(statistics.mean(times))
        stds.append(statistics.pstdev(times))
    fig, ax = plt.subplots(figsize=(7, 4.6))
    ax.errorbar(sizes, means, yerr=stds, fmt="o-", capsize=4, color="tab:blue",
                label="mean ± std dev")
    for s in sizes:
        pts = [r["download_s"] for r in rows if r["chunk_kib"] == s]
        ax.scatter([s] * len(pts), pts, color="tab:orange", zorder=3, s=18,
                   label="single run" if s == sizes[0] else None)
    ax.set_xscale("log", base=2)
    ax.set_xticks(sizes)
    ax.set_xticklabels([str(s) for s in sizes])
    ax.set_xlabel("Chunk size (KiB)")
    ax.set_ylabel("Download time (seconds)")
    ax.set_title(f"Download time of a {size_mb} MB file vs chunk size")
    ax.grid(True, alpha=0.3)
    ax.legend()
    if latency_ms > 0 or mbps > 0:
        link = f"emulated links ({latency_ms:g} ms one-way latency, {mbps:g} Mbit/s per link)"
    else:
        link = "in-process FakeNetwork (no real bandwidth or latency)"
    fig.text(0.5, 0.01,
             f"Figure: {size_mb} MB file, {N_PEERS} peers, replication R=2, {link}, "
             f"{runs} runs per size.\n"
             "256 KiB not tested: protocol.md limits a message to 256 KiB (chunk + 24 bytes).",
             ha="center", fontsize=7.5)
    fig.tight_layout(rect=(0, 0.07, 1, 1))
    fig.savefig(path, dpi=150)
    plt.close(fig)


def main():
    """Run the experiment and write the CSV and graph."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mb", type=int, default=5, help="file size in MB (default 5)")
    ap.add_argument("--runs", type=int, default=3, help="runs per chunk size (default 3)")
    ap.add_argument("--sizes", type=int, nargs="+", default=[16, 32, 64, 128],
                    help="chunk sizes in KiB (default 16 32 64 128)")
    ap.add_argument("--latency-ms", type=float, default=0.0,
                    help="emulated one-way link latency in ms (default 0 = plain FakeNetwork)")
    ap.add_argument("--mbps", type=float, default=0.0,
                    help="emulated per-link bandwidth in Mbit/s (default 0 = unlimited)")
    ap.add_argument("--tag", default="", help="suffix for output names, e.g. emulated")
    args = ap.parse_args()
    if max(args.sizes) >= 256:
        sys.exit("chunk size must be below 256 KiB (protocol.md message limit)")

    os.makedirs(os.path.join(ROOT, "results", "graphs"), exist_ok=True)
    rows = []
    for kib in args.sizes:
        for run_no in range(1, args.runs + 1):
            n_chunks, secs, ok = one_run(kib, args.mb, args.latency_ms, args.mbps)
            rows.append({"chunk_kib": kib, "run": run_no, "n_chunks": n_chunks,
                         "download_s": round(secs, 4),
                         "throughput_mb_s": round(args.mb / secs, 3), "sha256_ok": ok})
            print(f"chunk {kib:>3} KiB run {run_no}: {n_chunks:>3} chunks, "
                  f"{secs:6.2f} s, {args.mb / secs:6.2f} MB/s, sha ok={ok}", flush=True)
            if not ok:
                sys.exit("SHA-256 mismatch: aborting")

    suffix = f"_{args.tag}" if args.tag else ""
    csv_path = os.path.join(ROOT, "results", f"chunk_size{suffix}.csv")
    with open(csv_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    png_path = os.path.join(ROOT, "results", "graphs", f"chunk_size{suffix}.png")
    make_graph(rows, args.sizes, args.mb, args.runs, png_path, args.latency_ms, args.mbps)
    print(f"wrote {csv_path}\nwrote {png_path}")


if __name__ == "__main__":
    main()
