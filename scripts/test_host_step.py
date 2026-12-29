#!/usr/bin/env python3
# SPDX-License-Identifier: MIT OR Apache-2.0
"""Build a fresh simulation-only host-step SoC and check both UART schedules."""

from pathlib import Path
import struct
import subprocess
import tempfile

from gen_aer_route_vectors import check_committed
from gen_parity_fixture import load_bank, one_hot
from soc_reference import Stimulus, run_fixture

ROOT = Path(__file__).resolve().parents[1]


def check_trace(output: str) -> None:
    # Independent tick sequence: idle and staged-zero both leak once.
    # The unconsumed second lane after tick 8 must disappear on reset.
    lanes = [0, None, 1, 2, 4, None, 2, 0]
    inputs = [
        Stimulus(one_hot(lane) if lane is not None else (0,) * 16)
        for lane in lanes
    ]
    trace = run_fixture(inputs, load_bank(), ticks_per_frame=1, base_tick=1)
    records = [line.split() for line in output.splitlines() if line.startswith("TRACE ")]
    if len(records) != 2 * len(trace) or "TB_HOST_STEP: ALL TESTS PASSED" not in output:
        raise SystemExit("missing or extra replay samples, or missing test completion")
    for index, (_, schedule, tick, payload) in enumerate(records):
        run, offset = divmod(index, len(trace))
        expected = trace[offset]
        if (int(schedule), int(tick)) != (run, expected.tick):
            raise SystemExit(f"out of order at sample {index}: schedule={schedule} tick={tick}")
        actual = struct.unpack(">16hHH", bytes.fromhex(payload))
        reference = (*expected.potentials, expected.spike_bitmap, 0x1234)
        if actual != reference:
            raise SystemExit(
                f"schedule {run} tick {tick}: expected {reference}, received {actual}"
            )
    print("PASS: 2 UART schedules x 8 ticks matched the pinned Q8.8 reference")


def main() -> None:
    if check_committed():
        raise SystemExit("AER identity fixture mismatch")
    sources = [
        *sorted(ROOT.glob("spikenaut-bridge-sv/rtl/*.sv")),
        *sorted(ROOT.glob("spikenaut-core-sv/rtl/*.sv")),
        ROOT / "synapse-link-hdl/src/AerRouteTable.sv",
        *sorted(ROOT.glob("spikenaut-soc-sv/rtl/*.sv")),
        *sorted(ROOT.glob("spikenaut-soc-sv/tb/host_step/*.sv")),
    ]
    with tempfile.TemporaryDirectory(prefix="host-step-") as build:
        subprocess.run(
            [
                "verilator", "--binary", "--timing", "-j", "1",
                "-Wno-WIDTHEXPAND", "-Wno-DECLFILENAME", "-Wno-TIMESCALEMOD",
                "-DHOST_STEP_SIM", "--top-module", "tb_HostStep",
                "--Mdir", build, *sources,
            ],
            cwd=ROOT, check=True,
        )
        sim = subprocess.run(
            [Path(build) / "Vtb_HostStep"], cwd=ROOT, stdout=subprocess.PIPE, text=True,
        )
        print(sim.stdout, end="")
        sim.check_returncode()
        check_trace(sim.stdout)


if __name__ == "__main__":
    main()
