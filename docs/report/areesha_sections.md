# Storage, placement, multi-source download and failover

All numbers below come from the code in `src/p2p/storage/` and `src/p2p/transfer/transfer.py`, from `docs/protocol.md`, or from `scripts/chunk_experiment.py` (results in `results/`).

## 1. Distributed storage and replication

**Design.** A shared file is cut into fixed 64 KiB chunks (`CHUNK_SIZE`; the last chunk may be shorter). The seeder builds a manifest holding the file name, size, chunk size, the SHA-256 of the whole file and the SHA-256 of every chunk (`FILE_MANIFEST`), and sends it to all peers. Each chunk is stored on exactly R = 2 peers (`REPLICATION`). A holder checks the chunk against the manifest hash, writes it to disk as `<file id>_<index>.chunk`, and announces it with `REPLICA_UPDATE (ADD)`. Every peer keeps a chunk map `(file id, chunk index) -> set of holder ids`, which a new peer receives in `JOIN_ACK`. Sharing needs at least 3 alive peers, so that no peer ends up holding every chunk.

**Alternative: full copy on every peer (BitTorrent seeding).** Every peer that has the file keeps all of it.

| | Full copy on every peer | Fixed R = 2 replicas per chunk (chosen) |
|---|---|---|
| Storage per peer (5 MB file, 5 peers) | 5 MB | about 2 MB (2/5 of the file) |
| Total storage | 25 MB | 10 MB |
| Data lost when one peer leaves | none | none (a second copy exists) |
| Data lost when two peers fail together | none until all fail | some chunks (both holders gone) |
| Work when a peer joins or leaves | copy the whole file to the joiner | move only the chunks it now owns or lost |
| Complexity | lowest | needs placement, a chunk map and re-replication |

**Why.** The project requires that no single peer holds a complete file and that one peer leaving never loses data. A full copy breaks the first rule and costs N times the storage. R = 2 meets both rules at 2/N of the file per peer. The price is that two simultaneous failures can lose chunks. R = 3 would tolerate two failures but would cost 50% more storage and replication traffic (3 copies instead of 2).

**Known limitation.** The seeder still has the original file on its own disk, outside the chunk store, so the "no complete copy" rule applies to the distributed chunks, not to the seeder's source file.

## 2. Chunk placement: rendezvous (HRW) hashing

**Design.** For peer p, file id f and chunk index i, the score is the first 8 bytes of SHA-256(f, i as u32, p as u32), read as an unsigned number. The holders of chunk i are the R = 2 alive peers with the highest score, with ties going to the lower peer id (`placement.holders`). Every peer computes the same answer from the same list of alive peers, so no coordinator and no placement table is needed.

**Alternatives.**
- **Round-robin:** chunk i goes to peers `i mod N` and `(i+1) mod N` in sorted id order. It is perfectly balanced and trivial, but changing N changes almost every assignment.
- **Consistent-hash ring:** peers and chunks are hashed onto a ring and a chunk goes to the next R peers clockwise. It moves few chunks on a join, but it needs a sorted ring and many virtual nodes per peer for an even spread.

I measured the real `holders()` function against round-robin over 1000 chunks:

| Measure | Round-robin | HRW (implemented) |
|---|---|---|
| Chunks whose holder set changes when a 6th peer joins 5 peers | 86.4% | 32.9% (theory: 2/6 = 33.3%) |
| Chunks whose holder set changes when 1 of 6 peers leaves | 86.7% | 34.3% (theory: 2/6) |
| Copies per peer, 80 chunks on 5 peers (ideal 32) | exactly balanced | 38, 26, 33, 33, 30 |
| Copies per peer, 20 files x 80 chunks (ideal 640) | exactly balanced | 621, 663, 614, 603, 699 |

**Why.** With HRW only the chunks the new peer wins (about R/(N+1) of them) move, while round-robin would reshuffle about 86% of the data on every join or leave. HRW gives the same minimal movement as a consistent-hash ring with far less code: no ring, no virtual nodes, no state. Its balance is statistical: within about 10% of ideal over 1600 chunks, but up to 19% off for a single 80-chunk file (38 copies on one peer against an ideal of 32), which is good enough here. Its cost is O(N) score computations per chunk, which is negligible for a group of tens of peers. For thousands of peers a ring (O(log N) lookup) would be the better choice.

## 3. Multi-source download

