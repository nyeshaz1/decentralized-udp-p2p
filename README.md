# Decentralized UDP P2P Chat and File Sharing

EC330 Computer Networks project. Serverless group chat and distributed file storage over UDP, with multi-source download and failover. Python 3.10+, standard library only (pytest and matplotlib for tests and graphs).

Team: Ayesha (leader), Areesha, Hamza.

## Features
- Peer discovery by LAN broadcast or a bootstrap peer; heartbeat failure detection
- Group chat (ordered, no duplicates) and private messages
- Reliable transport over UDP: Selective Repeat, ACK/SACK, adaptive RTO, fragmentation
- Files split into 64 KiB chunks, each stored on 2 peers (HRW placement), SHA-256 integrity
- Multi-source parallel download with failover to another replica
- Chunk handover to a joining peer

## Setup
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:PYTHONPATH="src"
python -m pytest -q
python scripts/gen_testfiles.py
```
Set `$env:PYTHONPATH="src"` in every new terminal. Allow Python through Windows Firewall (UDP, private networks).

## Run
One terminal per peer:
```powershell
python -m p2p.cli --id 1 --port 5001
python -m p2p.cli --id 2 --port 5002 --bootstrap 127.0.0.1:5001
python -m p2p.cli --id 3 --port 5003 --bootstrap 127.0.0.1:5001
python -m p2p.cli --id 4 --port 5004 --bootstrap 127.0.0.1:5001
```
Or `.\scripts\run_local.ps1 -Peers 4`. On several laptops use the first peer's real IP in `--bootstrap`, ideally on a phone hotspot (some Wi-Fi blocks broadcast).

Options: `--name`, `--loss 0.05` (simulated packet loss), `--verbose`.

## Commands
`/peers`, `/files`, `/share <path>`, `/download <name> [dest]`, `/msg <id> <text>`, `/chunks <name>`, `/stats`, `/help`, `/quit`. Plain text is group chat.

## Demo (kill a source during a download)
1. Start 4 peers. In peer 1: `/share shared_files/fileB.bin` (needs at least 3 peers).
2. In peer 4: `/files`, then `/download fileB.bin`.
3. Close peer 2's window while the counter runs. The download finishes and `Get-FileHash` of the original and `downloads\fileB.bin` match.
For a slower, easier-to-interrupt demo use a 20 MB file and `--loss 0.05`.

## Experiments
```powershell
python scripts/experiments.py            # throughput vs loss
python scripts/failover_experiment.py    # failover time
python scripts/chunk_experiment.py       # chunk size
```
Results are in `results/` and `results/graphs/`.

## Layout
- `src/p2p/common` codec, constants, interfaces
- `src/p2p/transport` reliable UDP
- `src/p2p/membership`, `src/p2p/chat`, `src/p2p/storage`, `src/p2p/transfer`
- `src/p2p/node.py`, `src/p2p/cli.py`
- `docs/` protocol, architecture, design decisions, report
- `tests/`, `scripts/`, `results/`