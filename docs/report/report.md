# Decentralized UDP Peer-to-Peer Group Chat and File Sharing

Course: EC330 Computer Networks, NUST. Group: Ayesha (leader), Areesha, Hamza.

## 1. Introduction

We built a serverless group application over UDP for four or more peers. It provides group chat, private messages, and distributed file storage with multi-source download. There is no central server and no central storage: every peer is both client and server. Because UDP gives no reliability, we implemented TCP-like reliability ourselves (Selective Repeat with ACK and SACK, adaptive timeout, fragmentation), without congestion control, which the brief allows.

Requirements and where they are met:

| Requirement | Where it is met |
|---|---|
| Peer discovery and membership | LAN broadcast plus bootstrap peer, heartbeat failure detection (section 5) |
| Group chat, ordered, no duplicates | Per-sender sequence numbers over reliable transport (section 5) |
| Reliable transfer over UDP | `transport/reliable_udp.py` (section 4) |
| Distributed file storage, 2+ copies | 64 KiB chunks, HRW placement, replication factor 2 (section 6) |
| File availability at joining | Manifests and chunk map in JOIN_ACK, chunk handover (section 6) |
| Multi-source download | Parallel chunk requests to different replicas (section 6) |
| Fault tolerance | Failover to another replica mid-download (section 6) |

## 2. Architecture

Layers, top to bottom: CLI, Node, services (membership, chat, storage, transfer), reliable transport, codec, UDP socket. Services never touch sockets; they use only the `Transport` interface. Threads: one receiver thread per socket, one timer thread (retransmission), worker pools for chunk serving and downloading.

| Module | Responsibility |
|---|---|
| `common/` | 24-byte header codec (CRC32), constants, interfaces |
| `transport/` | Sequence numbers, ACK/SACK, RTO, fragmentation, loss simulation |
| `membership/` | Discovery, join, heartbeat, failure detection |
| `chat/` | Ordering and duplicate suppression |
| `storage/` | Manifest, chunker, HRW placement, chunk store |
| `transfer/` | Sharing, serving, download, failover, handover |
| `node.py`, `cli.py` | Wiring and command line |

## 3. Protocol summary

The full specification is in `docs/protocol.md` (version 1.1) and is included as an appendix. Key points:

- Header of 24 bytes, big-endian: magic 0x5032, version, type, flags, session, sender id, seq, ack, payload length, CRC32.
- 16 message types: DISCOVER, DISCOVER_REPLY, JOIN, JOIN_ACK, MEMBER_UPDATE, LEAVE, HEARTBEAT, CHAT, PRIVATE_MSG, ACK, FILE_MANIFEST, CHUNK_STORE, CHUNK_REQUEST, CHUNK_DATA, CHUNK_ERROR, REPLICA_UPDATE.
- Datagram payload at most 1024 bytes; a logical message up to 256 KiB is fragmented and reassembled.
- A session byte lets a restarted peer rejoin with the same id and port.
- Integrity: CRC32 per packet, SHA-256 per chunk and per file.

Main sequences: join (DISCOVER or bootstrap, JOIN, JOIN_ACK, JOIN to all members), chat (reliable CHAT to every peer), download (parallel CHUNK_REQUEST, CHUNK_DATA, hash check, retry on another replica), crash (5 s of heartbeat silence, MEMBER_UPDATE, failover).


## 4. Reliable transport over UDP

### 4.1 Design

| Mechanism | What we implemented |
|---|---|
| Sequence numbers | Per (sender, receiver) pair, starting at 1; unreliable packets use seq 0 |
| Window | Selective Repeat, fixed window of 32 packets |
| Acknowledgements | Standalone ACK for every reliable packet: cumulative ack plus a 32-bit SACK bitmap |
| In-order delivery | Receiver buffers out-of-order packets and delivers in sequence; duplicates are dropped |
| Fragmentation | Messages over 1024 bytes are split into reliable packets (MORE_FRAG flag) and reassembled; maximum message 256 KiB |
| Timeout | Adaptive RTO per RFC 6298 (SRTT, RTTVAR), clamped to 0.2-3 s, doubled when the oldest packet times out |
| Karn's rule | RTT is sampled only from ACKs that cover no retransmitted or SACKed packet |
| Fast retransmit | The oldest packet is resent once 3 later packets are SACKed |
| Failure signal | After 8 retransmissions without any ACK, the peer is reported unreachable (feeds failure detection) |
| Restart handling | A new session byte resets all transport state for that address |
| Congestion control | Not implemented (allowed by the brief) |