**Design (`TransferService.download`).**
1. The downloader preallocates a `.part` file of the full size and starts 6 worker threads, each fetching one chunk at a time.
2. For each chunk it first checks its own chunk store (and verifies the hash). Otherwise it takes the list of alive holders and picks one by `(chunk index + attempt) mod number of holders`, which alternates between the two replicas. This spreads the requests over at least two peers.
3. At most 4 `CHUNK_REQUEST`s are outstanding per peer (`PER_PEER_OUTSTANDING`). A serving peer handles at most 8 requests at a time and answers `CHUNK_ERROR (BUSY)` beyond that.
4. Each `CHUNK_DATA` is checked against `chunk_hashes[idx]` and written at offset `idx * chunk_size`.
5. When all chunks are in, the whole file is checked against `file_hash` and renamed from `.part` to its final name. A mismatch deletes the file and raises an error.

**Alternatives.**

| Strategy | How it works | Fit for this project |
|---|---|---|
| In-order ranges from mirrors (HTTP range requests) | request ranges in sequence from different sources | simple, but the slowest source blocks the in-order front |
| Random chunk selection | pick any still-needed chunk | no ordering problem, but needs the holder list for each pick |
| Rarest first (BitTorrent) | fetch the chunk with the fewest holders first | useful when availability differs a lot |

**Why.** Placement gives every chunk exactly 2 holders from the start, so there is no "rare" chunk to protect and rarest-first adds almost nothing. Chunks are independent, so workers can fetch in any order, and alternating the replica by index keeps both sources busy. A 4-request window per peer keeps each link filled without flooding a slow peer.

**Chunk-size experiment.** I downloaded a 5 MB file on a 5-peer group (R = 2) with chunk sizes of 16, 32, 64 and 128 KiB, 3 runs each, on a Windows laptop, and checked the SHA-256 of every result. 256 KiB cannot be tested: `protocol.md` limits one logical message to 256 KiB and a chunk message is the chunk plus 24 bytes, so this is a design constraint. Two settings were used. The plain in-process `FakeNetwork` has no bandwidth or delay. The emulated setting adds 5 ms one-way latency and 100 Mbit/s per link (an estimate of a Wi-Fi LAN, not a measurement).

| Chunk size | Chunks | Plain FakeNetwork (s) | Emulated links (s) | Time per chunk, plain / emulated (ms) |
|---|---|---|---|---|
| 16 KiB | 320 | 3.69 ± 0.11 | 3.78 ± 0.10 | 11.5 / 11.8 |
| 32 KiB | 160 | 1.86 ± 0.01 | 1.87 ± 0.03 | 11.6 / 11.7 |
| 64 KiB | 80 | 1.07 ± 0.04 | 0.97 ± 0.02 | 13.3 / 12.1 |
| 128 KiB | 40 | 0.62 ± 0.03 | 0.53 ± 0.01 | 15.4 / 13.2 |

(mean ± standard deviation of 3 runs)

![Download time vs chunk size, emulated links](../../results/graphs/chunk_size_emulated.png)

*Figure 1: Download time of a 5 MB file vs chunk size on emulated links (5 ms latency, 100 Mbit/s per link).*

![Download time vs chunk size, plain FakeNetwork](../../results/graphs/chunk_size.png)

*Figure 2: The same experiment on the plain FakeNetwork.*

**Reading the result.**
- Download time is almost proportional to the number of chunks. Doubling the chunk size roughly halves the time: 3.78 s, 1.87 s, 0.97 s and 0.53 s on the emulated links. Going from 16 KiB to 64 KiB cuts the time by 74%, and going from 64 KiB to 128 KiB cuts it by another 46%. There is no point where the curve flattens in this range.
- The cost per chunk is about 12 ms in both settings (11.5 to 15.4 ms), so on this machine a fixed cost for each chunk dominates the time, not the transfer of the bytes. The emulated delay of 5 ms per direction adds almost nothing, because the 6 download workers overlap the waiting.
- A likely cause of the fixed cost is file handling: `download()` opens, writes and closes the `.part` file for every chunk inside one lock, and every chunk is also read from a file on the holder. I did not profile this, so it is a hypothesis. Keeping one file handle open for the whole download would probably reduce the cost, but I have not tested it.
- These are results from one laptop on an in-process simulation. A real network or a machine with faster file access could show a different curve, so the absolute times should not be read as predictions for the demo.

