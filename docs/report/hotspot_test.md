# Hotspot test on real laptops

**Status: filled from the results reported during the run (12 Dec 2026). "Not measured" means it was not timed, "not remembered" means it was not recorded during the run. Nothing here was invented.**

## 1. Setup

| Item | Value |
|---|---|
| Date and place | 12 Dec 2026, a library |
| Hotspot (phone model, Android or iPhone, band) | Android phone (Redmi), band not recorded. The network showed as "cipher 4" on laptop A and "cipher 3" on laptop B, both classed Public |
| Laptop A (OS, Wi-Fi IP from `ipconfig`) | Windows 11 Pro, 10.206.208.63. Runs peers 1 and 2 |
| Laptop B (OS, Wi-Fi IP) | Windows 11 Pro, 10.206.208.10. Runs peers 3 and 4 |
| Laptop C, optional (OS, Wi-Fi IP) | not used |
| Python version, and `git log -1 --oneline` on each laptop | Laptop A: Python 3.15.0, `0dfc917` (branch `feat/areesha-membership-chat`). Laptop B: Python 3.14.4, `31eee03` (branch `develop`). The two commits differ only in three docs files (`README.md`, `docs/progress_ayesha.md`, `docs/report/report.md`), so the code under test was the same on both laptops. Pytest on laptop B: 80 passed (run time not remembered) |

Test file, created on laptop A: `shared_files/big.bin`, 20,971,520 bytes, 320 chunks, id `2cbbfc59`, SHA-256 `2CBBFC5912F75EF0AD3A49E84C1B5B7A4C8CA4F1FED5BEDF3290595CDFC51AFB`.

Peers as they were actually started (4 peers on 2 laptops):

| Peer | Laptop | Start command |
|---|---|---|
| 1 | A | `python -m p2p.cli --id 1 --port 5001 --name A1` |
| 2 | A | `python -m p2p.cli --id 2 --port 5002 --name A2 --bootstrap 10.206.208.63:5001` |
| 3 | B | `python -m p2p.cli --id 3 --port 5003 --name B3 --bootstrap 10.206.208.63:5001` (the T1 attempt used no `--bootstrap`) |
| 4 | B | `python -m p2p.cli --id 4 --port 5004 --name B4 --bootstrap 10.206.208.63:5001` |

The file was shared with `/share shared_files/big.bin` on peer 1 once it listed the 3 other peers. Peer 2 originally used `--bootstrap 127.0.0.1:5001` as in the first template; see section 4.

## 2. Firewall

| Question | Observed |
|---|---|
| Did the alert appear? Which networks did you allow? | Not remembered, not recorded during the run |
| Did discovery work before adding the rule? After? | Broadcast discovery never worked in this run (T1 failed, with the `P2P UDP` allow rule present). Joining with `--bootstrap` failed ("bootstrap unreachable") while the `python.exe` block rules existed, and worked after they were removed. |
| Hotspot profile (Public or Private) | Laptop A: Public ("cipher 4"). Laptop B: Public ("cipher 3") |

Block rules found on laptop A: four inbound **Block** rules for `python.exe` (2 Public, 2 Private). They were most likely created when a Windows Security Alert was dismissed (cause not confirmed). They override the allow rule, and incoming UDP was dropped until they were removed with:
```powershell
Get-NetFirewallRule -Action Block -Direction Inbound | Where-Object { $_.DisplayName -like "*python*" } | Remove-NetFirewallRule
```
A plain Python UDP test then passed in both directions (B to A and A to B). The allow rule used was `New-NetFirewallRule -DisplayName "P2P UDP" -Direction Inbound -Protocol UDP -LocalPort 5000-5010 -Action Allow -Profile Any`. Ping from B to A worked and ping from A to B timed out, so ping is not a reliable check here.

Not remembered exactly: whether the Windows firewall was also switched off on either laptop during the diagnosis, and whether the block rules were removed on laptop B as well. What was reported: after running `Stop-Process -Name python -ErrorAction SilentlyContinue` on each laptop, closing the old peer windows and starting the peers again in order, the group formed correctly.

## 3. Tests