### 4.2 Alternatives considered

| Choice | Alternative | Why we chose ours |
|---|---|---|
| Selective Repeat with SACK | Stop-and-wait, Go-Back-N | Only lost packets are resent, so less wasted bandwidth under loss |
| Adaptive RTO | Fixed timeout | Fits both localhost and Wi-Fi latency |
| Fixed window 32 | AIMD congestion window | Congestion control is optional; fixed window is simpler to verify |

### 4.3 Problems found during testing

| Problem | Cause | Fix |
|---|---|---|
| RTT estimate of seconds on localhost | Samples taken from ACKs that jumped over retransmitted packets | Sample only clean ACKs (Karn) |
| Timeout stuck at its 3 s maximum | Backoff applied per packet | Back off only when the oldest packet times out |
| Window stalled after one loss | Waiting for the timer | Fast retransmit after 3 SACKed packets |
| Live peer declared dead under heavy loss | Retry counter never reset | Reset the counter on any ACK or SACK |
| Receiver thread died when a peer was killed (Windows) | ConnectionResetError treated as fatal | Ignore it |

### 4.4 Results: throughput vs packet loss

Setup: real UDP sockets on localhost, simulated loss applied to both directions, 1 MB transfer, 3 runs per point, retry limit raised to 30 so live peers are not declared dead. Every run delivered the data intact.

| Loss per direction | Mean time | Mean throughput | Retransmits |
|---|---|---|---|
| 0% | 0.19 s | about 5.3 MB/s | 0 |
| 5% | 7.5 s | about 0.13 MB/s | about 115 |
| 10% | 12.3 s | about 0.08 MB/s | about 240 |
| 20% | 35.4 s | about 0.027 MB/s | about 610 |

![Throughput vs loss](../../results/graphs/throughput_loss.png)

*Figure 1: Reliable UDP throughput vs packet loss (localhost, 1 MB, mean of 3 runs).*

Reliability holds at every loss level, and throughput falls as loss rises. The drop from 0% to 5% is steep. We did not profile the cause; a plausible explanation is that each lost packet blocks the 32-packet window until it is retransmitted. Because this is localhost with simulated loss, the 0% figure reflects CPU and Python speed, not network capacity.


## 5. Membership, chat and node

Membership (discovery, JOIN/JOIN_ACK, heartbeat, failure detection) and chat (ordering, duplicate suppression) are described in detail in the sections written by Areesha (appendix B). In short:

- A new peer broadcasts DISCOVER on port 5000, or contacts a bootstrap peer given with `--bootstrap`. The bootstrap is not needed after joining.
- JOIN_ACK carries the member list, file manifests and chunk map, then the newcomer sends JOIN to every member.
- Every peer sends a HEARTBEAT each second. A peer silent for 5 s, or unreachable at the transport, is marked failed and removed.
- Chat messages carry a per-sender sequence number; the receiver drops duplicates and delivers in order.

`node.py` wires transport, membership, chat, storage and transfer into one peer. `cli.py` offers `/peers`, `/files`, `/share`, `/download`, `/msg`, `/chunks`, `/stats` and `/quit`; plain text is group chat.

## 6. Distributed storage, download and failover

### 6.1 Sharing and placement

A shared file is split into 64 KiB chunks. Each chunk has a SHA-256 hash listed in a manifest, which also holds the whole-file hash. Each chunk is stored on 2 peers chosen by Rendezvous (HRW) hashing: every peer computes the same ranking from the file id, chunk index and peer id, so no coordinator is needed. Sharing requires at least 3 alive peers, so no peer holds the whole file. Holders verify the chunk hash before storing and announce it with REPLICA_UPDATE.

### 6.2 Multi-source download and failover

The downloader requests chunks in parallel from alive holders, alternating between replicas, with at most 4 outstanding requests per peer. Each chunk is verified against its SHA-256. A request fails on timeout (5 s), a CHUNK_ERROR, a hash mismatch, or when the holder leaves the alive list; the downloader then retries on another replica without restarting. The assembled file is checked against the whole-file hash. If no replica is left, a clear error is raised.

### 6.3 Handover on join

When a peer joins, every peer recomputes placement. The lowest-id current holder of each chunk sends it to the newcomer if the newcomer is now a holder. A surplus copy is deleted only after all wanted holders are confirmed, so copies never drop below 2.

Real-network check: 3 peers shared a 20 MB file (320 chunks), then a fourth peer joined. It took over 134 chunks. A disk check showed every chunk with at least 2 copies (241 with 2, 79 with 3). The extra copies are surplus replicas whose deletion is lazy; this costs storage but never data. This is a known limitation.