**Why 64 KiB.** This experiment does not show a best chunk size at 64 KiB: on this laptop 128 KiB downloaded the file 46% faster (0.53 s instead of 0.97 s on the emulated links). The size of 64 KiB is fixed as the default in `protocol.md` (`CHUNK_SIZE`; the manifest carries `chunk_size`, so other values are possible), and the reasons for it were not part of the experiment:
- A failed request wastes at most one chunk, so a smaller chunk means finer-grained failover.
- At 64 KiB a chunk is sent as about 64 datagrams of the 1024-byte payload (128 at 128 KiB), so a lost datagram is a small retransmission.
- It leaves headroom under the 256 KiB message limit, which 256 KiB chunks would exceed.

The trade-off is therefore about 0.4 s saved on a 5 MB file with 128 KiB, against finer failover and smaller retransmissions at 64 KiB. For the demo, where a source peer is killed during a download, keeping 64 KiB is a reasonable choice, but this report only shows the speed side of the trade-off.

## 4. Failover during a download

**Design.** Each chunk is fetched by `_fetch_chunk`, which loops until it has a verified chunk or runs out of replicas:
- A request counts as failed if the reply does not arrive within 5 s (`REQUEST_TIMEOUT`), if the holder leaves the alive list (checked every 0.2 s, so a `FAILED` event from the heartbeat timeout of 5 s, from `MEMBER_UPDATE`, or from the transport's unreachable report is picked up quickly), if the holder answers `CHUNK_ERROR`, or if the chunk fails its SHA-256 check.
- After a failure the holder's try count goes up and the next holder in the alive list is used. A holder is dropped for that chunk after 3 tries (`MAX_TRIES`).
- Only the chunks that were assigned to the dead peer are fetched again. The chunks already received are kept.
- If no alive holder is left for a chunk, the download stops with `no alive replica left for chunk N`, the `.part` file is deleted and the other workers are cancelled.

**Tested.** `test_download_survives_killed_source` kills a source after 5 chunks and the file still arrives with an identical SHA-256. `test_download_recovers_from_corrupt_replica` corrupts every chunk on one peer and the download still completes from the other replica. `test_download_fails_clearly_when_no_replica` kills both holders of one chunk and expects the clear error. The leader's demo (20 MB file, source peer killed mid-download) gave an identical SHA-256.

**Alternatives.**

| Approach | Behaviour on source failure | Cost |
|---|---|---|
| Restart the whole download | start again from chunk 0 | wastes all received data |
| One source, resume from a bitmap | wait for the same peer or fail | no benefit from replication |
| Per-chunk replica switch (implemented) | redo only the lost chunks on the other replica | needs the holder list and a per-chunk try count |

**Why.** Replication exists to survive exactly this case, so the downloader switches replica per chunk and loses at most the requests in flight. The cost is a delay of up to 5 s before the failure is noticed (the request timeout or the peer timeout). A known weakness is that a `BUSY` answer also counts as one of the 3 tries on that holder.

### Flow diagram: download with failover

```mermaid
sequenceDiagram
    participant D as Downloader D
    participant A as Holder A
    participant B as Holder B
    D->>D: chunks 0..n missing, holders per chunk known
    par chunks from A
        D->>A: CHUNK_REQUEST (chunk 0)
        A-->>D: CHUNK_DATA (chunk 0)
    and chunks from B
        D->>B: CHUNK_REQUEST (chunk 1)
        B-->>D: CHUNK_DATA (chunk 1)
    end
    D->>D: verify SHA-256 of each chunk
    D->>A: CHUNK_REQUEST (chunk 2)
    Note over A: A crashes
    Note over D: no reply in 5 s, or A leaves the alive list
    D->>B: CHUNK_REQUEST (chunk 2), A's try count +1
    B-->>D: CHUNK_DATA (chunk 2)
    D->>D: verify chunk 2, all chunks present
    D->>D: verify file SHA-256, rename .part to final name
```

### Flow diagram: fetching one chunk

```mermaid
flowchart TD
    S[Need chunk i] --> L{Valid copy in own store?}
    L -- yes --> OK[Write chunk at offset i x chunk size]
    L -- no --> H[List alive holders with fewer than 3 tries]
    H --> E{Any holder left?}
    E -- no --> F[Fail: no alive replica left for chunk i]
    E -- yes --> P[Pick holder by index plus attempt, send CHUNK_REQUEST]
    P --> R{Verified CHUNK_DATA in 5 s?}
    R -- yes --> OK
    R -- "no: timeout, error, bad hash or holder gone" --> T[Add 1 to that holder's tries]
    T --> H
```

If your report tool does not render Mermaid, paste each block into mermaid.live and export it as a PNG.
