# SPDX-License-Identifier: MIT OR Apache-2.0
"""Exercise the HostStep/1 trace checks without a compiler in the Python job."""

import subprocess
from unittest.mock import patch

import pytest

import test_host_step as replay


# Verilator 5.020, tb_HostStep at 9987761. Pin the wire payloads independently
# of soc_reference so a parser or arithmetic regression cannot bless itself.
FRAMES = (
    "013401330134013301350135ff00ff00ff00ff00013401340139013c013c013900001234",
    "005a0059005a0059005b005bffdaffdaffdaffda005a005a005f00620062005f00001234",
    "000e000f000e000f000c000cff0dffc400ab002200110011001500140014001501001234",
    "0199019a0199019a01980198fee7ff000000ff00019801980195019301930195000a1234",
    "00c0000000bf000000be00bdff4bff6bff1e007800be00bd00bb00b900b900bb02001234",
    "00000000000000000000000000000000fff8000000000000000000000000000000001234",
    "0199019a0199019a01980198ff00ff00ff00ff00019801980195019301930195000a1234",
    "01f3000001f3000001f301f3fedafedafedafeda01f201f201f401f501f501f4fc351234",
)
TRANSCRIPT = "".join(
    f"TRACE {schedule} {tick} {frame}\n"
    for schedule in range(2)
    for tick, frame in enumerate(FRAMES, start=1)
) + "TB_HOST_STEP: ALL TESTS PASSED\n"


def test_replay_driver_checks_both_schedules(capsys):
    build = subprocess.CompletedProcess(["verilator"], 0)
    run = subprocess.CompletedProcess(["Vtb_HostStep"], 0, stdout=TRANSCRIPT)
    with patch.object(replay.subprocess, "run", side_effect=[build, run]) as execute:
        replay.main()
    assert "-DHOST_STEP_SIM" in execute.call_args_list[0].args[0]
    assert "2 UART schedules x 8 ticks matched" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("original", "replacement", "reason"),
    [
        ("01340133", "01350133", "schedule 0 tick 1"),  # potential
        ("000a1234", "000b1234", "schedule 0 tick 4"),  # spike bit
        ("TRACE 1 4", "TRACE 1 5", "out of order"),
        ("TRACE 1 1", "DROP 1 1", "missing or extra"),
        ("ALL TESTS PASSED", "ABORT", "missing test completion"),
    ],
)
def test_reject_corrupt_or_incomplete_trace(original, replacement, reason):
    with pytest.raises(SystemExit, match=reason):
        replay.check_trace(TRANSCRIPT.replace(original, replacement, 1))


def test_reject_route_drift_before_compilation():
    with patch.object(replay, "check_committed", return_value=1), pytest.raises(
        SystemExit, match="identity fixture mismatch"
    ):
        replay.main()
