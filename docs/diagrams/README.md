# Flow diagrams

Mermaid sources: `join.mmd`, `crash_detection.mmd`, `chat_ordering.mmd`, `download_failover.mmd`. GitHub shows the blocks below as pictures. To get a PNG, paste a `.mmd` file into https://mermaid.live and use Actions > PNG.

## Join (broadcast or bootstrap)

```mermaid
sequenceDiagram
    participant J as New peer J
    participant M as First responder M
    participant X as Other member X
    Note over J: Case 1: no --bootstrap
    J->>M: DISCOVER (broadcast to port 5000, up to 3 tries, 2 s apart)
    M-->>J: DISCOVER_REPLY (unicast, carries M's port)
    Note over J: J uses the first reply and ignores the rest
    Note over J: Case 2: --bootstrap ip:port, J skips discovery and starts here
    J->>M: JOIN (port, name), reliable
    alt id already used by another address
        M-->>J: JOIN_ACK (status 1, ID_IN_USE)
        Note over J: join() raises MembershipError
    else id is free
        M->>M: add J to the peer table
        M-->>J: JOIN_ACK (status 0, member list, file manifests, chunk map)
        M->>X: MEMBER_UPDATE (JOINED, J's id, ip, port)
        J->>J: merge members, replace 0.0.0.0 by M's source IP, call state_consumer once
        J->>X: JOIN (port, name)
        X->>X: add J (no new event if M's update already added it)
        X-->>J: JOIN_ACK
    end
    Note over J,X: From now on every peer sends HEARTBEAT to every other peer, M is no longer needed
```

## Crash detection and graceful leave

```mermaid
sequenceDiagram
    participant A as Peer A
    participant B as Peer B
    participant C as Peer C
    loop every 1 s
        A->>B: HEARTBEAT
        B->>A: HEARTBEAT
        C->>B: HEARTBEAT
        B->>C: HEARTBEAT
    end
    Note over B: B crashes, no LEAVE is sent
    Note over A,C: no packet from B for more than 5 s (PEER_TIMEOUT)
    A->>A: remove B, fire fail event
    A->>C: MEMBER_UPDATE (FAILED, B), reliable
    C->>C: B already removed or removed now, exactly one fail event
    Note over A,C: Second path: the transport gives up on B after 8 retransmissions and calls report_unreachable, which takes the same steps
    Note over A,C: Graceful exit is faster: LEAVE removes the peer at once and fires leave, not fail
```

## Chat ordering and duplicate removal

```mermaid
flowchart TD
    R["CHAT arrives from sender S with chat_seq n"] --> D{"Payload valid?"}
    D -- no --> X1["Drop and log a warning"]
    D -- yes --> F{"First message from S in this session?"}
    F -- yes --> I["expected = n, so a late joiner starts at the first number it sees"]
    F -- no --> C{"Compare n with expected"}
    I --> C
    C -- "n is lower" --> DUP["Duplicate, drop"]
    C -- "n is equal" --> DEL["Deliver to on_message, expected = expected + 1"]
    DEL --> FL{"Is expected waiting in the buffer?"}
    FL -- yes --> DEL2["Deliver it and add 1 to expected, repeat"]
    DEL2 --> FL
    FL -- no --> END["Done"]
    C -- "n is higher" --> B{"Buffer for S holds fewer than 1000?"}
    B -- yes --> HOLD["Hold n in the buffer until the gap is filled"]
    B -- no --> X2["Drop and log a warning"]
    RESET["Peer S sends LEAVE or is declared FAILED"] --> CLR["Forget expected and the buffer for S, a rejoin starts fresh"]
```

## Download with failover

```mermaid
sequenceDiagram
    participant D as Downloader D
    participant A as Holder A
    participant B as Holder B
    D->>D: chunks 0 to n missing, holders per chunk known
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
    D->>B: CHUNK_REQUEST (chunk 2), A's try count plus 1
    B-->>D: CHUNK_DATA (chunk 2)
    D->>D: verify chunk 2, all chunks present
    D->>D: verify file SHA-256, rename .part to the final name
```
