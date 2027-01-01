#!/usr/bin/env python3
# SPDX-License-Identifier: MIT OR Apache-2.0
"""Exact-value host <-> SoC session over a real serial port (#54).

silicon-bridge's ``uart_host_smoke`` passes on any 36-byte reply -- its own docs
note that a reply from *any* serial device reads as valid. That is the right bar
for "the crate opened the port and decoded a frame", and the wrong one for "this
is our 16-neuron network computing the right answer". This script supplies the
second bar, and runs unchanged against a programmed Basys 3 or the PTY co-sim.

Why exact values are possible at all
------------------------------------
Ticks free-run at 1 ms and the host cannot align with them, so membrane traces
are normally timing-dependent. The checker waits for the network to return
to rest before each request. It then models one tick per active lane in
ascending order and compares the final tick, using the bit-exact
``lif_reference`` model. An empty frame consumes one no-input tick.

What a PASS requires
--------------------
Exactly 36 bytes with no 37th, an aux word echoing the physical switches, exact
potentials and spike flags for all 16 input lanes, sync-valued payload treated
as data, ordered multi-lane drain, runtime weight/threshold writes (#63) and
AER routes (#71) changing the computation as predicted, an invalid route still
answering with a normal no-input frame, and a soak that stays in sync.

Runtime writes survive BTNC and are restored before the script exits; a failure
mid-restore leaves the board dirty, which the report says. Reprogram if in doubt.
"""

from __future__ import annotations

import argparse
import errno
import json
import math
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import lif_reference
import q88

try:
    from termios import error as TermiosError
except ImportError:  # Windows pySerial does not use termios.
    TermiosError = OSError

SERIAL_IO_ERRORS = (OSError, TermiosError)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WEIGHTS = REPO_ROOT / "spikenaut-core-sv" / "mem" / "merged_v2_weights.mem"
DEFAULT_THRESHOLDS = REPO_ROOT / "spikenaut-core-sv" / "mem" / "merged_v2_thresholds.mem"
DEFAULT_LEAKS = REPO_ROOT / "spikenaut-core-sv" / "mem" / "merged_v2_decay.mem"

NUM_NEURONS = 16
REQUEST_BYTES = 33
RESPONSE_BYTES = 36
STIMULUS_SYNC = 0xAA
WRITE_SYNC = 0xA5
READ_SYNC = 0xA6
#: SW14 enables online STDP, which rewrites the weights these checks depend on.
SW_LEARN_BIT = 14

TARGET_WEIGHT = 0
TARGET_THRESHOLD = 1
TARGET_ROUTE = 3

ROUTE_VALID = 0x8000
ROUTE_TERMINAL = 0x4000


def route_identity(addr: int) -> int:
    """The aer-route-v1 reset-image entry for ``addr``."""
    return ROUTE_VALID | ROUTE_TERMINAL | addr



TICK_S = 0.001
#: Margin on top of the computed settle time; host sleep is never exact.
SETTLE_MARGIN_S = 0.010

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def encode_request(words: list[int]) -> bytes:
    """``0xAA`` plus 16 big-endian words, lane 0 first. Words are raw bit patterns."""
    if len(words) != NUM_NEURONS:
        raise ValueError(f"need {NUM_NEURONS} lanes, got {len(words)}")
    return bytes([STIMULUS_SYNC]) + struct.pack(f">{NUM_NEURONS}H", *words)


def encode_write(target: int, addr: int, data: int) -> bytes:
    """The 5-byte ``0xA5`` runtime-write frame."""
    return bytes([WRITE_SYNC, target, addr]) + struct.pack(">H", data & 0xFFFF)


def lane_request(lane: int, word: int = 0x0100) -> list[int]:
    """A frame with one active lane. The SoC treats any non-zero word as an event."""
    words = [0] * NUM_NEURONS
    words[lane] = word
    return words


@dataclass(frozen=True)
class Response:
    potentials: tuple[int, ...]
    spike_word: int
    aux: int


