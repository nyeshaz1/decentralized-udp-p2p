"""Failover experiment: kill a source peer mid-download (real UDP, localhost).

Usage: python scripts/failover_experiment.py [--mb 10] [--runs 3]
"""
import argparse
import csv
import hashlib
import os
import shutil
import statistics
import threading
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from p2p.node import Node

_port = [51000]


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def wait_for(cond, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.1)
    raise RuntimeError("timeout waiting for " + what)


def run(kill, src_file, tag):
    base = _port[0]
    _port[0] += 10
    root = os.path.join("node_data", "exp_" + tag)
    shutil.rmtree(root, ignore_errors=True)
    nodes = {}
    for i in range(1, 6):
        boot = None if i == 1 else ("127.0.0.1", base + 1)
        nodes[i] = Node(i, base + i, name=f"p{i}", bootstrap=boot,
                        data_dir=os.path.join(root, str(i)))
        nodes[i].start()
    try:
        wait_for(lambda: all(len(n.membership.alive_peers()) == 4 for n in nodes.values()),
                 30, "membership")
        m = nodes[1].transfer.share_file(src_file)
        dl = nodes[5]
        wait_for(lambda: all(len(dl.storage.chunk_map.get((m.file_id, i), ())) >= 2
                             for i in range(m.n_chunks)), 60, "replicas")

        info = {"t_kill": None, "t_detect": None}
        dest = os.path.join(root, "dl")

        def kill_victim():
            info["t_kill"] = time.monotonic()
            nodes[2].stop()                      # crash: no LEAVE
            while 2 in dl.membership.alive_peers():
                time.sleep(0.05)
            info["t_detect"] = time.monotonic()

        def progress(done, total):
            if kill and done == 15 and info["t_kill"] is None:
                threading.Thread(target=kill_victim, daemon=True).start()

        t0 = time.monotonic()
        out = dl.transfer.download(m.name, dest, progress_cb=progress)
        total = time.monotonic() - t0
        ok = sha(out) == sha(src_file)
        detect = (info["t_detect"] - info["t_kill"]) if info["t_detect"] else None
        return total, detect, ok
    finally:
        for n in nodes.values():
            try:
                n.stop()
            except Exception:
                pass
        time.sleep(0.5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mb", type=int, default=10)
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()

    os.makedirs("results/graphs", exist_ok=True)
    src = os.path.join("node_data", "failover_src.bin")
    os.makedirs("node_data", exist_ok=True)
    with open(src, "wb") as f:
        f.write(os.urandom(args.mb * 1024 * 1024))

    rows = []
    t, _, ok = run(False, src, "base")
    print(f"baseline (no kill): {t:.2f} s  hash ok={ok}")
    rows.append(["baseline", 0, round(t, 2), "", ok])
    base_t = t

    kills = []
    for r in range(1, args.runs + 1):
        t, d, ok = run(True, src, f"kill{r}")
        print(f"kill run {r}: total {t:.2f} s  detect {d if d is None else round(d, 2)} s  hash ok={ok}")
        rows.append(["kill", r, round(t, 2), "" if d is None else round(d, 2), ok])
        kills.append(t)

    with open("results/failover.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["case", "run", "total_s", "detect_s", "sha256_ok"])
        w.writerows(rows)

    mean_kill = statistics.mean(kills)
    plt.figure(figsize=(5, 4))
    plt.bar(["No failure", "Source killed"], [base_t, mean_kill])
    plt.ylabel("Download time (s)")
    plt.title(f"{args.mb} MB download with and without a source crash")
    plt.figtext(0.5, 0.01, "Real UDP on localhost; kill after 15 chunks; mean of "
                f"{args.runs} runs", ha="center", fontsize=8)
    plt.tight_layout(rect=(0, 0.04, 1, 1))
    plt.savefig("results/graphs/failover.png", dpi=150)
    print(f"extra time caused by the crash: {mean_kill - base_t:.2f} s")
    print("wrote results/failover.csv and results/graphs/failover.png")


if __name__ == "__main__":
    main()