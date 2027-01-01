<!-- SPDX-License-Identifier: MIT OR Apache-2.0 -->
<!-- Last updated: 2026-11-02 -->
# Phase C: optional board-in-loop smoke (self-hosted only)

Design stub for **Phase C** of the quality checkup epic. This document is intentional
skeleton only — it does **not** implement hardware CI automation. A one-time manual
smoke was executed per [#68](https://github.com/rmems/silicon-hdl/issues/68); see
[Smoke log](#smoke-log) below. That execution was manual (local Tcl/batch, no GUI
interaction, no camera/JTAG-probe automation) — it does not itself add hardware CI.

| Item | Link |
| --- | --- |
| Tracking issue | [rmems/silicon-hdl#32](https://github.com/rmems/silicon-hdl/issues/32) |
| Smoke execution issue | [rmems/silicon-hdl#68](https://github.com/rmems/silicon-hdl/issues/68) |
| Parent epic | [rmems/silicon-hdl#23](https://github.com/rmems/silicon-hdl/issues/23) |
| Phase B dependency | [rmems/silicon-hdl#31](https://github.com/rmems/silicon-hdl/pull/31) (optional self-hosted Vivado CI) |

## Smoke log

| Date | HEAD | Board / target | Method | Result |
| --- | --- | --- | --- | --- |
| 2026-09-13 | `7208d8c` | Digilent Basys 3, JTAG target `Digilent/210183BF7C8CA` | Manual, local Tcl/batch (no GUI) | **PASS** |

Details of the 2026-09-13 run:

1. **Bitstream**: `vivado_projects/spikenaut_soc/output/spikenaut_soc.bit` rebuilt from
   `main` at `7208d8c` via `vivado -mode batch -source scripts/build_soc.tcl`
   (Vivado 2026.1). 0 errors, 0 critical warnings, WNS = 0.751 ns / WHS = 0.027 ns
   (timing met).
2. **Program**: board programmed over JTAG via `open_hw_manager` /
   `connect_hw_server` / `program_hw_devices` in a Tcl batch script (same
   `hw_server` path the Vivado GUI uses — no GUI session was opened). DRC: 0
   errors. `hw_server` reported startup status `HIGH` (DONE asserted) after
   `program_hw_devices`.
3. **Functional check**: BTNC pressed to reset, SW15 set high (status mode per
   [`led-map.md`](led-map.md)). LED0 (`heartbeat` = `tick_cnt[8]`, ~1.95 Hz)
   confirmed **blinking** by direct visual observation of the physical board.
   Green DONE LED lit; seven-segment shows its expected undriven/floating
   pattern (no constraint drives it — not a fault).
4. **Scope note**: this was a manual, one-time execution to close out #68. No
   new workflow YAML, programmer script, or JTAG-probe automation was added —
   see [Suggested approach](#suggested-approach-future-work) below for what a
   repeatable/automated version would still need (label-gated workflow,
   UART smoke, runner labels).

## UART host session log

The LED heartbeat above is **not** a UART host session. That is the remaining
board proof for epic [#54](https://github.com/rmems/silicon-hdl/issues/54) and
[silicon-bridge#84](https://github.com/rmems/silicon-bridge/issues/84). Procedure:
[`host-soc-e2e.md`](host-soc-e2e.md) Runbook B. A co-sim run never belongs here.

| Date | silicon-hdl HEAD | silicon-bridge HEAD | Board / port / switches | `host_e2e_check.py` line | `uart_host_smoke` line | LD3 on invalid route |
| --- | --- | --- | --- | --- | --- | --- |
| — | — | — | **not yet recorded** | — | — | — |

## Goals

- Optional smoke that programs a **Basys 3** from a known-good SoC bitstream and checks a
  minimal live response (LED and/or UART).
- Run only on a **self-hosted** host with board attached.
- Stay out of the free-stack quality path (`./scripts/quality.sh`, Verilator, guardian).

## Non-goals

- **Never** required on free `ubuntu-latest` GitHub Actions runners.
- **Never** block pull requests when hardware is offline or absent.
- Full regression suites, multi-board farms, or production flash pipelines.
- Rework of Phase B `.github/workflows/vivado-ci.yml` as a prerequisite for this stub.

## Prerequisites

| Prerequisite | Notes |
| --- | --- |
| Basys 3 | Artix-7 `xc7a35tcpg236-1` |
| Cable | USB JTAG (+ UART if UART smoke is enabled) |
| Programmer | `scripts/program_basys3.tcl` (Vivado `hw_server`) **or** `openFPGALoader` |
| Bitstream | From `scripts/build_soc.tcl` (Phase B artifact or on-host rebuild) |
| Runner labels | e.g. `self-hosted` plus a board label (`basys3` / `board` — TBD); align with #31 runner setup |

## Suggested approach (future work)

1. **Label-gated workflow** (name TBD, e.g. `board-smoke`):
   - Triggers: `workflow_dispatch` and/or PR label (same pattern as `vivado-ci` in Phase B).
   - Runner: self-hosted only; not listed as a required check for free runners.
2. **Obtain bitstream**:
   - Prefer artifact from a successful Phase B `build_soc` job, or rebuild with
     `vivado -mode batch -source scripts/build_soc.tcl` on the board-capable host.
3. **Program**:
   - `openFPGALoader` with the Basys 3 cable/profile, **or**
   - Vivado hardware manager / `hw_server` Tcl program sequence.
4. **Minimal smoke** (pick the smallest observable pass/fail):
   - LED: known pattern or static pin state after configuration.
   - UART: run the [board UART command](host-soc-e2e.md#runbook-b--board-in-the-loop)
     with the serial port and switch pattern for the connected board.
5. **Failure policy**:
   - Job fails only when board smoke was **explicitly requested** and the host was expected
     online; document skip/disable when the board is disconnected.

## Out of scope for this skeleton PR

- No new workflow YAML.
- No programming scripts beyond what already exists for manual use.
- No change to free-runner CI required checks.

## Open questions

- Prefer `openFPGALoader` vs Vivado `hw_server` as the default programmer on the self-hosted host?
- Exact runner label name for board-capable machines?
- UART smoke baud / protocol byte sequence once SiliconBridge demo path is fixed for lab use?
- Artifact retention and path for `.bit` from Phase B jobs?

## References

- Epic #23 — Quality checkup stack (phased A→B→C)
- Phase C tracking #32
- Phase B PR #31 — optional Vivado CI on self-hosted runner
- `scripts/build_soc.tcl` — SoC synth/implement/bitstream for Basys 3
- `AGENTS.md` — free-stack vs optional Vivado CI notes
