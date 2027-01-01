<!-- SPDX-License-Identifier: MIT OR Apache-2.0 -->
<!-- Last updated: 2026-08-15 -->

# Logical timestep contract

ADR for GitHub [#57](https://github.com/rmems/silicon-hdl/issues/57) /
[#60](https://github.com/rmems/silicon-hdl/issues/60).

## Decision

| Item | Value |
| --- | --- |
| Fabric clock | 100 MHz (10 ns) on Basys 3 `clk` |
| Logical tick | **1 ms** (1 kHz) = **100_000** fabric cycles |
| Enable | One-cycle `step_en` from SoC divider in `spikenaut_soc_basys3_top` |
| Core | `LifNeuron` and `StdpController` update only when `step_en` is 1 (`StdpWriteback` pulses a local stdp_tick once per SoC tick, after `tick_done`) |
| STDP `WINDOW_WIDTH` | Counts **ticks**, not fabric clocks |
| Host step | [Simulation-only HostStep/1](host-step.md) pauses the divider after negotiation. Ordinary builds stay free-running. |

No breadboard. The on-board oscillator is the only clock.

## Non-goals

- Live board program in CI ([#68](https://github.com/rmems/silicon-hdl/issues/68))
- Multi-neuron time-mux ([#61](https://github.com/rmems/silicon-hdl/issues/61))
