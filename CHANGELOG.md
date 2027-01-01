<!-- SPDX-License-Identifier: MIT OR Apache-2.0 -->

# Changelog

All notable changes to silicon-hdl will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- [Simulation-only host stepping](docs/host-step.md) for
  [#121](https://github.com/rmems/silicon-hdl/issues/121). Two UART schedules
  exercise the same tick-indexed LIF trace with learning off. Default v3
  and the 1 ms divider are unchanged. Board validation remains pending.
- Documented the [silicon-bridge NIR/AER bundle](docs/nir-aer-bundle.md),
  including producer compatibility IDs, memory layouts and route provenance
  ([#74](https://github.com/rmems/silicon-hdl/issues/74)).
- Closed-loop STDP writeback on the SoC demo path
  ([#103](https://github.com/rmems/silicon-hdl/pull/103), closes
  [#70](https://github.com/rmems/silicon-hdl/issues/70)). New
  `StdpWriteback` (`spikenaut-core-sv/rtl/StdpWriteback.sv`) replaces the
  old neuron-0 `StdpController` whose write ports were left unconnected. It
  snapshots the originating pre column after `tick_done`, pulses one
  `StdpController` per post neuron (Bi–Poo polarity, traces still in logical
  ticks), and serializes changed weights into the hidden-layer `WeightRam`
  (`u_wram`) while the LIF PE is idle. SW14 (`learn_en = sw_sync_1[14]`) is
  the opt-in gate (default 0, so F1 demo weights stay at `INIT_FILE` / host
  `0xA5` until opted in). `StdpController` now saturates ±1 LSB at the signed
  Q8.8 extremes (`16'h7FFF` / `16'h8000`) so an inhibitory weight can LTP back
  toward zero instead of freezing at `16'hFFFF`. Host weight writes wait for
  `stdp_busy`. The output-layer `WeightRam` is unchanged: its `we` stays tied
  to `1'b0`. `tb_StdpWriteback` locks the gate, LTP, and the
  originating-pre-column address after a channel switch. #103 also added SoC
  TB test 14 (gate, LTP, deferred host write); #104 removed it, and #109
  restores that coverage as SoC TB test 15 on the routed path: the SW14 gate
  end to end (learn off -> no `WeightRam` writes from STDP), routed
  pre-column capture -> `StdpWriteback` -> `u_wram` LTP write while the LIF
  PE is idle, and a host `0xA5` write held while `stdp_busy`.

- #54 exact-value host session, runnable on a board or on the RTL. `scripts/
  host_e2e_check.py` requires exactly 36 bytes, a switch echo, and the bank's exact
  potentials and spike flags on all 16 lanes, plus runtime writes and AER routes
  changing the computation as predicted. `spikenaut-soc-sv/tb/cosim_uart_pty.cpp`
  and `scripts/cosim_host_e2e.sh` run it, and optionally the real silicon-bridge
  crate, against the real SoC top over a PTY; CI runs the checker this way.
  The physical Basys 3 UART session remains pending.
- RM-259 / #71 bounded AER route-table consumer for the Basys 3 SoC.
  - New canonical AerRouteTable in lib_synapse: 16 x 16-bit aer-route-v1
    entries, four-bit ready/valid source and result, one event in flight,
    MAX_HOPS=4, fail-closed invalid/reserved/hop-limit behavior, runtime
    configuration, and optional INIT_FILE.
  - Generated default identity image and metadata under synapse-link-hdl/mem/,
    reproduced by scripts/gen_aer_route_vectors.py --check and Python contract
    tests. Metadata explicitly records that this repository-local fallback is
    not NIR-derived and has no Spikenaut producer provenance.
  - Unit coverage for all identity addresses, two/three/four-lookup routes,
    invalid entries, self and multi-entry cycles, malformed writes, active
    lookup collisions, immediate rewrites, and back-to-back ready/valid use.
  - Main-SoC integration routes the lowest active frame lane before both
    LifNeuronArray weight-column selection and StdpWriteback pre-column
    capture. Failed routes are consumed as no-input ticks and still receive
    the unchanged 36-byte response.

### Changed

- The existing five-byte 0xA5 command accepts target 3 for AER entries;
  targets above 3 remain invalid. The 33-byte request, 36-byte response,
  signed Q8.8 lane order, and output-class placement are unchanged.
- Status bit 3 is now sticky ingress_fault (protocol idle-timeout abort OR
  route/configuration fault). Reset or the next accepted 0xAA frame clears
  it, with fault-set priority.
- Build order is now lib_bridge + lib_core + lib_synapse -> lib_soc;
  Verilator quality, free CI, Vivado XSim, and synthesis lists include AER.
- Added docs/aer-routing-contract.md and updated protocol, LED, connectivity,
  boundary, module-inventory, and interface documentation. These changes do
  not claim RM-259 closure: NIR producer PRs, exact-candidate Vivado evidence,
  and the live Basys 3 acceptance run remain required.

## [0.2.0] - 2026-09-14

F0+F1+F2 **demo-complete** cut for epic
[#54](https://github.com/rmems/silicon-hdl/issues/54)
([#69](https://github.com/rmems/silicon-hdl/issues/69)). Pin: `ba5d521` on
`main` ([#101](https://github.com/rmems/silicon-hdl/pull/101), 2026-09-14).

This is the first changelogged GitHub Release. Annotated git tag `v0.1.0`
already exists on `306498d` (2026-08-21, after bridge unit TBs / before N=16)
with **no** matching GitHub Release; that tag is **not** F1 demo-complete.

### Demo-complete scope

Honest F1/F2 wiring on `main` — SoC integration, not “every module in the
tree is finished.” Status vocabulary matches the README maturity table
([#100](https://github.com/rmems/silicon-hdl/pull/100) /
[#67](https://github.com/rmems/silicon-hdl/issues/67)). Live bank: exp-025 Dale
health-PASS (12:4 E/I),
[Spikenaut-SNN#47](https://github.com/rmems/Spikenaut-SNN/pull/47) @ `6965e12a`.

| Area | Status | Evidence |
|---|---|---|
| Core primitives | **works** — signed Q8.8 `LifNeuron` / `LifNeuronArray` (Dale-I subtracts, leak recovers toward 0 from either side, integrate saturates) | [#91](https://github.com/rmems/silicon-hdl/pull/91) / [#73](https://github.com/rmems/silicon-hdl/issues/73) |
| Basys SoC demo | **partial** — N=16 `spikenaut_soc_basys3_top` in Verilator; live board evidence is a one-time heartbeat smoke (LED0 blink, DONE high), **not** a UART host session | [#68](https://github.com/rmems/silicon-hdl/issues/68) PASS @ `7208d8c`; [`docs/phase-c-board-smoke.md`](docs/phase-c-board-smoke.md) |
| STDP | **not wired** — `StdpController` instantiated (Bi–Poo polarity) but write ports stay open | [#55](https://github.com/rmems/silicon-hdl/issues/55); writeback [#70](https://github.com/rmems/silicon-hdl/issues/70) (open) |
| Host UART protocol | **works** — SiliconBridge v3.0: 33-byte `0xAA` request / **36-byte** response / 5-byte `0xA5` RAM write. Output class is **not** in the frame | [#96](https://github.com/rmems/silicon-hdl/pull/96) / [#64](https://github.com/rmems/silicon-hdl/issues/64); `0xA5` [#63](https://github.com/rmems/silicon-hdl/issues/63) |
| Output-class LEDs | **works** — 3-class argmax on `status_word[15:13]` (SW15 = 1). LED-only; `FRAME_BYTES` stays 36 | [#94](https://github.com/rmems/silicon-hdl/pull/94) / [#72](https://github.com/rmems/silicon-hdl/issues/72) |
| `.mem` INIT banks | **works** — four signed Q8.8 images; host encoder signed; golden f32→Q8.8→Verilator traces pin the bank | [#95](https://github.com/rmems/silicon-hdl/pull/95) / [#66](https://github.com/rmems/silicon-hdl/issues/66); encoder honesty [#98](https://github.com/rmems/silicon-hdl/pull/98) / [#99](https://github.com/rmems/silicon-hdl/pull/99); silicon-bridge [#60](https://github.com/rmems/silicon-bridge/pull/60) |
| Docs honesty | **works** — README maturity table; `AGENTS.md` no longer claims branch protection on `main` | [#100](https://github.com/rmems/silicon-hdl/pull/100) / [#67](https://github.com/rmems/silicon-hdl/issues/67); [#101](https://github.com/rmems/silicon-hdl/pull/101) / [#87](https://github.com/rmems/silicon-hdl/issues/87) |

### Not demo-complete

These are **not** part of the v0.2.0 claim. Do not read this tag as “product
complete.”

| Non-goal | Why it is out |
|---|---|
| STDP writeback on the demo path | [#70](https://github.com/rmems/silicon-hdl/issues/70) — write ports stay detached |
| Multi-hop AER / routing table | [#71](https://github.com/rmems/silicon-hdl/issues/71) — F3 |
| FPGA↔Julia spike/action parity | [Spikenaut-SNN#6](https://github.com/rmems/Spikenaut-SNN/issues/6) Stage 3 — out of this repo |
| Stage-1 axons 5–15 | Bank columns 5–15 are structurally zero (`unused_axons`); not a missing RTL wire |
| Extending `FRAME_BYTES` | 36-byte response is the SiliconBridge v3.0 contract; class bits stay LED-only |
| Inventing weights | Retrain/export from the vault / Hub; do not hand-author `.mem` hex |
| UART host session on the board | Phase C smoke is heartbeat-only; host↔SoC E2E is Verilator / documented runbook |

### Added

- README maturity table for what actually works on `main` (addresses #67): core
  primitives, Basys SoC demo, STDP, host UART protocol, output-class LEDs
  (`status_word[15:13]`), and `.mem` INIT banks, each with works / partial / not
  wired plus evidence PRs. Explicit non-goals: Stage-1 axons 5–15, STDP
  writeback on the demo path, FPGA↔Julia spike/action parity, extending
  `FRAME_BYTES`, inventing weights. Live bank pin: Spikenaut-SNN#47 / exp-025.

- Golden SiliconBridge v3.0 UART frame vectors and a host ↔ SoC E2E runbook (addresses #64).
  - `spikenaut-core-sv/mem/golden/frame_golden_*.mem` are generated 33-byte request / 36-byte
    response byte streams that pin the wire framing this repo shares with the
    [`rmems/silicon-bridge`](https://github.com/rmems/silicon-bridge) host crate: byte count,
    big-endian word order, lane 0 first, bit `i` = neuron `i`, and signed Q8.8. `exp-025` cases
    decode words already committed under `spikenaut-core-sv/mem/`; synthetic cases are tagged and
    reach framing edges the bank cannot express.
  - New `tb_SocFrameGolden` replays every golden pair through the real `SocProtocolFsm` in both
    directions, idle and under bridge back-pressure, and fails if a 37th response byte appears —
    one stray byte would desynchronize every later host `read_exact(36)` permanently.
  - `tb_spikenaut_soc_basys3_top` gained tests 13a/13b: 13b demodulates the real `uart_tx` line
    and checks the assembled `SocProtocolFsm` → `SiliconBridge` → `UartTx` chain delivers exactly
    36 bytes, with expectations sampled from the top-level `membrane_potentials` / `spike_bitmap` /
    `sw_sync_1` nets rather than the serializer's own snapshot registers. 13a compares
    `status_word[15:13]` against the live `OutputLayer.result` by value — test 9 could only mirror
    it against the hold register that drives it.
  - `scripts/gen_golden_frame_vectors.py --check` is a drift gate wired into `scripts/quality.sh`,
    `.github/workflows/sim.yml`, and `tests/test_golden_frame_vectors.py`.
  - `tests/test_golden_frame_vectors.py` runs a model of the crate's `process_stimuli` against the
    committed bytes and asserts that wrong decodes (unsigned, little-endian, reversed lanes,
    reversed spike bits) disagree — so a framing change made here fails here, not on a board.
  - #72's output-class flags stay LED-only (`status_word[15:13]`); both frame lengths are
    unchanged and are now asserted at elaboration and in the Python suite.
  - `scripts/q88.py` gained byte-stream `.mem` I/O (`read_bytes` / `write_bytes` /
    `q88_to_be_bytes` / `q88_from_be_bytes`); it remains the single Q8.8 codec.
  - New [`docs/host-soc-e2e.md`](docs/host-soc-e2e.md): frame layout, case table, simulation-only
    and board-in-loop runbooks, and a troubleshooting table.

- Golden f32 → Q8.8 → `.mem` → Verilator LIF vectors (addresses #66).
  - `spikenaut-core-sv/mem/golden/` holds generated stimulus and expected traces derived from
    the pinned exp-025 Dale bank (Spikenaut-SNN#47 @ `6965e12a`) — no weight is authored by
    hand, and the generator asserts the f32 round trip returns the identical bank word.
  - New `tb_LifNeuron_golden` and `tb_OutputLayer_golden` replay those traces tick-for-tick
    against the real signed `LifNeuron` datapath and the #72 `OutputLayer` argmax path.
  - `scripts/gen_golden_lif_vectors.py --check` is a drift gate wired into `scripts/quality.sh`,
    `.github/workflows/sim.yml`, and `tests/test_golden_lif_vectors.py`: committed vectors that
    no longer regenerate byte-identically fail CI.
  - `tests/test_golden_lif_vectors.py` additionally replays the vectors through deliberately
    wrong LIF variants (unsigned misread, one-sided leak, wrapping instead of saturating) and
    fails if any of them reproduces the golden trace — so the vectors are shown to discriminate
    the signed path, not merely to be reproducible.
  - `scripts/q88.py` is the single signed Q8.8 codec, mirroring silicon-bridge's
    `encode_q88_signed` (whose own test vectors are re-asserted against it). silicon-bridge's
    `MemFileWriter` was not reused: it encodes through the *unsigned* `encode_q88`, which clamps
    negatives to `0` and cannot express a Dale-I word. See
    [`docs/golden-lif-vectors.md`](docs/golden-lif-vectors.md).

- Signed output-layer weights wired into the SoC (addresses #72).
  - New `OutputLayer` (`spikenaut-core-sv/rtl/OutputLayer.sv`) reduces one tick's
    `spike_bitmap` into 3 signed Q8.8 class scores against
    `merged_v2_output_weights.mem` (row-major, `addr = neuron*3 + class`) and reports the
    argmax as a one-hot result — the bank is no longer vendored-only.
  - Accumulation reuses `LifNeuron`'s guard-bit saturating idiom at every one of the 48
    steps, so a negative (Dale-inhibitory) output weight subtracts instead of misreading
    as a large positive value, and 16 summed terms saturate at the signed Q8.8 extremes
    instead of wrapping.
  - Triggered from `LifNeuronArray.tick_done`, not `step_en`: `spike_bitmap` only updates
    on `tick_done`, so a `step_en` trigger would have scored the previous tick's spikes.
  - A second `WeightRam` instance (`u_output_wram`, `ADDR_WIDTH=6`) loads the bank via
    `OUTPUT_WEIGHT_INIT_FILE`; no runtime write path (`INIT_FILE` is the only load path).
  - Surfaced on LEDs only — `SocStatusLeds` `status_word[15:13]` (previously reserved/0)
    now carries the stretched argmax. The 36-byte UART response frame is deliberately
    unchanged (see #64).
  - New `tb_OutputLayer` proves real-bank `$readmemh` loading, signed subtraction of a
    negative weight, a real shipped-bank row cross-check, and both saturation directions.
    `tb_SocStatusLeds` and `tb_spikenaut_soc_basys3_top` updated for the new bits.
    Wired into `scripts/sim_core.tcl`, `.github/workflows/sim.yml`, and `scripts/build_soc.tcl`.
- Dual MIT / Apache-2.0 licensing for maximum adoption in research and commercial hardware (addresses #6).
  - `LICENSE-MIT` and `LICENSE-APACHE-2.0` added at repository root.
  - SPDX-License-Identifier headers (`MIT OR Apache-2.0`) added to all `.sv`, `.tcl`, `.xdc`, and documentation sources.
  - README updated with license badge and standard dual-license section.
  - CHANGELOG introduced.
- Verilator CI for core RTL unit testbenches on GitHub-hosted runners (addresses #9).
  - `.github/workflows/sim.yml` created; runs `tb_LifNeuron`, `tb_WeightRam`, and `tb_NeuronParamRam` via Verilator on `push` (to `main`) and `pull_request`.
  - Uses explicit steps for the three testbenches; `rm -rf obj_dir` isolation + exact flags from issue notes (validated locally and matches PR #11 `$fatal` hardening).
  - Free CI (no Vivado license). Out-of-scope items tracked in #12 and #13.
- Deduplication Guardian (addresses #5).
  - `scripts/dedup_guardian.py` + `.github/workflows/dedup-guardian.yml` enforce the canonical single-source-of-truth on every PR.
  - Strict duplicate detection for all registered modules + near-duplicate "Dupe Radar" with diffs + Purity Score.
  - Fails the check on violations; posts beautiful radar comment on PRs.
- Release process doc: [`docs/releases.md`](docs/releases.md) — SemVer tags + GitHub Releases under `rmems` (see also #69 for v0.2.0).
- Logical timestep ADR: [`docs/timestep-contract.md`](docs/timestep-contract.md) — 1 ms SoC `step_en` (#57).
- SoC-level testbench `tb_spikenaut_soc_basys3_top` (`spikenaut-soc-sv/tb/tb_Basys3_Top.sv`) —
  direct simulation of the 1 ms `step_en` divider (reset phase, one-cycle pulse width, exact
  100_000-cycle period on every tick) and of the UART-event → tick-domain handoff (#60).
  Wired into `scripts/quality.sh`, `.github/workflows/sim.yml`, and `scripts/sim_core.tcl`.
- Bridge unit testbenches `tb_UartRx`, `tb_UartTx`, and `tb_SiliconBridge` (#58) — 2FF
  sync, baud-timed 8N1, and `tx_busy` handshake. Wired into `scripts/quality.sh`,
  `.github/workflows/sim.yml`, and `scripts/sim_core.tcl`.
- SoC application protocol FSM (#62) — canonical `SocProtocolFsm` decodes the
  `0xAA` + 16-word big-endian host frame, holds a completed stimulus frame for
  the next logical tick, and emits the 36-byte potential/spike/aux response
  with `tx_busy`-safe serialization. Incomplete RX frames abort after an
  inter-byte idle timeout (not mid-payload `0xAA` resync). `tb_SocProtocolFsm`
  covers decode, byte order, busy stalls, latest-wins pending snapshots, and
  RX idle-timeout recovery; the N=16 PE now exposes packed membrane readback.
- LED / status map (#65) — [`docs/led-map.md`](docs/led-map.md), combinational
  `SocStatusLeds` mux (SW15 after 2FF), FSM status outputs (`rx_busy`,
  `rx_abort`, `tx_frame_active`), and SoC-only `constraints/basys3_soc.xdc`.
- Runtime weight/param RAM write (#63) — `SocProtocolFsm` decodes a 5-byte
  `0xA5` + target + addr + Q8.8 frame and pulses `wr_en` onto `WeightRam` and
  both `NeuronParamRam` instances. Writes that land during a PE sweep are held
  until idle. `INIT_FILE` cold-start is unchanged; the PE keeps the read
  address when idle. STDP writeback stays open (#70).
  `tb_SocProtocolFsm` and `tb_spikenaut_soc_basys3_top` prove a host overwrite
  and that `we` is not hard-tied 0.

### Changed

- `AGENTS.md` no longer asserts that branch protection on `main` guards the
  self-hosted Vivado CI `push` path. Re-measured 2026-09-14: `main` is
  `protected: false` with no rulesets; a direct push still runs repo scripts on
  the Vivado workstation with no review gate. Recommended follow-ups are listed
  but not claimed as enabled (addresses #87).

- `docs/interface-alignment.md` now records the host-side `.mem` encoder as **signed**
  two's-complement Q8.8. silicon-bridge
  [#60](https://github.com/rmems/silicon-bridge/pull/60) (`e201514`) made
  `FpgaParameterExporter`'s `FixedPointEncode::encode_q88` return `encode_q88_signed`, so
  the §1.3.1 "host-encoder compatibility gap" opened by #73 is closed upstream.
  §1.1, §1.2, §1.3, §1.4, the §3 compatibility table, and the §5 findings table were
  corrected (including `FpgaParameters` fields, which are `Vec<i16>`), and §1.3.1 was
  rewritten from an open mismatch into the resolved history with an explicit *Correction:*
  note. The #73/#91 entries below are left as written — they describe what was true at the
  time. The `spikenaut_soc_basys3_top` sign-bit-set threshold/leak write guard stays: it
  defends against any host, not only an out-of-date encoder. Matches the corrections already
  made to `scripts/q88.py` and `docs/host-soc-e2e.md` in
  [#96](https://github.com/rmems/silicon-hdl/pull/96).

- `LifNeuron` and `StdpController` update only when `step_en` is high; SoC pulses it at 1 kHz (#60).
- [`docs/resource-budget-n16.md`](docs/resource-budget-n16.md) refreshed against a real routed
  build: 892 LUTs / 1660 FFs / 1.5 BRAM tiles / 0 DSPs / 36 IOBs, WNS +1.230 ns, WHS +0.106 ns,
  zero failing endpoints. The prior figures were the #61 snapshot and understated LUTs by 3.2x
  after #62 and #65 landed. `scripts/build_soc.tcl` now also emits `utilization_hier.rpt`,
  which attributes the total per module: `SocProtocolFsm` is ~61% of LUTs and ~68% of
  flip-flops (it holds both an active and a pending 16-word response snapshot), while
  `SocStatusLeds` costs only 49 LUTs / 55 FFs.
- `UartRx`'s `rx_sync_0`/`rx_sync_1` clock-domain-crossing pair now carries
  `(* ASYNC_REG = "TRUE" *)` (#84), so synthesis packs it into adjacent slices and will
  not replicate or retime the flops. Every 2FF synchronizer in the repo now declares it;
  the `sw` pair got the same treatment in #83.
- Vivado CI runs on `push` to `main` (self-hosted) as well as same-repository PRs / dispatch.
- Post-transfer hygiene: live docs and issue links point at
  [`rmems/silicon-hdl`](https://github.com/rmems/silicon-hdl) after return from Limen-Neural (#75).
- `StdpController` LTP/LTD polarity matches classical causal STDP (Bi–Poo): pre-then-post
  potentiates, post-then-pre depresses (#55). `tb_StdpController` updated to lock the policy.
- `spikenaut_soc_basys3_top` drives `led` from `SocStatusLeds` and publishes
  synchronized `sw` as response bytes 34–35 (`aux_state`). Default SW15=0 keeps
  the N=16 spike-bitmap view from #81.

### Fixed

- Signed Dale E/I (inhibitory) path for `LifNeuron` / `LifNeuronArray` (addresses #73).
  - `weight` and `membrane_potential` are now read as signed two's-complement Q8.8 instead of
    unsigned, so an inhibitory weight (e.g. `0xFF00` = `-1.0`) subtracts from the membrane instead
    of misreading as a large positive integer and looking excitatory.
  - Leak now decays the membrane symmetrically toward the 0 resting potential from either side
    (a negative/inhibited membrane recovers upward, clamped at 0) instead of only draining a
    positive one; integration saturates at the signed Q8.8 extremes (`16'h7FFF` / `16'h8000`)
    instead of wrapping.
  - `tb_LifNeuron`, `tb_LifNeuronArray`, and `tb_spikenaut_soc_basys3_top` gained mixed-sign
    coverage proving no false spikes from inhibitory rows under the old unsigned misread.
  - `spikenaut-core-sv/mem/README.md` documents the signed Q8.8 contract for every `.mem` image
    and the host runtime-write path.
  - `spikenaut_soc_basys3_top` now rejects a sign-bit-set threshold write instead of storing it:
    since the threshold compare is signed, a negative threshold would make an idle neuron spike
    continuously (relevant while the host-side `FixedPointEncode` encoder is still unsigned-only,
    see `docs/interface-alignment.md` §1.3.1). Weight writes are exempt — a negative weight is the
    intended inhibitory case.

- STDP polarity inversion vs Bi–Poo / Song–Miller–Abbott convention (#55).
- SoC protocol snapshot capture stays inline NBA in `always_ff` (Verilator and
  XSim reject `task automatic ... ref` from sequential logic). `frame_send` is
  armed only after a consumed host `0xAA` frame, not on every 1 ms `tick_done`
  (#62).

[Unreleased]: https://github.com/rmems/silicon-hdl/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/rmems/silicon-hdl/compare/v0.1.0...v0.2.0