def decode_response(raw: bytes) -> Response:
    """Split a 36-byte reply. Spike bit ``i`` is neuron ``i``."""
    if len(raw) != RESPONSE_BYTES:
        raise ValueError(f"response is {len(raw)} bytes, need {RESPONSE_BYTES}")
    potentials = tuple(
        q88.q88_from_be_bytes(raw[i], raw[i + 1]) for i in range(0, 2 * NUM_NEURONS, 2)
    )
    spike_word, aux = struct.unpack(">2H", raw[2 * NUM_NEURONS :])
    return Response(potentials, spike_word, aux)


@dataclass
class Bank:
    """The banks the bitstream was built from, plus any runtime writes made since."""

    weights: list[int]
    thresholds: list[int]
    leaks: list[int]

    @classmethod
    def load(cls, weights: Path, thresholds: Path, leaks: Path) -> Bank:
        bank = cls(q88.read_mem(weights), q88.read_mem(thresholds), q88.read_mem(leaks))
        if len(bank.weights) != NUM_NEURONS * NUM_NEURONS:
            raise ValueError(f"{weights}: expected {NUM_NEURONS ** 2} words")
        for name, words in (("thresholds", bank.thresholds), ("leaks", bank.leaks)):
            if len(words) != NUM_NEURONS:
                raise ValueError(f"{name}: expected {NUM_NEURONS} words")
        # Both are premises of the at-rest argument in the module docstring: no
        # leak means no return to rest, and a threshold at or below 0 means a
        # resting neuron is already spiking.
        if min(bank.leaks) <= 0:
            raise ValueError("every leak must be positive for replies to be timing-independent")
        if min(bank.thresholds) <= 0:
            raise ValueError("every threshold must be positive for 0 to be a resting state")
        return bank

    def settle_ticks(self) -> int:
        """Bound the idle ticks needed for every membrane to return to zero."""
        # +1 for the refractory tick a spiking neuron spends clearing.
        max_drive = min(-lif_reference.MIN_MEM, NUM_NEURONS * max(abs(w) for w in self.weights))
        return math.ceil(max_drive / min(self.leaks)) + 1

    def settle_s(self) -> float:
        return self.settle_ticks() * TICK_S + SETTLE_MARGIN_S

    @staticmethod
    def weight_addr(neuron: int, column: int) -> int:
        return neuron * NUM_NEURONS + column

    def expect(self, column: int | tuple[int | None, ...] | None) -> tuple[list[int], int]:
        """Simulate a frame from rest. A None column consumes a no-input tick."""
        columns = column if isinstance(column, tuple) else (column,)
        potentials = []
        spike_word = 0
        for neuron in range(NUM_NEURONS):
            state = lif_reference.reset_state()
            for active in columns:
                state = lif_reference.step(
                    state,
                    weight=0 if active is None else self.weights[self.weight_addr(neuron, active)],
                    threshold=self.thresholds[neuron],
                    leak=self.leaks[neuron],
                    spike_in=active is not None,
                )
            potentials.append(state.membrane)
            spike_word |= int(state.spike_out) << neuron
        return potentials, spike_word


@dataclass
class ScenarioResult:
    name: str
    request: str
    response: str
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.failures


class NoBytesWritten(OSError):
    """The transport reported that it accepted none of a frame."""


