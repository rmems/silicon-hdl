<!-- SPDX-License-Identifier: MIT OR Apache-2.0 -->

# Deterministic host stepping in Verilator

[Experiment 1, #121](https://github.com/rmems/silicon-hdl/issues/121)
uses the Basys 3 SoC, its 100 MHz clock and simulated 115200-baud 8N1 pins.
Only the dedicated Verilator target defines `HOST_STEP_SIM`. Ordinary builds
keep the [1 ms divider](timestep-contract.md), [v3 protocol](host-soc-e2e.md)
and one response per drained stimulus frame. **Physical test pending.**
This experiment neither programs a board nor opens a serial device. It
does not replace [#76](https://github.com/rmems/silicon-hdl/issues/76).

## Reproduce

From the repository root with Python 3, Verilator 5.020 and a C++ compiler:

```bash
git rev-parse HEAD
python3 scripts/test_host_step.py
bash scripts/quality.sh  # includes the ordinary SoC and free-running parity benches
```

The script starts a fresh simulator. It checks the generated identity
route image and the four `merged_v2` banks against the existing
[exp-025 pins](../scripts/gen_golden_lif_vectors.py) (Spikenaut-SNN
`6965e12a`). The reference uses `soc_reference.run_fixture` with
`base_tick=1, ticks_per_frame=1`. Learning stays off (SW14 low). The
switch word is `1234` hex except during the SW0 observation test.
The bench fails on a RAM write.

Both runs start at logical tick zero. Schedule 0 sends contiguous bytes.
Schedule 1 adds 3,000 clocks between ordinary bytes and waits
`200000 + 193 * tick` clocks before each step's traffic. Both must match
the same 16 signed Q8.8 potentials, spike bitmap and aux at **each** tick.
The test also injects malformed, truncated and overlapping requests. At
tick 3, OBSERVE first repeats the entire ADVANCE payload. The bench then
flips SW0, requests another OBSERVE and restores SW0 during the header.
Only aux changes to `1235` in that reply. Neither read consumes a lane.

| Tick | Event | Expected spike word (hex) |
| --- | --- | --- |
| 1 | Lane 0 | 0000 |
| 2 | Idle, no frame queued | 0000 |
| 3–5 | One frame with lanes 1, 2 and 4 | 0100, 000A, 0200 |
| 6 | All-zero frame | 0000 |
| 7 | Lane 2 | 000A |
| 8 | Lane 0 of a frame with lanes 0 and 2 | FC35 |

RESET between schedules discards the unconsumed lane 2. EXIT does the same
after schedule 1. The ordinary SoC regression sends the ENTER probe
without the extension and checks that ticking continues silently.

## HostStep/1 negotiation and records

This is a simulation contract for the [bridge capture runner,
#164](https://github.com/rmems/silicon-bridge/issues/164). First finish
ordinary exchanges, keep SW14 low and require the exact ENTER acknowledgment.
A missing or unexpected reply means **stop**. Never infer step support from
a v3 response, an exchange index or elapsed host time.

Requests use the five-byte write envelope `A5 FE 01 op ~op` (hex, final byte
is the 8-bit complement). Target FE is invalid on v3, so a probe cannot
write RAM. Acknowledgments start with seven bytes `A7 01 op tick_be32`.
Integers are big-endian. OBSERVE and ADVANCE append exactly one ordinary
36-byte snapshot (potentials 0–15, spike bitmap, synchronized switch word).
Keep the header separate when decoding v3. Use the returned tick as the
fabric index within the current reset epoch.

As in [v3](host-soc-e2e.md#response--soc--host-36-bytes), the serializer
samples the two-stage synchronized switch bus (`sw_sync_1`) at each
`frame_send` and holds it through transmission. ADVANCE samples at sweep
completion. OBSERVE samples again when the command is accepted. At the same
tick, bytes 0–33 of the payload (potentials and spikes) stay fixed. All 36
bytes match only if the synchronized switch word also matches at both
sampling edges. Bytes 34–35 carry this word even at tick zero.

| Operation | Effect |
| --- | --- |
| 01 ENTER | Accept only outside replay with no pending stimulus, armed response, pending write, learning or TX in progress. Reset and pause at tick 0. |
| 02 RESET | Stay paused, discard pending lanes and start a new epoch at 0. |
| AA stage | Send a normal 33-byte v3 stimulus instead of an FE command. Acknowledge with op AA at the unchanged tick. One pending frame maximum. |
| 03 ADVANCE | Consume the lowest pending nonzero lane through AER, or leak once for no input, an empty frame or a dropped route. Return the committed tick and snapshot. Reject advances at FFFFFFFF until reset. |
| 04 OBSERVE | Read the last committed neural state and sample aux again without consuming a lane or incrementing the tick. |
| 05 EXIT | Reset, acknowledge tick 0 and resume the divider. First free enable follows 100,000 clocks after the exit reset edge. |

ENTER, RESET and EXIT clear the divider, tick count, pending mask, route
transaction, protocol buffers, membrane and refractory state, spikes,
output readout, status counters and STDP traces. The UART and switch
synchronizers keep running. BTNC resets the whole session to v3.
**RAM and the route table retain their contents** across these resets.
Start a new simulation to reload the pinned images after any v3 writes.
Replay suppresses learning and ordinary RAM reads/writes. Pausing stops
neural ticks. UART transfer, route lookup and the readout of a completed
sweep may finish while paused.

Use stop-and-wait. A sync received while a replay reply is busy discards
the whole incoming frame, even if the last byte arrives later. Unknown or
out-of-mode operations, invalid versions/complements, duplicate ENTER,
a second stimulus before the first drains, and requests truncated beyond
the four-character idle timeout produce no acknowledgment or step.
An advance requires any pending route to have resolved. Do not blindly
retry a timed-out ADVANCE. A lost reply can hide a committed tick. Stop
the capture and establish a fresh reset boundary before replaying.

### Example transcript

```text
host > A5 FE 01 01 FE                         ENTER
sim  > A7 01 01 00 00 00 00
host > AA A5 AA (00 00 repeated 15 times)      lane 0
sim  > A7 01 AA 00 00 00 00
host > A5 FE 01 03 FC                         ADVANCE
sim  > A7 01 03 00 00 00 01
       0134 0133 0134 0133 0135 0135 FF00 FF00
       FF00 FF00 0134 0134 0139 013C 013C 0139 0000 1234
host > A5 FE 01 04 FB                         OBSERVE
sim  > A7 01 04 00 00 00 01 (same 36 bytes with switches still at 1234)
host > A5 FE 01 02 FD                         RESET
sim  > A7 01 02 00 00 00 00
host > A5 FE 01 05 FA                         EXIT
sim  > A7 01 05 00 00 00 00
```

### Timing (schematic)

```text
UART RX   ENTER       AA[1,2,4]        ADVANCE         OBSERVE        ADVANCE
UART TX     ACK0           ACK0            ACK1+36B        ACK1+36B       ACK2+36B
step_en   _____________________________|^|____________________________|^|______
PE                                      sweep 1                        sweep 2
tick_done _________________________________|^|____________________________|^|__
tick         0..............................1..............................2...
pending      -          1,2,4              2,4             2,4             4
```