| # | Test | Steps | Expected | Result (PASS / FAIL) | What you saw |
|---|---|---|---|---|---|
| T1 | Broadcast discovery | start peers 1 and 3 as in the table, peer 3 with no `--bootstrap` | peer 3 joins within about 2 s, and `/peers` on both shows the other laptop's IP | FAIL | Peer 3 started alone and printed `no other peers`. Peer 1 also showed no peers. Direct UDP worked in both directions at that time. Cause not confirmed. |
| T2 | Bootstrap join | start peers 2 and 4 | both join, and `/peers` shows the right IP and port | PASS | Peer 2 appears as `10.206.208.63:5002` and peer 4 as `10.206.208.10:5004`. The first attempts failed while the block rules existed (section 2). |
| T3 | Bootstrap unreachable | `--id 9 --port 5009 --bootstrap 10.206.208.63:5999` | "Cannot join: bootstrap unreachable" after about 6 s | PASS | Printed `Cannot join: bootstrap unreachable`, run on laptop A. Time not measured. |
| T4 | Full group | `/peers` on all 4 peers | each peer lists the other 3 | PASS | Peer 1 listed 2, 3, 4. Peer 3 listed 1, 2, 4. Peer 4 listed 1, 2, 3 (all captured). Peer 2 also listed the other 3, reported from memory, output not captured. |
| T5 | Chat | a line on each peer, then `/msg 1 hello` from peer 4 | lines arrive on every peer in order, and the private message only on peer 1 | PASS | On peer 3 the lines `hi from 1`, `hi from 2`, `hi from 3`, `hi from 4` appeared in that order. Peer 1 showed `[4 B4] (private) hello`. Peer 3's log has no private line. Peers 2 and 4 were not checked for it. |
| T6 | Files at join | `/files` on peers 3 and 4, `/chunks big.bin` | `big.bin` is listed and each chunk has 2 holders | PASS | `/files` showed `big.bin (20971520 bytes, 320 chunks, id 2cbbfc59)`. `/chunks big.bin` listed chunks 0 to 319, each with 2 holders. Checked on peer 3. |
| T7 | Download | on peer 4: `/download big.bin` | `saved to downloads\big.bin`, and the hashes match | PASS | Saved to `downloads\big.bin`, 7.55 s by stopwatch. The SHA-256 matched the original. |
| T8 | Crash during download | on peer 3: `/download big.bin crash1`, close one holder's window while the counter runs | the download still completes, and the hashes match | PASS | Closed the window of **peer 2** (laptop A) with the X, 2 to 3 s after pressing Enter. The download finished at `320/320 chunks`, saved to `crash1\big.bin`. Peer 3 logged `peer 2 gone, switching replica` several times, first at 138/320 chunks. After it finished it also logged `peer ('10.206.208.63', 5002) unreachable`. The SHA-256 matched the original. |
| T9 | Crash detection time | `/peers` on another peer | the killed peer disappears within about 6 s | NOT MEASURED | Peer 2 was already gone from peer 1's `/peers` when it was checked right after the download finished. It was not polled every second, so the detection time is unknown. |
| T10 | Graceful leave | `/quit` on one peer | it disappears from the others' `/peers` at once | PASS | After `/quit` on peer 3 it was gone from the others' lists in about 1 s (estimated by eye, not timed). |

Kill the peer by closing its window. Ctrl+C is a graceful leave and does not test a crash. Peer 2 was closed with the X.

| Measurement | Value |
|---|---|
| Time to complete T7 (seconds) | 7.55 (stopwatch, peer 4) |
| Time to complete T8 (seconds), and which peer was killed | not measured. Peer 2 was killed |
| SHA-256 original | `2CBBFC5912F75EF0AD3A49E84C1B5B7A4C8CA4F1FED5BEDF3290595CDFC51AFB` |
| SHA-256 downloaded (T7, `downloads\big.bin`) | `2CBBFC5912F75EF0AD3A49E84C1B5B7A4C8CA4F1FED5BEDF3290595CDFC51AFB` |
| SHA-256 downloaded (T8, `crash1\big.bin`) | `2CBBFC5912F75EF0AD3A49E84C1B5B7A4C8CA4F1FED5BEDF3290595CDFC51AFB` |

## 4. If something fails

| Symptom | Likely cause | What to try |
|---|---|---|
| T1 fails, T2 works | the hotspot or router drops broadcast, or the packet left through another adapter (VPN, virtual switch) | use `--bootstrap`, disable other adapters, check `ipconfig` for the adapter that has the hotspot IP |
| Both fail between laptops but work on one laptop | firewall, or the hotspot isolates clients | add the firewall rule above, try another phone or the other hotspot type |
| "Cannot join: bootstrap unreachable" although the allow rule exists and ping works from one side | `python.exe` Block rules left by a dismissed Windows alert (seen in this run) | list and remove them (section 2), then retest with a plain Python UDP send and receive |
| A peer on the same laptop is listed at `127.0.0.1`, and others warn `peer ('127.0.0.1', 5002) unreachable` | the peer was started with `--bootstrap 127.0.0.1:...` (cause not confirmed) | bootstrap with the laptop's LAN IP instead |
| `WinError 10013` about the discovery port in a second terminal | the first peer on that laptop already holds port 5000 | expected, the peer still joins by bootstrap |
| `/peers` shows a wrong IP | the packet's source address came from another adapter | disable the extra adapter, restart the peers |
| "Cannot join: peer id ... already in use" | two peers use the same `--id`, or a killed peer was restarted within 6 s | give every peer a different id, or wait |
| Download stalls | the only holder of a chunk was killed | check `/chunks` first, kill a peer whose chunks also have a second holder |

## 5. Findings

Broadcast discovery did not work on this hotspot: peer 3 started alone and printed `no other peers`, although plain UDP packets passed between the laptops in both directions. Joining with `--bootstrap` worked once two problems were fixed. Four `python.exe` block rules on laptop A, most likely created when a Windows alert was dismissed, had to be removed, and the second peer on a laptop had to use the real LAN IP, not `127.0.0.1`. The firewall steps needed were an allow rule for UDP ports 5000 to 5010, removing those block rules, and a clean restart that stopped all old python processes on both laptops. The 20 MB `big.bin` downloaded in 7.55 s on peer 4 with a matching SHA-256. When peer 2 was closed 2 to 3 s into a second download, the download still finished (320/320 chunks), peer 3 switched to other replicas, and the SHA-256 matched again. Peer 2 was already gone from peer 1's list when checked after that download, but the detection time was not measured, so the expected 5 to 6 s was not tested. A graceful `/quit` removed the peer in about 1 s (estimated), and the unreachable bootstrap printed the expected error. The test used 4 peers on 2 laptops and one hotspot, and some timings were estimated or not measured.