### 6.4 Results: failover

Setup: 5 real nodes in one process on localhost, 10 MB file, source peer 2 stopped after 15 chunks without LEAVE, 3 runs. Every download completed with a matching SHA-256.

| Case | Total time | Time to detect the crash |
|---|---|---|
| No failure (baseline) | 4.11 s | n/a |
| Source killed, run 1 | 7.01 s | 4.46 s |
| Source killed, run 2 | 6.30 s | 4.08 s |
| Source killed, run 3 | 7.15 s | 4.73 s |

The crash adds about 2.7 s on average. Detection takes about 4 to 5 s, consistent with the 5 s heartbeat timeout; the downloader keeps fetching from other replicas meanwhile, so the extra time is smaller than the detection time.

![Failover](../../results/graphs/failover.png)

*Figure 2: Download time with and without a source crash (localhost, 10 MB, mean of 3 runs).*

### 6.5 Results: chunk size

Chunk sizes of 16, 32, 64 and 128 KiB were timed on a 5 MB file. Download time fell as chunks grew (about 3.7 s at 16 KiB to 0.6 s at 128 KiB). These runs used the in-memory FakeNetwork, so they reflect per-chunk overhead such as file open and write, not real network behaviour. 256 KiB could not be tested because a chunk message (chunk plus 24 bytes) would exceed the 256 KiB message limit. We kept 64 KiB, the protocol default.

![Chunk size](../../results/graphs/chunk_size.png)

*Figure 3: Download time vs chunk size (FakeNetwork, 5 MB, 3 runs).*


## 7. Team contributions

| Member | Contribution |
|---|---|
| Ayesha (leader) | Protocol specification and shared interfaces, reliable UDP transport, node and CLI, storage and transfer (chunking, HRW placement, share, multi-source download, failover, handover on join), throughput and failover experiments, integration, report assembly |
| Areesha | Membership and chat (codecs, discovery, join, heartbeat, failure detection, ordering), chunk-size experiment, report sections on storage, HRW, download and failover, her own report sections and diagrams |
| Hamza | No code was delivered to the repository. His planned part (storage and transfer) was implemented by Ayesha and Areesha. |

## 8. Limitations

- Surplus replicas are deleted lazily after a join, so some chunks temporarily have 3 copies (storage cost only, no data loss).
- Re-replication after a peer fails is not implemented: after a crash, affected chunks stay at one copy until the peer returns. Downloads still succeed from the remaining replica.
- Sharing requires at least 3 alive peers.
- A chunk message may not exceed 256 KiB, so chunks larger than about 255 KiB are impossible.
- No congestion control and no encryption (optional in the brief).
- Throughput drops sharply under loss (section 4.4); we did not profile the cause.
- Experiments ran on localhost with simulated loss, not on a real wide-area network.
- The CLI prompt is not redrawn after an incoming message (cosmetic).

## 9. How to run

Requirements: Python 3.10 or newer, Windows PowerShell (Linux and macOS also work with the equivalent commands).

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:PYTHONPATH="src"
python -m pytest -q                      # all tests
python scripts/gen_testfiles.py          # creates test files in shared_files/
```

Start peers (one terminal each):

```powershell
python -m p2p.cli --id 1 --port 5001
python -m p2p.cli --id 2 --port 5002 --bootstrap 127.0.0.1:5001
python -m p2p.cli --id 3 --port 5003 --bootstrap 127.0.0.1:5001
python -m p2p.cli --id 4 --port 5004 --bootstrap 127.0.0.1:5001
```

Or open several peers at once with `.\scripts\run_local.ps1 -Peers 4`.

Demo: in peer 1 run `/share shared_files/fileB.bin`, in peer 4 run `/download fileB.bin`, and close peer 2's window during the download. The file still completes and its SHA-256 matches.

Experiments: `python scripts/experiments.py`, `python scripts/failover_experiment.py`, `python scripts/chunk_experiment.py`.

## Appendix A: Protocol specification

See `docs/protocol.md` (version 1.1), included in full in the submitted package.

## Appendix B: Membership, chat and diagrams (Areesha)

The membership and chat sections are in `docs/report/areesha_membership_chat.md`, and the storage, HRW, download and failover sections are in `docs/report/areesha_sections.md`. Flow diagrams (join, crash detection, chat ordering, download with failover) are Mermaid sources in `docs/diagrams/`, rendered in `docs/diagrams/README.md`. All are included in the submitted package.
