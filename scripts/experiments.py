"""Throughput of the reliable UDP transport vs packet loss (real sockets, localhost).

Usage: python scripts/experiments.py [--mb 1] [--runs 3] [--losses 0 5 10 20]
"""
import argparse
import csv
import os
import statistics
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from p2p.common import config
from p2p.common.protocol import MsgType
from p2p.transport.reliable_udp import ReliableUDP

config.MAX_RETRIES = 30          # live peers must not be declared dead under heavy loss

_port = [49000]


def one_run(total_bytes, loss):
    """Send total_bytes reliably from A to B with `loss` on both sides. Return (secs, retx)."""
    pa, pb = _port[0], _port[0] + 1
    _port[0] += 2
    a = ReliableUDP(1, pa, loss_rate=loss)
    b = ReliableUDP(2, pb, loss_rate=loss)
    a.start()
    b.start()
    msg = os.urandom(200 * 1024)
    n = max(1, total_bytes // len(msg))
    got = []
    b.register_handler(MsgType.CHUNK_DATA, lambda s, ad, t, p: got.append(p == msg))
    try:
        t0 = time.monotonic()
        for _ in range(n):
            a.send_reliable(("127.0.0.1", pb), MsgType.CHUNK_DATA, msg)
        deadline = t0 + 600
        while len(got) < n and time.monotonic() < deadline:
            time.sleep(0.02)
        secs = time.monotonic() - t0
        if len(got) < n or not all(got):
            raise RuntimeError(f"transfer failed at loss {loss}: got {len(got)}/{n}")
        return secs, a.stats["retransmitted"], n * len(msg)
    finally:
        a.stop()
        b.stop()
        time.sleep(0.3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mb", type=float, default=1.0)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--losses", type=int, nargs="+", default=[0, 5, 10, 20])
    args = ap.parse_args()
    total = int(args.mb * 1024 * 1024)

    os.makedirs("results/graphs", exist_ok=True)
    rows, means = [], []
    for pct in args.losses:
        speeds = []
        for r in range(1, args.runs + 1):
            secs, retx, sent = one_run(total, pct / 100)
            mbps = sent / secs / (1024 * 1024)
            speeds.append(mbps)
            rows.append([pct, r, round(secs, 2), round(mbps, 3), retx])
            print(f"loss {pct:2d}%  run {r}: {secs:6.2f} s  {mbps:6.3f} MB/s  retransmits {retx}")
        means.append(statistics.mean(speeds))

    with open("results/throughput_loss.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["loss_percent", "run", "seconds", "throughput_mb_s", "retransmits"])
        w.writerows(rows)

    plt.figure(figsize=(6, 4))
    plt.plot(args.losses, means, marker="o")
    plt.xlabel("Packet loss on each direction (%)")
    plt.ylabel("Throughput (MB/s)")
    plt.title("Reliable UDP throughput vs packet loss")
    plt.grid(True)
    plt.figtext(0.5, 0.01,
                f"{args.mb:g} MB transfer over localhost, mean of {args.runs} runs, window 32, adaptive RTO",
                ha="center", fontsize=8)
    plt.tight_layout(rect=(0, 0.04, 1, 1))
    plt.savefig("results/graphs/throughput_loss.png", dpi=150)
    print("wrote results/throughput_loss.csv and results/graphs/throughput_loss.png")


if __name__ == "__main__":
    main()