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
# Discovery, membership, failure detection and group chat

This part describes `src/p2p/membership/` (membership.py, messages.py) and `src/p2p/chat/` (chat.py, messages.py). Timings come from `src/p2p/common/config.py` and the constants at the top of `membership.py`. The message layouts are in `docs/protocol.md`. Flow diagrams are in `docs/diagrams/` (join, crash detection, chat ordering).

## 1. Peer discovery (broadcast and bootstrap)

**Design.** A new peer can find the group in two ways.
- **Broadcast (default).** The peer sends `DISCOVER` (payload: its own port) to `255.255.255.255:5000`, up to 3 times, 2 s apart. Every peer that hears it answers with a unicast `DISCOVER_REPLY` to the sender's source IP and the port from the payload. The new peer uses the **first** reply and ignores the others. If nobody answers after 3 tries (about 6 s), it runs alone as the first peer.
- **Bootstrap.** With `--bootstrap ip:port` the peer skips discovery and sends `JOIN` straight to that peer. If no `JOIN_ACK` arrives within 6 s, `join()` raises `MembershipError("bootstrap unreachable")`. It does not run alone, because the user explicitly asked to join that peer.

Peers learn each other's IP from the **source address of the packet**, and the payload only carries the listening port. A peer therefore never needs to know its own IP, which is unreliable on a machine with several network adapters. `DISCOVER` and `DISCOVER_REPLY` are unreliable (plain UDP), and the 3 retries cover a lost packet. After joining, no special peer is needed any more.

**Alternatives.**

| Option | How it finds the group | Problem for this project |
|---|---|---|
| Central tracker | ask a well-known server for the peer list | single point of failure, which the project forbids |
| IP multicast | send to a multicast group address | needs multicast support (IGMP) on the network, which Wi-Fi and hotspots often block |
| Flooding or a DHT | ask neighbours, forward the query | more traffic or more machinery than a group of a few peers needs |
| Broadcast only | `DISCOVER` on the LAN | fails on networks that block broadcast, with no fallback |
| **Broadcast plus bootstrap (chosen)** | broadcast first, or join a named peer | needs one known address only when broadcast does not work |

**Why.** Broadcast needs no configuration on a single LAN, and an explicit bootstrap address is the fallback when broadcast is blocked or the peers are on different subnets. Both end in the same `JOIN` step, so the rest of the protocol does not care how the group was found.

**Limitations.** `255.255.255.255` leaves a machine through one network adapter only, which may not be the Wi-Fi one if VPN or virtual adapters exist. Some routers and hotspots drop broadcast packets. The first peer waits about 6 s before it starts alone. Nothing authenticates a reply, so any host can answer `DISCOVER`. The hotspot test (`docs/report/hotspot_test.md`) checks the first two on real laptops.

## 2. Membership and JOIN / JOIN_ACK

**Design.** Every peer keeps a table `peer id -> (ip, port, name, last seen)` of all alive peers. The join procedure follows `protocol.md` 6.1 (see `docs/diagrams/join.mmd`):
1. J sends `JOIN` (port, name) to M, the peer it found by broadcast or bootstrap.
2. M checks the id. If the id is already used by a **different address**, M answers `JOIN_ACK` with status 1 (`ID_IN_USE`) and `join()` raises `MembershipError`.
3. Otherwise M adds J and answers `JOIN_ACK` (status 0) holding the member list, the file manifests and the chunk map (from `state_provider`). M's own entry in the list has the IP `0.0.0.0`, and J replaces it with the source IP of the `JOIN_ACK` packet.
4. M sends `MEMBER_UPDATE (JOINED, J)` to all other members, only if J was new.
5. On the first `JOIN_ACK`, J merges the member list, ignores any entry with its own id, calls `state_consumer` once, and sends `JOIN` to every other member. They add J, answer `JOIN_ACK`, and do not report a second join if M's update already added J.

All of these are reliable messages, and `on_change` reports only real changes, so each peer sees exactly one `join` event per new peer.

**Cost.** For a group of N peers (including M) and one joiner, a join takes 1 `JOIN` + 1 `JOIN_ACK` to M, `N-1` `MEMBER_UPDATE`, `N-1` `JOIN` and `N-1` `JOIN_ACK`, which is **3N-1 application messages**. A fourth peer joining a group of 3 costs 8.

**Alternatives.**

| Option | Idea | Trade-off |
|---|---|---|
| Central registry | one server holds the member list | single point of failure |
| Gossip only, SWIM style | members learn through random exchanges | constant load per peer and scales further, but is slower to converge and harder to implement |
| M tells everyone, J contacts nobody | one peer announces J | J depends on M's gossip, and J does not know the others reached it |
| **J contacts every member, M also announces (chosen)** | both paths | about 3N messages per join, but J and every member learn each other directly |

**Why.** A group of a few peers can afford 3N messages per join, and full-mesh knowledge is what chat and multi-source download need anyway. Having J contact every member means J does not rely on gossip. The announcement from M adds a second path, so a member still learns about J if J's own `JOIN` is delayed. The file manifests and chunk map travel inside `JOIN_ACK`, so a new peer knows the shared files and chunk holders immediately.

**Limitations.** Only the peer J contacts can detect an id clash. Names are not unique. Two peers joining at the same moment are handled by the same two paths, but the tests add joiners one at a time. The cost grows linearly with the group, so this design is meant for tens of peers, not thousands (see Part A of the assignment).

## 3. Heartbeat and failure detection

