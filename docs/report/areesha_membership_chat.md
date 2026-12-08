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
