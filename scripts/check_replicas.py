import collections
import glob
import os
import sys

root = sys.argv[1] if len(sys.argv) > 1 else "node_data"
copies = collections.defaultdict(list)
for path in glob.glob(os.path.join(root, "*", "chunks", "*.chunk")):
    peer = os.path.normpath(path).split(os.sep)[-3]
    key = os.path.basename(path)[:-6]          # <fid>_<idx>
    copies[int(key.split("_")[1])].append(peer)

n = max(copies) + 1 if copies else 0
hist = collections.Counter(len(copies.get(i, [])) for i in range(n))
print("chunks:", n, " copies histogram:", dict(sorted(hist.items())))
bad = [i for i in range(n) if len(copies.get(i, [])) < 2]
print("chunks with fewer than 2 copies:", len(bad), bad[:30])