class Session:
    """One port, one bank, one list of results."""

    def __init__(
        self, port, bank: Bank, expect_sw: int, *, timeout_s: float,
        quiet_s: float, tick_file: Path | None = None,
    ):
        self.port = port
        self.bank = bank
        self.expect_sw = expect_sw
        self.timeout_s = timeout_s
        self.quiet_s = quiet_s
        self.results: list[ScenarioResult] = []
        self.in_sync = True
        self._transport_usable = True
        self.tick_file = tick_file
        self._previous_settle_ticks = 0

    def _read_until_quiet(self, size: int = RESPONSE_BYTES) -> tuple[bytes, bool]:
        """Read one frame and detect excess bytes within the idle window."""
        buffer = bytearray()
        now = time.monotonic()
        deadline = now + self.timeout_s
        last_rx = now
        poll_s = self.port.timeout
        try:
            while now < deadline:
                wait_s = min(poll_s, deadline - now)
                if len(buffer) == size:
                    wait_s = min(wait_s, max(0.0, last_rx + self.quiet_s - now))
                chunk = self._receive(size - len(buffer) or 1, wait_s)
                now = time.monotonic()
                if chunk:
                    buffer += chunk
                    last_rx = now
                if len(buffer) > size:
                    break
                if not chunk and len(buffer) == size and last_rx + self.quiet_s <= min(now, deadline):
                    return bytes(buffer), True
            return bytes(buffer), False
        finally:
            if self._transport_usable and self.port.timeout != poll_s:
                self._receive(0, poll_s)

    def _receive(self, count: int, timeout: float) -> bytes:
        try:
            if self.port.timeout != timeout:
                self.port.timeout = timeout
            return self.port.read(count) if count else b""
        except SERIAL_IO_ERRORS as exc:
            code = getattr(exc, "errno", None) or (exc.args[0] if exc.args else None)
            # An interrupted/would-block receive leaves the already-sent frame
            # intact. Other receive errors may mean the port is disconnected.
            if code not in (errno.EINTR, errno.EAGAIN, errno.EWOULDBLOCK):
                self._transport_usable = False
            raise

    def _settle(self) -> None:
        if self.tick_file is None:
            time.sleep(self.bank.settle_s())
            return

        # Use the earlier bank too: a restore may reduce the drive bound
        # while neurons still carry membrane from the previous stimulus.
        ticks = self.bank.settle_ticks()
        tick = int(self.tick_file.read_text(encoding="ascii"))
        # The starting publication can be one tick behind the RTL.
        goal = tick + max(ticks, self._previous_settle_ticks) + 1
        deadline = time.monotonic() + self.timeout_s
        while tick < goal:
            time.sleep(0.01)
            observed = int(self.tick_file.read_text(encoding="ascii"))
            if observed < tick:
                raise RuntimeError("simulator tick counter moved backwards")
            now = time.monotonic()
            if observed > tick:
                tick = observed
                deadline = now + self.timeout_s
            elif now >= deadline:
                raise TimeoutError("simulator made no tick progress while settling")
        self._previous_settle_ticks = ticks

    def _send(self, frame: bytes) -> None:
        try:
            written = self.port.write(frame)
            if written == len(frame):
                self.port.flush()
            elif written != 0:
                raise OSError(f"partial UART write: {written} of {len(frame)} bytes")
        except SERIAL_IO_ERRORS as exc:
            self._transport_usable = False
            if isinstance(exc, OSError):
                raise
            raise OSError(f"UART write or drain failed: {exc}") from exc
        if written == 0:
            raise NoBytesWritten("UART write accepted no bytes")

    def write(self, target: int, addr: int, data: int) -> None:
        """Runtime write. Writes arm no response."""
        self._send(encode_write(target, addr, data))

    def _restore(self, target: int, words: dict[int, int]) -> None:
        failed = []
        for addr, word in words.items():
            if not self._transport_usable:
                failed.append(f"{addr} (not attempted: transport unavailable or transmit framing uncertain)")
                continue
            try:
                self.write(target, addr, word)
            except OSError as exc:
                failed.append(f"{addr}: {exc}")
        if failed:
            raise RuntimeError(
                f"restore failed for RAM target {target}, addresses {', '.join(failed)}. "
                "Runtime configuration may still be changed. Reprogram the test bitstream."
            )

    def _check_ram_word(self, target: int, addr: int, expected: int) -> None:
        request = bytes((READ_SYNC, target, addr, 0, 1))
        self._send(request)
        raw, quiet = self._read_until_quiet(len(request) + 2)
        if not quiet or raw[:len(request)] != request:
            raise RuntimeError(f"invalid RAM readback for target {target}, address {addr}")
        (actual,) = struct.unpack(">h", raw[len(request):])
        if actual != expected:
            raise RuntimeError(
                f"RAM target {target}, address {addr}: read {actual}, expected {expected}"
            )

    def exchange(self, name: str, words: list[int], column: int | tuple[int | None, ...] | None) -> None:
        """Send one frame and check the reply against ``Bank.expect(column)``."""
        if not self.in_sync:
            return
        self._settle()
        request = encode_request(words)
        self._send(request)
        raw, quiet = self._read_until_quiet()

        result = ScenarioResult(name, request.hex(), raw.hex())
        self.results.append(result)
        if len(raw) != RESPONSE_BYTES:
            result.failures.append(f"got {len(raw)} bytes, need exactly {RESPONSE_BYTES}")
            # Every later byte boundary is now in doubt, so nothing downstream of
            # this could mean anything. Stop rather than report a cascade.
            self.in_sync = False
            return

        if not quiet:
            result.failures.append("response deadline expired before the quiet window completed")
            self.in_sync = False
            return

        response = decode_response(raw)
        if response.aux != self.expect_sw:
            result.failures.append(
                f"aux 0x{response.aux:04X} != switches 0x{self.expect_sw:04X}: "
                "wrong peer, wrong switch setting, or a shifted frame"
            )
        if response.aux >> SW_LEARN_BIT & 1:
            result.failures.append("SW14 is high: STDP is rewriting the weights under test")
        potentials, spike_word = self.bank.expect(column)
        if list(response.potentials) != potentials:
            diffs = [
                f"n{n}: got {got:#x} want {want:#x}"
                for n, (got, want) in enumerate(zip(response.potentials, potentials))
                if got != want
            ]
            result.failures.append("potentials differ: " + ", ".join(diffs))
        if response.spike_word != spike_word:
            result.failures.append(f"spike word 0x{response.spike_word:04X} != 0x{spike_word:04X}")

    def run(self, *, soak: int, hold_fault_s: float) -> None:
        self._drain_stale()
        self.exchange("no_input_baseline", [0] * NUM_NEURONS, None)
        for lane in range(NUM_NEURONS):
            self.exchange(f"lane_{lane}", lane_request(lane), lane)
        self.exchange("sync_valued_payload", [0xAAA5, 0, 0xA5AA] + [0] * 13, (0, 2))
        self.exchange("multi_lane_drain", [0, 0, 0xFF00, 0, 0x0100] + [0] * 11, (2, 4))
        if any(not result.passed for result in self.results):
            return

        # Route RAM has no readback. Reject banks where an overwritten source
        # could alias another destination (or a drop) during the identity probe.
        replies = [self.bank.expect(lane) for lane in range(NUM_NEURONS)]
        replies.append(self.bank.expect(None))
        for lane in (0, 1, 2, 3):
            if replies.count(replies[lane]) != 1:
                raise ValueError(f"route probe needs a distinct reply for column {lane}")
        threshold_probe = self._threshold_probe()
        if not self._weight_write_scenarios():
            return
        if not self._threshold_write_scenarios(*threshold_probe):
            return
        if not self._route_scenarios(hold_fault_s):
            return
        for i in range(soak):
            lane = i % NUM_NEURONS
            self.exchange(f"soak_{i}_lane_{lane}", lane_request(lane), lane)

    def _drain_stale(self) -> None:
        """Clear what an earlier run left in the host buffer, before anything is sent."""
        self.port.reset_input_buffer()

    def _verify_restoration(self, name: str, lane: int) -> bool:
        if not self.in_sync:
            self.results[-1].failures.append("restoration could not be verified after losing framing")
            return False
        self.exchange(name, lane_request(lane), lane)
        result = self.results[-1]
        if not result.passed:
            result.failures.append("restoration unverified; reprogram the test bitstream before retrying")
        return result.passed

    def _weight_write_scenarios(self) -> bool:
        # Use a small signed weight that differs from the original word.
        neuron, column, word = 0, 5, 0x0040
        addr = self.bank.weight_addr(neuron, column)
        original = self.bank.weights[addr]
        if word == original:
            word = -word
        self._check_ram_word(TARGET_WEIGHT, addr, original)
        try:
            self.write(TARGET_WEIGHT, addr, word)
            self.bank.weights[addr] = word
            self.exchange("weight_write_applies", lane_request(column), column)
        finally:
            self._restore(TARGET_WEIGHT, {addr: original})
            self.bank.weights[addr] = original
        return self._verify_restoration("weight_write_restored", column)

    def _threshold_probe(self) -> tuple[int, int, int]:
        """Find a legal threshold that changes the spike bit on a resting lane."""
        for neuron, threshold in enumerate(self.bank.thresholds):
            for column in range(NUM_NEURONS):
                weight = self.bank.weights[self.bank.weight_addr(neuron, column)]
                if 0 < weight < threshold:
                    return neuron, column, weight
                if threshold <= weight < 0x7FFF:
                    return neuron, column, weight + 1
        raise ValueError("bank has no positive threshold probe that changes a spike bit")

    def _threshold_write_scenarios(self, neuron: int, column: int, word: int) -> bool:
        original = self.bank.thresholds[neuron]
        self._check_ram_word(TARGET_THRESHOLD, neuron, original)
        try:
            self.write(TARGET_THRESHOLD, neuron, word)
            self.bank.thresholds[neuron] = word
            self.exchange("threshold_write_applies", lane_request(column), column)
        finally:
            self._restore(TARGET_THRESHOLD, {neuron: original})
            self.bank.thresholds[neuron] = original
        if self.in_sync:
            self._check_ram_word(TARGET_THRESHOLD, neuron, original)
        return self._verify_restoration("threshold_write_restored", column)

    def _route_scenarios(self, hold_fault_s: float) -> bool:
        # 0 -> 1 -> 2: three lookups, so lane 0 must now select column 2.
        chain = {0: ROUTE_VALID | 1, 1: ROUTE_VALID | 2, 2: route_identity(2)}
        try:
            for addr, entry in chain.items():
                self.write(TARGET_ROUTE, addr, entry)
            self.exchange("route_multihop", lane_request(0), 2)
        finally:
            self._restore(TARGET_ROUTE, {addr: route_identity(addr) for addr in chain})
        first_restored = self._verify_restoration("route_multihop_restored", 0)
        hop_restored = self._verify_restoration("route_multihop_hop_restored", 1)
        if not (first_restored and hop_restored):
            return False

        # An invalid entry drops the event but must still answer normally.
        invalid_addr = 3
        try:
            self.write(TARGET_ROUTE, invalid_addr, invalid_addr)
            self.exchange("route_invalid_is_no_input", lane_request(invalid_addr), None)
            # Sticky ingress_fault is on LD3 now and clears on the next good frame.
            time.sleep(hold_fault_s)
        finally:
            self._restore(TARGET_ROUTE, {invalid_addr: route_identity(invalid_addr)})
        return self._verify_restoration("route_invalid_restored", invalid_addr)