**Design.** Every 1 s (`HEARTBEAT_INTERVAL`) each peer sends `HEARTBEAT` (a 4-byte tick counter) to every alive peer, unreliably. Each heartbeat or other membership message from a known peer refreshes that peer's last-seen time. A peer silent for more than 5 s (`PEER_TIMEOUT`) is declared **failed** (see `docs/diagrams/crash_detection.mmd`):
- it is removed from the table, a `fail` event is fired, and `MEMBER_UPDATE (FAILED)` is sent reliably to the others;
- a receiver that still has the peer removes it too and fires its own `fail` event, and it does **not** forward the update, so there is no message storm;
- a second detection path exists: if the transport gives up on a peer after 8 retransmissions (`MAX_RETRIES`, retransmission timer between 0.2 s and 3 s), it calls `report_unreachable`, which takes the same steps;
- heartbeats from a peer that is not in the table are ignored, so a peer wrongly declared failed has to rejoin with `JOIN`.

A graceful exit sends `LEAVE` to everyone and waits up to 1 s. Receivers remove the peer at once and fire `leave`, so a normal exit is noticed immediately, while a crash takes up to about 6 s (the 5 s timeout plus up to one check interval).

**Cost.** A heartbeat is 28 bytes (24-byte header + 4-byte tick), about 56 bytes on the wire with UDP/IP headers. All-to-all heartbeats mean `N(N-1)` packets per second: 12 packets/s (about 670 bytes/s) for 4 peers, but 9,900 packets/s for 100 peers (about 5.4 KB/s per peer).

**Alternatives.**

| Option | Idea | Trade-off |
|---|---|---|
| Heartbeats to a tracker | one server watches everyone | single point of failure |
| Ping-ack with indirect probes (SWIM) | probe a random peer per round, ask others to probe if it is silent | constant load per peer and fewer false alarms, but more complex |
| Reliable heartbeats | heartbeat sent with retransmission | delays the failure signal and wastes traffic on a dead peer |
| **All-to-all unreliable heartbeats (chosen)** | every peer watches every peer | cost grows as N squared, but it is simple and detects within seconds |

**Why.** Heartbeats are unreliable on purpose: losing one is harmless, because the timeout is 5 heartbeats long. A false failure by chance needs about 5 heartbeats lost in a row, with probability about `p^5` per window: 0.24% at 30% loss and about 0.00003% at 5% loss. The all-to-all cost is tiny for the group sizes in this project and would be the first thing to replace with SWIM for hundreds of peers.

**Limitations.** A crash is noticed only after up to about 6 s, and until then transfers and chat to that peer keep retrying. Different peers can briefly have different views, for example after a network partition. A peer that was only slow has to rejoin after being removed.

## 4. Chat ordering and duplicate removal

**Design.** A group message is sent by the sender itself to every alive peer (full mesh), over the reliable transport. Each sender numbers its group messages `chat_seq = 1, 2, 3, ...` (private messages use no number). Each receiver keeps, per sender, `expected` and a buffer of held messages (`docs/diagrams/chat_ordering.mmd`):
- `expected` starts at the **first number seen** from that sender, so a peer that joins late receives only new messages;
- a number below `expected` is a duplicate and is dropped;
- a number equal to `expected` is delivered, then any consecutive held messages are delivered too;
- a number above `expected` is held until the gap is filled, with at most 1000 held messages per sender (more are dropped and logged);
- the state of a sender is erased when it leaves or fails, so a rejoin starts fresh.

One delivery thread passes messages to `on_message`, outside every lock, so the order decided by the checks is the order the user sees.

Example, sender S, first number seen is 5: arrivals 5, 7, 6, 5 are delivered as 5 (immediately), then 7 is held, 6 is delivered followed by 7, and the last 5 is dropped as a duplicate. The parts of this example are tested in `tests/test_chat.py` (`test_late_start_session_still_reorders`, `test_duplicate_is_dropped`).

**Cost.** A group message costs `N-1` reliable messages, so a chat line in a group of 4 is 3 packets (plus their acknowledgements).

**Alternatives.**

| Option | Ordering | Trade-off |
|---|---|---|
| Server relay (IRC) | one total order, set by the server | single point of failure and an extra hop |
| Pubsub gossip | none unless added | scales to large groups, but is more complex and has no ordering of its own |
| Total order (sequencer, Lamport clocks) | same order on every screen | needs a coordinator or extra rounds |
| **Per-sender numbers over a full mesh (chosen)** | in order for each sender | no common order between different senders |

**Why.** The requirement is that messages from the same sender arrive in order and without duplicates, which is exactly per-sender order. A sequence number per sender achieves it with one integer in each message and no coordinator. The transport already delivers each pair's messages in order and exactly once, so the chat layer is a second line of defence against reordering, duplicates and a restarted sender. Full mesh is the highest-ranked choice for the group sizes here (Part A).

**Limitations.**
- Two senders' messages can appear in a different interleaving on different screens, because there is no total order.
- A late joiner gets no history.
- **Fast restart (found by testing).** If a peer crashes and restarts with the same id and address **before the others declare it failed** (within the 5 s timeout), its heartbeats keep it in the table and its new `JOIN` is treated as a refresh, so the receivers' chat state is not reset. Its first messages (numbers 1, 2, 3) are then dropped as duplicates until its numbers pass the old count. In a test with the fake network (1.5 s timeout), 3 messages sent right after the restart never arrived, while later ones did. Waiting for the timeout before restarting, or using a new id, avoids it. One possible fix is to reset the chat state of a sender when the transport sees a new session from its address; this is not implemented.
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
