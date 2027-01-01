<!-- SPDX-License-Identifier: MIT OR Apache-2.0 -->
<!-- Last updated: 2026-11-02 -->

# Host ↔ SoC end-to-end runbook (SiliconBridge v3.0)

Runbook for driving the F1 16-neuron SoC from the
[`rmems/silicon-bridge`](https://github.com/rmems/silicon-bridge) host crate, plus
the golden frame vectors that keep the two repositories' parsers agreeing without
a board in the loop.

GitHub [#64](https://github.com/rmems/silicon-hdl/issues/64) /
Linear [RM-288](https://linear.app/rpd-34/issue/RM-288). Parent epic
[#54](https://github.com/rmems/silicon-hdl/issues/54).

| Item | Value |
| --- | --- |
| Wire protocol | SiliconBridge v3.0, N = 16, 16-bit Q8.8 words |
| Request frame | **33 bytes** — `0xAA` sync + 16 big-endian Q8.8 stimuli |
| Response frame | **36 bytes** — 16 potentials + spike-flag word + aux word |
| Runtime-write frame | **5 bytes** — `0xA5` sync + target + addr + 16-bit data ([#63](https://github.com/rmems/silicon-hdl/issues/63), [#71](https://github.com/rmems/silicon-hdl/issues/71)) |
| Runtime-read frame | **5 bytes** — `0xA6` sync + target + addr + 16-bit word count; replies `5 + 2·count` bytes ([#113](https://github.com/rmems/silicon-hdl/issues/113)) |
| Link | 115200 baud, 8N1, no flow control |
| SoC codec | [`spikenaut-soc-sv/rtl/SocProtocolFsm.sv`](../spikenaut-soc-sv/rtl/SocProtocolFsm.sv) |
| Host codec | `silicon-bridge` `src/fpga_bridge.rs` (`FpgaBridge::process_stimuli`) |
| Q8.8 convention | Signed two's-complement ([#73](https://github.com/rmems/silicon-hdl/issues/73)) |
| Live bank | exp-025 Dale health-PASS, Spikenaut-SNN#47 @ `6965e12a` |

## The frame contract

Both frames are **big-endian per 16-bit word**, and **lane 0 is first on the
wire**. Lane 0 is the least-significant `WORD_WIDTH` bits of the packed RTL
vectors, so "first on the wire" and "LSB of the vector" are the same lane —
getting that backwards is the single easiest way to break this path.

### Request — host → SoC, 33 bytes

| Byte | Field |
| --- | --- |
| `0` | `0xAA` sync |
| `1..2` | lane 0 stimulus, signed Q8.8, high byte first |
| `3..4` | lane 1 stimulus |
| … | … |
| `31..32` | lane 15 stimulus |

The FSM collects all 32 payload bytes before it commits anything to the core, so
early bytes never turn into raw spikes. **Mid-payload `0xAA` and `0xA5` are legal
Q8.8 data and are never a resync** — a host that retries a truncated request must
idle for at least `IDLE_TIMEOUT_CYCLES` fabric clocks (four UART character times
by default) before sending the next sync byte.

### Response — SoC → host, 36 bytes

| Byte | Field |
| --- | --- |
| `0..31` | 16 membrane potentials, signed Q8.8, lane 0 first |
| `32..33` | spike-flag word, big-endian; **bit `i` is neuron `i`**, so bit 0 is neuron 0 |
| `34..35` | aux word — the synchronized switch bus `sw_sync_1`, sampled at `frame_send` |

At 115200 baud a 36-byte response takes about 3.125 ms, longer than the 1 ms
logical tick ([`timestep-contract.md`](timestep-contract.md)). Triggers that
arrive while a frame is serializing are **coalesced into a single latest-wins
pending snapshot** — the host sees the most recent state, not a backlog. Plan for
one response per request, not one per tick.

A request with several nonzero lanes is **not** collapsed: each nonzero lane
is routed and consumed as its own binary event on successive 1 ms ticks,
lowest lane first ([#112](https://github.com/rmems/silicon-hdl/issues/112)).
The exchange stays strictly one-response-per-request: the reply fires on the
`tick_done` of the frame's **final** lane, so its snapshot is that last
tick's membrane/spike result — earlier lanes' per-tick spike bitmaps are not
individually reported. Lane amplitude stays event-only: a nonzero word
registers the lane, its magnitude is not integrated.

The guarantee applies to requests that are allowed to drain: a newer frame
accepted while lanes are still pending supersedes them, and the superseded
frame produces no reply of its own (see
[`aer-routing-contract.md`](aer-routing-contract.md)). Hosts should therefore
read the complete 36-byte response before sending the next stimulus request.

### What is *not* in the frame

[#72](https://github.com/rmems/silicon-hdl/issues/72)'s output-class flags are
**LED-only**: they live in `status_word[15:13]` (see
[`led-map.md`](led-map.md)) and add no response bytes. The response is 36 bytes
before and after #72. Anything that needs the class over UART is a protocol
version bump, not a field appended to this frame.

### Runtime writes — host → SoC, 5 bytes

The existing command is `0xA5, target, address, data_hi, data_lo`. Its length
does not change for AER routing.

| Target | Destination |
| --- | --- |
| `0` | Weight RAM |
| `1` | Threshold RAM |
| `2` | Leak RAM |
| `3` | `aer-route-v1` route table |

Target 3 interprets the data word as `valid[15]`, `terminal[14]`, reserved
`[13:4]`, and `next_addr[3:0]`. Reserved bits and addresses above 15 are
rejected. Writes wait until LIF, STDP writeback, and the route lookup engine are
idle. See [`aer-routing-contract.md`](aer-routing-contract.md).

### Runtime reads — host → SoC, 5 bytes (#113)

The read command is `0xA6, target, address, len_hi, len_lo` and uses the same
inter-byte idle timeout as the write frame. A valid request streams a **dump
frame** back on the same UART:

| Byte | Field |
| --- | --- |
| `0` | `0xA6` (echoed read sync) |
| `1` | target (echoed) |
| `2` | start address (echoed) |
| `3..4` | word count, big-endian (echoed) |
| `5..` | `count` × Q8.8 words, big-endian, `address` ascending |

Readable targets are the same numbering as writes — `0` weight, `1` threshold,
`2` leak — minus the route table, which has no config read port: **target 3 and
`count = 0` are consumed silently**, mirroring the write path's invalid-target
rule. The 8-bit address increments per word and wraps at 256.

Each word borrows its single-port RAM for exactly one fabric cycle under the
same gating as a host write — LIF sweep, STDP writeback, and route lookups must
all be idle, and a firing write wins a coincident cycle. A blocked grant only
stalls the dump mid-frame (bytes already sent are unaffected), so a full-bank
read across a 1 ms tick boundary returns every requested word in order — but
is *not* an atomic snapshot: banks that live hardware keeps writing (STDP
weights with SW14 high) can return a torn row across the tick. Dumping the
learned bank for re-flash is safest with SW14 low or after the session ends.

Dumps share the TX serializer with stimulus responses under a
yield-when-done rule, so a dump may start later than the request: an
in-flight 36-byte response drains to its last byte, then the other stream
type wins the frame boundary — a queued dump ahead of a pending response
snapshot after a response, and the pending snapshot ahead of a queued dump
after a dump. Strict alternation under pressure means neither stream
starves, and a second `0xA6` received mid-dump queues latest-wins behind
the current dump.

**Identifying a dump requires tracking requests, not the first byte.** A
response frame begins with a raw membrane potential, which can itself equal
`0xA6` — a stream-agnostic parser cannot classify frames by their first
byte. The host contract is instead: after sending a read request, read
exactly `5 + 2·count` bytes and require the echoed 5-byte header to match;
any other first five bytes mean the stream is desynchronized, not a partial
dump (silicon-bridge `decode_ram_dump` implements exactly this). A pending
stimulus response can still legitimately precede the requested dump, so a
host that does not finish its in-flight exchange first must drain response
frames until the echo arrives — the two frame kinds never interleave
byte-wise.

Two scope notes on the readback itself: the command carries no
authentication — it is a development/parity interface, so deployments that
expose the UART to untrusted parties should treat the learned bank as
readable — and the dump returns the raw bank contents across the full
8-bit address space, including rows the init image or host writes never
touched.

## Golden frame vectors

`spikenaut-core-sv/mem/golden/frame_golden_*.mem` are **generated** request /
response byte streams that pin the contract above. Do not hand-edit them.

Regenerate:

```bash
python3 scripts/gen_golden_frame_vectors.py
```

Drift gate:

```bash
python3 scripts/gen_golden_frame_vectors.py --check
```

`--check` runs in `scripts/quality.sh`, in `.github/workflows/sim.yml`, and from
`tests/test_golden_frame_vectors.py`.

| File | Contents |
| --- | --- |
| `frame_golden_count.mem` | Case count (one word) |
| `frame_golden_host_tx.mem` | Request bytes, 33 per case |
| `frame_golden_soc_rx.mem` | Response bytes, 36 per case |
| `frame_golden_stimuli.mem` | Expected unpacked stimulus lane words, 16 per case |
| `frame_golden_potentials.mem` | Response potential source words, 16 per case |
| `frame_golden_spikes.mem` | Spike-flag word, one per case |
| `frame_golden_aux.mem` | Aux word, one per case |
| `frame_golden_vectors.json` | Manifest: per-case provenance, `f32`, Q8.8, and full byte strings |

### Cases

| Case | Source | What it pins |
| --- | --- | --- |
| `bank_ei_column` | exp-025 | Mixed Dale E/I (`0xFF00` on neurons 6–9); an unsigned host decode reads 255.0 where the SoC sent −1.0 |
| `bank_inhibitory_row` | exp-025 | An all-non-positive frame; aux `0xA5A5`, the same switch pattern the SoC testbench drives |
| `lane_walk` | synthetic | Adjacent lanes one Q8.8 LSB apart — catches a transposition or byte-swapped word; `spike_word = 0x0001` pins bit 0 = neuron 0 |
| `lane15_only` | synthetic | The other end of the vector; swaps with `lane_walk` under a reversed lane or bit order |
| `all_ones` | synthetic | `0xFFFF` spike and aux words as *bit patterns*, not the Q8.8 value −1/256 |
| `all_zeros` | synthetic | The all-zero frame is still 36 bytes |
| `clamp_saturation` | synthetic | ±127.99 lands on `0x7FFD` / `0x8003`, so the clamp stays on the unscaled `f32` |
| `sync_valued_payload` | synthetic | Payload bytes equal to the `0xAA` and `0xA5` syncs, in both byte positions — mid-payload sync values are data, never a resync |
| `bank_decay_thresholds` | exp-025 | Real bank words with `0xAAAA`, the complement of `clamp_saturation`'s bitmap |

Cases tagged **exp-025** take every `f32` from a decode of a word already
committed under `spikenaut-core-sv/mem/`, and the generator asserts the
re-encode returns the identical word — no trained weight is authored here.
Cases tagged **synthetic** reach framing edges the bank cannot express and carry
no claim about the network.

These vectors pin **framing only**. What the SoC computes from a stimulus is
pinned separately by the GH#66 LIF and output-layer goldens
([`golden-lif-vectors.md`](golden-lif-vectors.md)); no vector here asserts that
the SoC would produce these potentials from these stimuli.

### Who checks what

| Layer | Check | Where |
| --- | --- | --- |
| Vectors | Regenerating is a no-op; image lengths; bank provenance | `tests/test_golden_frame_vectors.py` |
| Host codec | A model of `process_stimuli` reproduces every golden request and recovers every response; wrong decodes must disagree | `tests/test_golden_frame_vectors.py` |
| SoC codec | Golden bytes through the real `SocProtocolFsm`, both directions, idle and stalled; no 37th byte | `tb_SocFrameGolden` |
| Assembled chain | 36 bytes demodulated off the real `uart_tx` line; `status_word[15:13]` checked by value | `tb_Basys3_Top` tests 13a / 13b |
| Host session on RTL | Exact potentials and spike flags, all 16 lanes, runtime writes, routes, soak; optionally the real crate | `scripts/cosim_host_e2e.sh` (Runbook A) |
| Board | Program, LED heartbeat, live host session | [`phase-c-board-smoke.md`](phase-c-board-smoke.md) and Runbook B |

The host model in `tests/test_golden_frame_vectors.py` is a transcription of the
Rust decode, not the crate itself; what the model buys is that a framing change
made in *this* repository fails in *this* repository's CI rather than on a board.
To run the **real** crate against the real RTL, see the co-sim in Runbook A.

## Runbook A — simulation only (no board)

Everything below runs on a free runner and is what CI gates.

```bash
./scripts/quality.sh
```

That covers both drift gates, `tb_SocFrameGolden`, and the SoC-level
`tb_spikenaut_soc_basys3_top` (including the wire-level capture). To run just the
framing pieces:

```bash
python3 scripts/gen_golden_frame_vectors.py --check
```

```bash
rm -rf obj_dir && verilator --binary --timing \
  -Wno-WIDTHEXPAND -Wno-DECLFILENAME -Wno-TIMESCALEMOD \
  --top-module tb_SocFrameGolden \
  -Ispikenaut-soc-sv/rtl \
  spikenaut-soc-sv/rtl/SocProtocolFsm.sv \
  spikenaut-soc-sv/tb/tb_SocFrameGolden.sv \
  && ./obj_dir/Vtb_SocFrameGolden
```

The Python side needs `pip install -r requirements-dev.txt`:

```bash
python3 -m pytest tests/test_golden_frame_vectors.py -q
```

Both golden testbenches read their images by **repo-root-relative** path — run
them from the repo root, or override the `*_FILE` parameters.

### Host software against the real RTL

`scripts/cosim_host_e2e.sh` builds the real `spikenaut_soc_basys3_top` around
[`cosim_uart_pty.cpp`](../spikenaut-soc-sv/tb/cosim_uart_pty.cpp), which exposes
its UART pins as a serial device and serializes bytes at the true 868 clocks per
bit. Host programs open it with the same call they would use on a board. Linux
only; needs `pyserial`.

```bash
bash scripts/cosim_host_e2e.sh
```

To add the real `silicon-bridge` crate's `uart_host_smoke`, which needs its own
Rust toolchain (and `libudev` on Linux):

```bash
SILICON_BRIDGE_DIR=../silicon-bridge bash scripts/cosim_host_e2e.sh
```

**Why replies can be checked exactly.** Ticks free-run, so membrane traces are
normally timing-dependent. The checker waits for the neural state to return to
rest between requests. It then uses `lif_reference.py` to model one tick per
active lane in ascending order and compares the snapshot after the final tick.
An empty frame gets one no-input tick. The checker requires positive leak and
thresholds to guarantee a return to rest. The checker reads the original
weight and threshold words with `0xA6` immediately before their respective
write probes.
Custom banks must provide a threshold probe that changes a spike bit and
distinct replies for columns 0 through 3, each distinguishable from all other
destinations and from a dropped event. Use the freshly programmed identity
route table. The stimulus replies check where a route delivers, while the
protocol provides no way to read its stored encoding. If a restore write
fails, the report names the affected target and addresses. Reprogram the test
bitstream before another board run.

| Proves | Does not prove |
| --- | --- |
| Host framing, lane and bit order, and signedness against the real RTL | Pin assignments or IO standards |
| All 16 lanes compute the bank's values through UART, FSM, AER, and LIF | Timing closure, or that the bitstream matches this RTL |
| Runtime weight, threshold, and route writes change the computation as predicted | The FTDI bridge, its driver, or real baud-rate error |
| No 37th byte, and no desynchronization across a soak | Anything about a physical board — **a co-sim PASS is never board evidence** |

The simulation runs slower than real time. That is harmless for logic, but the
crate's default 100 ms I/O timeout needs roughly 4 MHz simulated, so a crate
timeout can come from slow simulation or a missing RTL reply. Check the
exact-value result and the simulator throughput together. The PTY launcher
uses the shipped memory banks. The checker waits for the required idle ticks
through the simulator's progress file, so slower simulation does not shorten
the settle period. A custom simulator bank must match the checker's memory
images. The physical board still uses a wall-clock settle delay.
An unverified restore ends the write probes and is reported as a failure.

## Runbook B — board in the loop

Prerequisites: a Basys 3 on USB, Vivado for the first step, `pyserial`, and the
`silicon-bridge` crate checked out. **Status: not yet run on a board** — see the
[UART session log](phase-c-board-smoke.md#uart-host-session-log). Run Runbook A
first: it rehearses these same programs against the RTL and costs seconds.

1. **Program and confirm the design is alive.** Build and program from the repo
   root:

   ```bash
   vivado -mode batch -source scripts/build_soc.tcl
   ```

   ```bash
   vivado -mode batch -source scripts/program_basys3.tcl
   ```

   Press BTNC to reset, set SW15 high for status mode, and confirm LED0
   (`heartbeat`, ~1.95 Hz) is blinking. A dark LED0 means the 1 ms divider is not
   running and no UART session will work. Reprogram rather than reuse a board
   that has seen other sessions: SW14 learning and `0xA5` writes survive BTNC.

2. **Find the serial port.** The Basys 3's FTDI bridge appears as
   `/dev/ttyUSB*` on Linux, `/dev/cu.usbserial-*` on macOS, `COM*` on Windows.

   ```bash
   ls -l /dev/serial/by-id/
   ```

   Prefer a stable `by-id` symlink and pass it to `FpgaBridge::open`.
   `FpgaBridge::new()` guesses: it orders candidates by USB vendor id and
   accepts the first port that *opens*. It does **not** verify the peer — the
   protocol carries no identifying marker, so a 36-byte reply from any serial
   device reads as valid. On a machine with more than one adapter, name the
   port.

3. **Leave the switches somewhere recognisable.** Bytes 34–35 of every response
   echo `sw[15:0]`, so a distinctive pattern (SW15 high plus anything) gives you
   a free liveness check on the tail of the frame. The FSM samples the switches
   at `frame_send` and holds them for the whole ~3.1 ms frame, so a switch
   flipped mid-transmission shows up in the *next* response. **Keep SW14 low**:
   it enables STDP, which rewrites the weights being checked.

4. **Run the exact-value session.** `--expect-sw` is the switch pattern you set,
   and is what proves the far end is this SoC rather than any device that answers
   36 bytes. `--hold-fault-s` pauses with the invalid route's fault latched, so
   you can confirm LD3 is lit by eye. This session is **Basys 3 evidence** only
   with `--target basys3`:

   ```bash
   python3 scripts/host_e2e_check.py --target basys3 --port /dev/serial/by-id/usb-Digilent_... --expect-sw 0xAA5A --hold-fault-s 5 --json host-e2e-basys3.json
   ```

   On Windows the board is a `COM*` port and the script runs natively. A failure
   names the scenario and the neuron, and the JSON records each stimulus
   request and response. Then, from a `silicon-bridge` checkout at its publish candidate,
   run the crate's own session and record it in that repository's
   `docs/hardware-smoke-note.md`
   ([silicon-bridge#84](https://github.com/rmems/silicon-bridge/issues/84)):

   ```bash
   SILICON_BRIDGE_PORT=/dev/serial/by-id/usb-Digilent_... bash scripts/smoke-hardware-uart.sh
   ```

   The crate's `process_stimuli` encodes with `encode_q88_signed` — **not** the
   unsigned-magnitude `encode_q88_unsigned`, which flattens every inhibitory input
   to `0`. Log the result in the
   [UART session log](phase-c-board-smoke.md#uart-host-session-log).

5. **Read the board against the response — carefully.** With SW15 high,
   `status_word[12:8]` is `$countones(spike_hold)`, and `spike_hold` is
   **OR-latched across the whole ~64 ms stretch window**, cleared only on
   `stretch_tick` (`SocStatusLeds.sv`). The spike word in the frame is a single
   `frame_send` snapshot of one 1 ms tick. So the LED count is the *union* of
   every neuron that fired during the window — roughly 64 ticks' worth — and is
   an **upper bound** on any one frame's population count, not a value to
   compare for equality. They coincide only when nothing else fired in the
   window, which on a live board is the exception.

   Treat `status_word[12:8]` as an activity indicator: zero when the population
   is silent, non-zero when it is not. The frame bytes are the authoritative
   per-tick answer, and `tb_Basys3_Top` test 13b is what checks them.

   `status_word[15:13]` is the output-layer argmax and is *not* in the frame —
   exactly one of LD15/LD14/LD13 should be lit, and unlike `[12:8]` it is
   replaced as a whole vector each tick rather than accumulated, so it does
   track the current tick.

6. **If it fails: confirm the frame length by hand.** The session above already
   requires exactly 36 bytes. To look without any host software in the way — if
   the host ever blocks in `read_exact`, or returns data that looks shifted by a
   byte or two, the frame length is the first thing to check, not the network.

   Two things this has to get right, and both are easy to get wrong:

   - **You must send a request.** Idle 1 ms ticks deliberately emit nothing, so
     a reader started against a quiet board blocks forever and tells you
     nothing. Arm a response first.
   - **Do not cap the read at 36 bytes.** A `head -c 36` truncates by
     construction and so can never see the 37th byte you are looking for. Read
     until the line goes idle, *then* count.

   Configure the port once. `-hupcl` keeps closing the fd from toggling the
   modem lines, which some boards see as a reset:

   ```bash
   stty -F /dev/ttyUSB0 115200 raw -echo -hupcl
   ```

   Start the reader **before** sending, let it end on its own idle timeout, then
   send an all-zero 33-byte request (`0xAA` + 32 zero bytes — the same shape as
   the `all_zeros` golden case):

   ```bash
   timeout 2 cat /dev/ttyUSB0 > /tmp/soc-response.bin &
   sleep 0.3
   { printf '\xAA'; printf '\x00%.0s' $(seq 32); } > /dev/ttyUSB0
   wait
   ```

   Now count and inspect. **Exactly 36** is the pass condition — 37 or more is
   the desynchronizing bug, and fewer means the response was cut short or never
   armed:

   ```bash
   wc -c < /tmp/soc-response.bin && od -Ad -tx1 /tmp/soc-response.bin
   ```

   (`od` is coreutils and always present; `xxd -g1` gives nicer output if you
   have it, but it ships with vim rather than with the base system.)

   In the dump, bytes `32`–`33` are the spike word and `34`–`35` echo the switch
   bus, so a recognisable switch pattern from step 3 confirms you are looking at
   a real response and not at noise.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Host blocks in `read_exact` | No response armed — idle ticks send **no** frame. Check `status_word[2]` (`rx_commit`) flickered. |
| Every potential is a large positive number | Unsigned Q8.8 decode — `0xFF00` is −1.0, not 65280 ([#73](https://github.com/rmems/silicon-hdl/issues/73)). |
| Potentials look plausible but the wrong way round | Byte or lane order. Replay `lane_walk` / `lane15_only` against your parser. |
| Spike bits are mirrored | Bit order — bit 0 is neuron 0. `lane_walk` (`0x0001`) and `lane15_only` (`0x8000`) separate the two conventions. |
| Responses drift out of sync over a session | An extra or missing byte. One stray byte desynchronizes every later `read_exact(36)`. |
| `status_word[3]` is lit | Sticky `ingress_fault`: either an abandoned/truncated request timed out or an AER lookup/configuration failed. The next completely accepted `0xAA` frame clears it unless that frame also faults. |
| Inhibitory weights have no effect in a bank you exported | Not the UART path — check the export encoder. See the note below. |

**On that last row.** `encode_q88_unsigned` flattens every negative weight to
`0`, so a bank exported through it has no inhibition at all. Since
silicon-bridge [#60](https://github.com/rmems/silicon-bridge/pull/60)
(`e201514`), `.mem` export goes through `encode_q88_signed` — a current crate is
correct here, an older export is not. Nothing about this touches the UART path,
which has always used the signed encoder.

**On response desynchronization.** A single extra or missing byte shifts every
later `read_exact(36)` permanently, and no amount of retrying recovers it.
`tb_Basys3_Top` test 13b is the check that catches this in simulation.

## Out of scope

- Changing either frame length, or adding a field to the response.
- Retraining or replacing the exp-025 bank.
- Stage-1 / STDP writeback over the host path
  ([#70](https://github.com/rmems/silicon-hdl/issues/70)).
- Any claim of numerical parity between the FPGA and a software simulator —
  these vectors pin framing, not equivalence.
- Inventing weights: every `exp-025` value here is a decode of a committed bank
  word.

## Related

- [`golden-lif-vectors.md`](golden-lif-vectors.md) — GH#66 LIF / output-layer goldens
- [`led-map.md`](led-map.md) — status word, including the LED-only `[15:13]` class field
- [`timestep-contract.md`](timestep-contract.md) — the 1 ms logical tick
- [`interface-alignment.md`](interface-alignment.md) — module-boundary signal map
- [`phase-c-board-smoke.md`](phase-c-board-smoke.md) — programming and board smoke