def git_head() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def open_serial(port: str, baud: int):
    # Imported here so the offline tests and --help need no pyserial.
    import serial

    return serial.Serial(
        port,
        baud,
        timeout=0.01,
        write_timeout=2.0,
        rtscts=False,
        dsrdtr=False,
        xonxoff=False,
    )


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--target",
        required=True,
        choices=("basys3", "cosim"),
        help="what is on the far end; recorded so co-sim evidence cannot pass as a board run",
    )
    parser.add_argument("--port", required=True, help="explicit serial port; never auto-probed")
    parser.add_argument("--tick-file", type=Path, help="simulator tick counter (cosim only)")
    parser.add_argument(
        "--expect-sw",
        required=True,
        type=lambda text: int(text, 0),
        help="the physical switch pattern, e.g. 0x2A5A; SW14 must be low",
    )
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--weights", type=Path, default=DEFAULT_WEIGHTS)
    parser.add_argument("--thresholds", type=Path, default=DEFAULT_THRESHOLDS)
    parser.add_argument("--leaks", type=Path, default=DEFAULT_LEAKS)
    parser.add_argument("--soak", type=int, default=32, help="extra in-sync exchanges")
    parser.add_argument("--timeout-s", type=float, default=5.0, help="per-exchange deadline")
    parser.add_argument("--quiet-s", type=float, default=0.05, help="idle window ending a reply")
    parser.add_argument(
        "--hold-fault-s",
        type=float,
        default=0.0,
        help="pause with the invalid route's fault latched so LD3 can be read by eye (SW15 high)",
    )
    parser.add_argument("--json", type=Path, help="write the full session evidence here")
    args = parser.parse_args(argv)
    if (args.tick_file is not None) != (args.target == "cosim"):
        parser.error("--tick-file is required for cosim and unavailable on a physical board")
    if not 0 <= args.expect_sw <= 0xFFFF:
        parser.error("--expect-sw must fit in 16 bits")
    if args.expect_sw >> SW_LEARN_BIT & 1:
        parser.error("SW14 enables STDP, which rewrites the weights this checks; set it low")
    if not math.isfinite(args.timeout_s) or args.timeout_s <= 0:
        parser.error("--timeout-s must be positive and finite")
    if not math.isfinite(args.quiet_s) or not 0 <= args.quiet_s < args.timeout_s:
        parser.error("--quiet-s must be nonnegative and smaller than --timeout-s")
    if not math.isfinite(args.hold_fault_s) or args.hold_fault_s < 0:
        parser.error("--hold-fault-s must be nonnegative and finite")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    bank = Bank.load(args.weights, args.thresholds, args.leaks)
    head = git_head()
    weights_digest = q88.content_digest(args.weights)
    try:
        port = open_serial(args.port, args.baud)
    except Exception as exc:  # pyserial missing or the port refused: both are setup errors.
        print(f"FAIL: open port={args.port} baud={args.baud} error={exc}")
        return EXIT_USAGE

    session = Session(
        port, bank, args.expect_sw, timeout_s=args.timeout_s,
        quiet_s=args.quiet_s, tick_file=args.tick_file,
    )
    error = None
    try:
        session.run(soak=args.soak, hold_fault_s=args.hold_fault_s)
    except Exception as exc:  # A dropped port mid-run is a failed session, not a traceback.
        error = str(exc)
    finally:
        port.close()

    failed = [result for result in session.results if not result.passed]
    for result in failed:
        print(f"  {result.name}: " + "; ".join(result.failures), file=sys.stderr)
    passed = not failed and error is None and session.in_sync

    if args.json:
        args.json.write_text(
            json.dumps(
                {
                    "target": args.target,
                    "port": args.port,
                    "baud": args.baud,
                    "expect_sw": f"0x{args.expect_sw:04X}",
                    "silicon_hdl_head": head,
                    "weights_sha256": weights_digest,
                    "finished_utc": datetime.now(timezone.utc).isoformat(),
                    "result": "PASS" if passed else "FAIL",
                    "error": error,
                    "scenarios": [
                        {
                            "name": r.name,
                            "request": r.request,
                            "response": r.response,
                            "failures": r.failures,
                        }
                        for r in session.results
                    ],
                },
                indent=2,
            )
            + "\n"
        )

    summary = (
        f"host E2E target={args.target} port={args.port} baud={args.baud} "
        f"exchanges={len(session.results)} failed={len(failed)} head={head[:12]}"
    )
    if passed:
        print(f"PASS: {summary}")
        return EXIT_PASS
    print(f"FAIL: {summary}" + (f" error={error}" if error else ""))
    return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
