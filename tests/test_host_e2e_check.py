# SPDX-License-Identifier: MIT OR Apache-2.0
"""Offline gate for ``scripts/host_e2e_check.py`` (#54).

The checker's whole value is that it can *fail*. ``FakeSoc`` here is a host-side
model of the frame behaviour, and each ``Broken*`` subclass reintroduces one
specific fault; the session must fail on every one of them. The one that matters
most is ``SilentZerosPeer``: a 36-byte all-zero reply, which is exactly what the
crate's own smoke accepts and what "any serial device" could produce.

These run without pyserial or a port. The same checker runs against the real RTL
in ``scripts/cosim_host_e2e.sh``; this file is why a false PASS there would be
noticed.
"""

from __future__ import annotations

import json
import struct
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import host_e2e_check as check  # noqa: E402
import q88  # noqa: E402

GOLDEN_DIR = REPO_ROOT / "spikenaut-core-sv" / "mem" / "golden"

SWITCHES = 0xAA5A
NEURONS = check.NUM_NEURONS


def shipped_bank() -> check.Bank:
    return check.Bank.load(check.DEFAULT_WEIGHTS, check.DEFAULT_THRESHOLDS, check.DEFAULT_LEAKS)


class FakeSoc:
    """Model of the SoC's externally visible frame behaviour."""

    timeout = 0.01

    def __init__(self, sw: int = SWITCHES) -> None:
        self.bank = shipped_bank()
        self.routes = [check.ROUTE_VALID | check.ROUTE_TERMINAL | i for i in range(NEURONS)]
        self.sw = sw
        self.rx = bytearray()
        self.tx = bytearray()
        self.closed = False

    # --- the pyserial surface the session uses ---
    def write(self, data: bytes) -> int:
        self.rx += data
        self._consume()
        return len(data)

    def read(self, size: int) -> bytes:
        out = bytes(self.tx[:size])
        del self.tx[:size]
        return out

    def flush(self) -> None:
        pass

    def reset_input_buffer(self) -> None:
        self.tx.clear()

    def close(self) -> None:
        self.closed = True

    # --- model ---
    def _consume(self) -> None:
        while self.rx:
            sync = self.rx[0]
            if sync == check.STIMULUS_SYNC and len(self.rx) >= check.REQUEST_BYTES:
                words = struct.unpack(f">{NEURONS}H", bytes(self.rx[1 : check.REQUEST_BYTES]))
                del self.rx[: check.REQUEST_BYTES]
                self.tx += self.respond(words)
            elif sync == check.READ_SYNC and len(self.rx) >= 5:
                frame = bytes(self.rx[:5])
                del self.rx[:5]
                bank = {check.TARGET_WEIGHT: self.bank.weights,
                        check.TARGET_THRESHOLD: self.bank.thresholds}[frame[1]]
                count = int.from_bytes(frame[3:], "big")
                if count:
                    self.tx += frame + b"".join(
                        struct.pack(">h", bank[(frame[2] + i) % 256]) for i in range(count)
                    )
            elif sync == check.WRITE_SYNC and len(self.rx) >= 5:
                frame = bytes(self.rx[:5])
                del self.rx[:5]
                self.apply_write(frame[1], frame[2], struct.unpack(">H", frame[3:5])[0])
            else:
                return

    def apply_write(self, target: int, addr: int, data: int) -> None:
        if target == check.TARGET_WEIGHT:
            self.bank.weights[addr] = q88.hex_to_raw(f"{data:04X}")
        elif target == check.TARGET_THRESHOLD:
            self.bank.thresholds[addr] = q88.hex_to_raw(f"{data:04X}")
        elif target == check.TARGET_ROUTE:
            self.routes[addr] = data

    def resolve(self, source: int) -> int | None:
        addr = source
        for _ in range(4):
            entry = self.routes[addr]
            if not entry & check.ROUTE_VALID:
                return None
            addr = entry & 0xF
            if entry & check.ROUTE_TERMINAL:
                return addr
        return None

    def select_column(self, words) -> tuple[int | None, ...] | None:
        return tuple(self.resolve(i) for i, word in enumerate(words) if word) or None

    def respond(self, words) -> bytes:
        potentials, spike_word = self.bank.expect(self.select_column(words))
        return self.encode(potentials, spike_word)

    def encode(self, potentials, spike_word: int) -> bytes:
        return struct.pack(
            f">{NEURONS}h2H", *potentials, spike_word, self.sw
        )


class SilentZerosPeer(FakeSoc):
    """Any serial device that answers 36 zero bytes: what the crate's smoke accepts."""

    def respond(self, words) -> bytes:
        return bytes(check.RESPONSE_BYTES)


class Extra37thByte(FakeSoc):
    def respond(self, words) -> bytes:
        return super().respond(words) + b"\x00"


class ShortFrame(FakeSoc):
    def respond(self, words) -> bytes:
        return super().respond(words)[:-1]


class NeverAnswers(FakeSoc):
    def respond(self, words) -> bytes:
        return b""


class ByteSwappedWords(FakeSoc):
    def encode(self, potentials, spike_word: int) -> bytes:
        return struct.pack(f"<{NEURONS}h", *potentials) + struct.pack(">2H", spike_word, self.sw)


class ReversedLanes(FakeSoc):
    def encode(self, potentials, spike_word: int) -> bytes:
        return super().encode(list(reversed(potentials)), spike_word)


class MirroredSpikeBits(FakeSoc):
    def encode(self, potentials, spike_word: int) -> bytes:
        return super().encode(potentials, int(f"{spike_word:016b}"[::-1], 2))


class HighestLaneWins(FakeSoc):
    def select_column(self, words) -> int | None:
        lane = next((i for i in reversed(range(NEURONS)) if words[i]), None)
        return None if lane is None else self.resolve(lane)


class SyncByteResyncs(FakeSoc):
    """Treats a 0xAA payload word as if it were not data."""

    def respond(self, words) -> bytes:
        if 0xAAA5 in words:
            return self.encode([0] * NEURONS, 0)
        return super().respond(words)


class WeightWritesIgnored(FakeSoc):
    def apply_write(self, target: int, addr: int, data: int) -> None:
        if target != check.TARGET_WEIGHT:
            super().apply_write(target, addr, data)


class ThresholdWritesIgnored(FakeSoc):
    def apply_write(self, target: int, addr: int, data: int) -> None:
        if target != check.TARGET_THRESHOLD:
            super().apply_write(target, addr, data)


class RoutesIgnored(FakeSoc):
    def resolve(self, source: int) -> int | None:
        return source


class InvalidRouteStaysSilent(FakeSoc):
    """A route fault must still answer; the fixed frame contract has no error reply."""

    def respond(self, words) -> bytes:
        lane = next((i for i, word in enumerate(words) if word), None)
        if lane is not None and self.resolve(lane) is None:
            return b""
        return super().respond(words)


class LeakyMembrane(FakeSoc):
    """Potentials one LSB off on one neuron: the smallest possible value error."""

    def encode(self, potentials, spike_word: int) -> bytes:
        return super().encode([potentials[0] + 1, *potentials[1:]], spike_word)


class PortDropsMidRun(FakeSoc):
    def __init__(self) -> None:
        super().__init__()
        self.writes = 0

    def write(self, data: bytes) -> int:
        self.writes += 1
        if self.writes > 5:
            raise OSError("device disconnected")
        return super().write(data)


def session_for(port, *, sw: int = SWITCHES, timeout_s: float = 0.02) -> check.Session:
    return check.Session(port, shipped_bank(), sw, timeout_s=timeout_s, quiet_s=0.0)


@pytest.fixture(autouse=True)
def no_settle_wait(monkeypatch):
    # The fake has no membranes to wait for; the wait itself has its own test.
    monkeypatch.setattr(check.time, "sleep", lambda seconds: None)


def run_session(port, **kwargs) -> check.Session:
    session = session_for(port, **kwargs)
    session.run(soak=4, hold_fault_s=0.0)
    return session


def test_correct_soc_passes_every_scenario():
    session = run_session(FakeSoc())
    assert session.in_sync
    assert [r.name for r in session.results if r.failures] == []
    names = {r.name for r in session.results}
    assert {f"lane_{i}" for i in range(NEURONS)} <= names
    assert {
        "no_input_baseline",
        "sync_valued_payload",
        "multi_lane_drain",
        "weight_write_applies",
        "threshold_write_applies",
        "route_multihop",
        "route_invalid_is_no_input",
    } <= names


@pytest.mark.parametrize(
    "soc_type, failing_scenario",
    [
        (SilentZerosPeer, "no_input_baseline"),
        (Extra37thByte, "no_input_baseline"),
        (ShortFrame, "no_input_baseline"),
        (NeverAnswers, "no_input_baseline"),
        (ByteSwappedWords, "lane_0"),
        (ReversedLanes, "lane_0"),
        (MirroredSpikeBits, "lane_1"),
        (HighestLaneWins, "multi_lane_drain"),
        (SyncByteResyncs, "sync_valued_payload"),
        (WeightWritesIgnored, "weight_write_applies"),
        (ThresholdWritesIgnored, "threshold_write_applies"),
        (RoutesIgnored, "route_multihop"),
        (InvalidRouteStaysSilent, "route_invalid_is_no_input"),
        (LeakyMembrane, "lane_0"),
    ],
)
def test_each_fault_fails_the_session_where_expected(soc_type, failing_scenario):
    session = run_session(soc_type())
    assert failing_scenario in {r.name for r in session.results if r.failures}


@pytest.mark.parametrize("soc_type", [Extra37thByte, ShortFrame, NeverAnswers])
def test_a_length_fault_stops_the_session_instead_of_cascading(soc_type):
    session = run_session(soc_type())
    assert not session.in_sync
    assert len(session.results) == 1


def test_wrong_switch_pattern_fails_on_every_exchange():
    session = run_session(FakeSoc(sw=0x1234))
    assert all(r.failures for r in session.results)



@pytest.mark.parametrize("soc", [FakeSoc(sw=0x1234), NeverAnswers(), LeakyMembrane()])
def test_failed_read_only_probe_sends_no_configuration_writes(soc, monkeypatch):
    def unexpected_write(*args):
        pytest.fail("configuration write after unsuccessful read-only probe")

    monkeypatch.setattr(soc, "apply_write", unexpected_write)
    assert any(not r.passed for r in run_session(soc).results)


def test_streaming_peer_stops_after_first_extra_byte():
    class StreamingPeer:
        timeout = 0.01

        def read(self, size):
            return bytes(size)

    session = session_for(StreamingPeer())
    raw, quiet = session._read_until_quiet()
    assert len(raw) == check.RESPONSE_BYTES + 1
    assert not quiet


@pytest.mark.parametrize("quiet_s, expected", [(0.001, True), (0.01, False)])
def test_blocking_read_respects_deadline_and_quiet_window(monkeypatch, quiet_s, expected):
    class ClockedPeer:
        timeout = 0.01
        now = 0.0
        waits = []

        def read(self, size):
            self.waits.append(self.timeout)
            self.now += self.timeout
            return bytes(check.RESPONSE_BYTES) if len(self.waits) == 1 else b""

    peer = ClockedPeer()
    monkeypatch.setattr(check.time, "monotonic", lambda: peer.now)
    session = session_for(peer, timeout_s=0.018)
    session.quiet_s = quiet_s
    raw, quiet = session._read_until_quiet()
    assert len(raw) == check.RESPONSE_BYTES
    assert quiet is expected
    assert peer.waits == pytest.approx([0.01, min(quiet_s, 0.008)])
    assert peer.timeout == 0.01



def test_buffered_frame_does_not_wait_for_byte_37(monkeypatch):
    class BufferedPeer(FakeSoc):
        now = 0.0

        def read(self, size):
            chunk = super().read(size)
            if len(chunk) < size:
                self.now += self.timeout
            return chunk

    peer = BufferedPeer()
    peer.tx.extend(bytes(check.RESPONSE_BYTES))
    monkeypatch.setattr(check.time, "monotonic", lambda: peer.now)
    session = session_for(peer, timeout_s=0.008)
    session.quiet_s = 0.001
    assert session._read_until_quiet() == (bytes(check.RESPONSE_BYTES), True)
    assert peer.now == pytest.approx(0.001)


def test_sw14_high_on_the_wire_is_called_out():
    # Reachable even with a valid --expect-sw: the operator flips SW14 mid-run.
    session = run_session(FakeSoc(sw=SWITCHES | 1 << check.SW_LEARN_BIT))
    assert any("STDP" in failure for r in session.results for failure in r.failures)



def test_hidden_threshold_mismatch_is_rejected_before_threshold_write():
    soc = FakeSoc()
    session = session_for(soc)
    neuron, _, _ = session._threshold_probe()
    previous = soc.bank.thresholds[neuron]
    # Both thresholds are above every weight, so the UART spike probe cannot tell them apart.
    session.bank.thresholds[neuron] = 32767
    soc.bank.thresholds[neuron] = 32766
    assert max(soc.bank.weights[neuron * NEURONS:(neuron + 1) * NEURONS]) < 32766
    with pytest.raises(RuntimeError, match="RAM target 1"):
        session.run(soak=0, hold_fault_s=0.0)
    assert soc.bank.thresholds[neuron] == 32766 != previous


@pytest.mark.parametrize("peer", [FakeSoc, WeightWritesIgnored])
def test_custom_bank_uses_observable_legal_probes(peer):
    soc = peer()
    session = session_for(soc)
    for bank in (soc.bank, session.bank):
        bank.weights[0] = 0
        bank.weights[5] = 0x0040
    neuron, column, word = session._threshold_probe()
    assert column != 0
    assert 0 < word <= 0x7FFF
    original = session.bank.expect(column)
    old = session.bank.thresholds[neuron]
    session.bank.thresholds[neuron] = word
    assert session.bank.expect(column)[1] != original[1]
    session.bank.thresholds[neuron] = old
    session.run(soak=0, hold_fault_s=0.0)
    failed = [result.name for result in session.results if not result.passed]
    assert failed == ([] if peer is FakeSoc else ["weight_write_applies"])
    assert soc.bank.weights[5] == 0x0040




@pytest.mark.parametrize("alias", [1, 4])
def test_identical_route_columns_reject_hidden_nonidentity_before_writes(monkeypatch, alias):
    soc = FakeSoc()
    session = session_for(soc)
    for bank in (soc.bank, session.bank):
        for row in range(NEURONS):
            bank.weights[row * NEURONS + alias] = bank.weights[row * NEURONS]
    soc.routes[0] = check.route_identity(alias)
    writes = []
    original_write = soc.apply_write

    def record_write(*args):
        writes.append(args)
        original_write(*args)

    monkeypatch.setattr(soc, "apply_write", record_write)
    with pytest.raises(ValueError, match="distinct reply for column 0"):
        session.run(soak=0, hold_fault_s=0.0)
    assert writes == []
    assert soc.routes[0] == check.route_identity(alias)


@pytest.mark.parametrize(
    "addr, word, scenario",
    [
        (0, check.ROUTE_VALID | 1, "route_multihop"),
        (1, check.ROUTE_VALID | 2, "route_multihop"),
        (0, check.route_identity(0), "route_multihop_restored"),
        (1, check.route_identity(1), "route_multihop_hop_restored"),
    ],
)
def test_dropped_route_write_cannot_pass_without_soak(addr, word, scenario):
    class DropsRouteWrite(FakeSoc):
        def apply_write(self, target, address, data):
            if (target, address, data) != (check.TARGET_ROUTE, addr, word):
                super().apply_write(target, address, data)

    session = session_for(DropsRouteWrite())
    session.run(soak=0, hold_fault_s=0.0)
    assert scenario in {r.name for r in session.results if r.failures}



def test_discarded_weight_restore_blocks_subsequent_configuration_writes():
    class DropsWeightRestore(FakeSoc):
        def __init__(self):
            super().__init__()
            self.config_writes = []

        def apply_write(self, target, addr, data):
            self.config_writes.append((target, addr, data))
            if (target, addr, data) != (check.TARGET_WEIGHT, 5, 0):
                super().apply_write(target, addr, data)

    peer = DropsWeightRestore()
    session = run_session(peer)
    assert session.in_sync
    assert session.results[-1].name == "weight_write_restored"
    assert any("restoration unverified" in f for f in session.results[-1].failures)
    assert peer.bank.weights[5] == 0x0040
    assert peer.config_writes == [(check.TARGET_WEIGHT, 5, 0x0040), (check.TARGET_WEIGHT, 5, 0)]


@pytest.mark.parametrize("failure", ["zero", "disconnect", "timeout", "short"])
def test_route_restore_continues_only_when_no_bytes_were_sent(failure):
    class FailsFirstRestore(FakeSoc):
        restore_addresses = []

        def write(self, data):
            if data[:2] == bytes((check.WRITE_SYNC, check.TARGET_ROUTE)):
                addr = data[2]
                if data == check.encode_write(check.TARGET_ROUTE, addr, check.route_identity(addr)):
                    self.restore_addresses.append(addr)
                    if addr == 0:
                        if failure == "zero":
                            return 0  # Explicit outcome, not pySerial's timed-write path.
                        if failure in ("timeout", "short"):
                            super().write(data[:2])  # The peer saw a frame prefix.
                            if failure == "short":
                                return 2
                            raise pytest.importorskip("serial").SerialTimeoutException("write timed out")
                        raise OSError("device disconnected")
            return super().write(data)

    peer = FailsFirstRestore()
    with pytest.raises(RuntimeError, match="restore failed for RAM target 3, addresses 0"):
        session_for(peer).run(soak=0, hold_fault_s=0)
    recoverable = failure == "zero"
    assert peer.restore_addresses == ([2, 0, 1, 2] if recoverable else [2, 0])
    assert peer.routes[1] == (check.route_identity(1) if recoverable else check.ROUTE_VALID | 2)



@pytest.mark.parametrize("operation", ["read", "timeout", "disconnect"])
def test_receive_error_only_blocks_restore_if_link_may_be_lost(operation):
    import errno

    class ReceiveError(FakeSoc):
        armed = False
        faulted = False

        def __setattr__(self, name, value):
            if name == "timeout" and self.armed and not self.faulted and operation == "timeout":
                self.faulted = True
                raise InterruptedError(errno.EINTR, "timeout setter interrupted")
            super().__setattr__(name, value)

        def respond(self, words):
            self.armed = self.bank.weights[5] == 0x0040
            return super().respond(words)

        def read(self, size):
            if self.armed and not self.faulted and operation != "timeout":
                self.faulted = True
                if operation == "disconnect":
                    raise OSError(errno.EIO, "device disconnected")
                raise BlockingIOError(errno.EAGAIN, "receive would block")
            return super().read(size)

    soc = ReceiveError()
    session = session_for(soc)
    session.quiet_s = 0.001
    expected = RuntimeError if operation == "disconnect" else OSError
    with pytest.raises(expected, match="unavailable" if operation == "disconnect" else "interrupt|block"):
        session.run(soak=0, hold_fault_s=0)
    assert soc.faulted
    assert soc.bank.weights[5] == (0x0040 if operation == "disconnect" else 0)


def test_drain_error_during_restore_reports_address_and_stops_cleanup():
    import errno

    termios = pytest.importorskip("termios")

    class DrainError(FakeSoc):
        fail_drain = False

        def apply_write(self, target, addr, data):
            if (target, addr, data) == (check.TARGET_ROUTE, 0, check.route_identity(0)):
                self.fail_drain = True
            else:
                super().apply_write(target, addr, data)

        def flush(self):
            if self.fail_drain:
                raise termios.error(errno.EIO, "tcdrain failed")

    soc = DrainError()
    with pytest.raises(RuntimeError, match=r"addresses 0: .*tcdrain failed.*1 .*not attempted"):
        session_for(soc).run(soak=0, hold_fault_s=0)
    assert soc.routes[1] == check.ROUTE_VALID | 2


def test_session_restores_everything_it_wrote():
    soc = FakeSoc()
    pristine = FakeSoc()
    run_session(soc)
    assert soc.bank.weights == pristine.bank.weights
    assert soc.bank.thresholds == pristine.bank.thresholds
    assert soc.routes == pristine.routes


def test_writes_are_restored_even_when_a_scenario_raises(monkeypatch):
    soc = FakeSoc()
    session = session_for(soc)
    pristine_routes = list(soc.routes)
    original = session.exchange

    def explode_on_multihop(name, *args, **kwargs):
        if name == "route_multihop":
            raise OSError("boom")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(session, "exchange", explode_on_multihop)
    with pytest.raises(OSError):
        session.run(soak=0, hold_fault_s=0.0)
    assert soc.routes == pristine_routes


def test_stale_bytes_are_not_mistaken_for_the_next_reply():
    soc = FakeSoc()
    soc.tx += b"\xEE" * 7
    session = run_session(soc)
    assert [r.name for r in session.results if r.failures] == []


def test_settle_runs_before_every_exchange(monkeypatch):
    events = []

    class TracedPeer(FakeSoc):
        def write(self, data):
            if data[0] == check.STIMULUS_SYNC:
                events.append("stimulus")
            return super().write(data)

    monkeypatch.setattr(check.time, "sleep", lambda seconds: events.append("settle") if seconds else None)
    session = session_for(TracedPeer())
    session.run(soak=0, hold_fault_s=0)
    assert events == ["settle", "stimulus"] * len(session.results)



def test_low_leak_cosim_waits_for_simulated_ticks(tmp_path, monkeypatch):
    # Model a simulator advancing at one fiftieth the board's tick rate.
    clock_us = 0
    tick_file = tmp_path / "ticks"
    tick_file.write_text("0\n")

    def sleep(seconds):
        nonlocal clock_us
        clock_us += round(seconds * 1_000_000)
        tick_file.write_text(f"{clock_us // 50_000}\n")

    class SlowSoc(FakeSoc):
        membrane = 0
        last_tick = 0

        def respond(self, words):
            tick = clock_us // 50_000
            column = self.select_column(words)[0]
            current = max(0, self.membrane - (tick - self.last_tick))
            weight = self.bank.weights[column]
            potentials, spikes = self.bank.expect(column)
            potentials[0] = max(0, current - 1) + weight
            self.membrane = potentials[0]
            self.last_tick = tick
            return self.encode(potentials, spikes)

    peer = SlowSoc()
    session = session_for(peer, timeout_s=0.2)
    for bank in (peer.bank, session.bank):
        bank.leaks[:] = [1] * NEURONS
        bank.weights[:] = [8, 2] + [0] * (NEURONS ** 2 - 2)
    session.tick_file = tick_file
    monkeypatch.setattr(check.time, "sleep", sleep)
    monkeypatch.setattr(check.time, "monotonic", lambda: clock_us / 1_000_000)
    session.exchange("drive", check.lane_request(0), 0)
    session.exchange("probe", check.lane_request(1), 1)
    assert [result.failures for result in session.results] == [[], []]


def test_stalled_cosim_refuses_to_send_stimulus(tmp_path, monkeypatch):
    ticks = tmp_path / "ticks"
    ticks.write_text("5\n")
    peer = FakeSoc()
    session = session_for(peer)
    session.tick_file = ticks
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(check.time, "sleep", sleep)
    monkeypatch.setattr(check.time, "monotonic", lambda: now)
    with pytest.raises(TimeoutError, match="no tick progress"):
        session.exchange("blocked", check.lane_request(0), 0)
    assert peer.rx == peer.tx == b""
    assert session.results == []


def test_settle_covers_the_slowest_return_to_rest():
    bank = shipped_bank()
    ticks_to_rest = NEURONS * max(abs(w) for w in bank.weights) / min(bank.leaks)
    assert bank.settle_s() > ticks_to_rest * check.TICK_S


@pytest.mark.parametrize("field", ["leaks", "thresholds"])
@pytest.mark.parametrize("bad_word", [0, -1])
def test_bank_that_breaks_the_at_rest_premise_is_refused(tmp_path, field, bad_word):
    bank = shipped_bank()
    getattr(bank, field)[3] = bad_word
    for name in ("weights", "thresholds", "leaks"):
        q88.write_mem(tmp_path / f"{name}.mem", getattr(bank, name))
    with pytest.raises(ValueError, match="positive"):
        check.Bank.load(
            tmp_path / "weights.mem", tmp_path / "thresholds.mem", tmp_path / "leaks.mem"
        )


@pytest.mark.parametrize(
    "field, count", [("weights", 255), ("thresholds", 15), ("leaks", 17)]
)
def test_bank_with_the_wrong_geometry_is_refused(tmp_path, field, count):
    bank = shipped_bank()
    words = getattr(bank, field)
    setattr(bank, field, (words * 2)[:count])
    for name in ("weights", "thresholds", "leaks"):
        q88.write_mem(tmp_path / f"{name}.mem", getattr(bank, name))
    with pytest.raises(ValueError, match="expected"):
        check.Bank.load(
            tmp_path / "weights.mem", tmp_path / "thresholds.mem", tmp_path / "leaks.mem"
        )


def test_expect_matches_hand_worked_bank_words():
    bank = shipped_bank()
    potentials, spike_word = bank.expect(0)
    assert potentials[0] == 0x0134  # below threshold 0x019A
    assert potentials[6] == -256  # Dale-I 0xFF00
    assert spike_word == 0
    assert bank.expect(1)[1] == 0x0100  # neuron 8 fires on column 1
    assert bank.expect(2)[1] == 0x000A  # neurons 1 and 3 on column 2
    assert bank.expect(None) == ([0] * NEURONS, 0)
    assert bank.expect((2, 4))[0][0] == 0x00C0


def test_codec_agrees_with_the_golden_frame_vectors():
    """Ties this checker to the wire contract tb_SocFrameGolden pins on the RTL."""
    count = q88.read_words(GOLDEN_DIR / "frame_golden_count.mem")[0]
    host_tx = bytes(q88.read_bytes(GOLDEN_DIR / "frame_golden_host_tx.mem"))
    soc_rx = bytes(q88.read_bytes(GOLDEN_DIR / "frame_golden_soc_rx.mem"))
    stimuli = q88.read_words(GOLDEN_DIR / "frame_golden_stimuli.mem")
    potentials = q88.read_mem(GOLDEN_DIR / "frame_golden_potentials.mem")
    spikes = q88.read_words(GOLDEN_DIR / "frame_golden_spikes.mem")
    aux = q88.read_words(GOLDEN_DIR / "frame_golden_aux.mem")

    for case in range(count):
        request = check.encode_request(stimuli[case * NEURONS : (case + 1) * NEURONS])
        start = case * check.REQUEST_BYTES
        assert request == host_tx[start : start + check.REQUEST_BYTES]

        start = case * check.RESPONSE_BYTES
        response = check.decode_response(soc_rx[start : start + check.RESPONSE_BYTES])
        assert list(response.potentials) == potentials[case * NEURONS : (case + 1) * NEURONS]
        assert response.spike_word == spikes[case]
        assert response.aux == aux[case]


def test_encode_helpers_guard_their_shapes():
    assert len(check.encode_request([0] * NEURONS)) == check.REQUEST_BYTES
    with pytest.raises(ValueError):
        check.encode_request([0] * (NEURONS - 1))
    assert check.encode_write(check.TARGET_WEIGHT, 5, -1) == bytes([0xA5, 0, 5, 0xFF, 0xFF])
    with pytest.raises(ValueError):
        check.decode_response(bytes(check.RESPONSE_BYTES - 1))
    assert check.lane_request(3)[3] == 0x0100


# --- main(): argument handling, exit codes, evidence ---


BASE_ARGS = ["--target", "cosim", "--port", "fake", "--expect-sw", hex(SWITCHES), "--tick-file", "fake-ticks"]
FAST_ARGS = ["--timeout-s", "0.02", "--quiet-s", "0", "--soak", "1"]


def use_port(monkeypatch, port) -> None:
    monkeypatch.setattr(check, "open_serial", lambda name, baud: port)
    monkeypatch.setattr(check.Session, "_settle", lambda self: None)


def test_main_passes_and_records_evidence(monkeypatch, tmp_path, capsys):
    soc = FakeSoc()
    use_port(monkeypatch, soc)
    evidence = tmp_path / "evidence.json"
    assert check.main(BASE_ARGS + FAST_ARGS + ["--json", str(evidence)]) == check.EXIT_PASS
    assert capsys.readouterr().out.startswith("PASS: host E2E target=cosim port=fake")
    assert soc.closed

    record = json.loads(evidence.read_text())
    assert record["target"] == "cosim"
    assert record["result"] == "PASS"
    assert record["expect_sw"] == "0xAA5A"
    assert record["weights_sha256"] == q88.content_digest(check.DEFAULT_WEIGHTS)
    assert all(not s["failures"] for s in record["scenarios"])
    first = record["scenarios"][0]
    assert first["name"] == "no_input_baseline"
    assert len(bytes.fromhex(first["response"])) == check.RESPONSE_BYTES


def test_main_fails_a_peer_the_crate_smoke_would_accept(monkeypatch, tmp_path, capsys):
    use_port(monkeypatch, SilentZerosPeer())
    evidence = tmp_path / "evidence.json"
    assert check.main(BASE_ARGS + FAST_ARGS + ["--json", str(evidence)]) == check.EXIT_FAIL
    assert capsys.readouterr().out.startswith("FAIL:")
    assert json.loads(evidence.read_text())["result"] == "FAIL"


def test_main_reports_a_dropped_port_as_a_failed_session(monkeypatch, capsys):
    soc = PortDropsMidRun()
    use_port(monkeypatch, soc)
    assert check.main(BASE_ARGS + FAST_ARGS) == check.EXIT_FAIL
    assert "device disconnected" in capsys.readouterr().out
    assert soc.closed



def test_main_reports_runtime_state_after_failed_restore(monkeypatch, tmp_path, capsys):
    class DropsOnRestore(FakeSoc):
        def apply_write(self, target, addr, data):
            if (target, addr, data) == (check.TARGET_WEIGHT, 5, 0):
                raise OSError("device disconnected")
            super().apply_write(target, addr, data)

    soc = DropsOnRestore()
    use_port(monkeypatch, soc)
    evidence = tmp_path / "evidence.json"
    assert check.main(BASE_ARGS + FAST_ARGS + ["--json", str(evidence)]) == check.EXIT_FAIL
    assert soc.bank.weights[5] == 0x0040
    message = "restore failed for RAM target 0, addresses 5: device disconnected"
    assert message in capsys.readouterr().out
    assert message in json.loads(evidence.read_text())["error"]


def test_main_reports_an_unopenable_port_as_a_setup_error(monkeypatch, capsys):
    def refuse(name, baud):
        raise OSError("no such device")

    monkeypatch.setattr(check, "open_serial", refuse)
    assert check.main(BASE_ARGS + FAST_ARGS) == check.EXIT_USAGE
    assert "no such device" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [
        ["--port", "p", "--expect-sw", "0x1"],  # --target is required
        ["--target", "lab", "--port", "p", "--expect-sw", "0x1"],
        ["--target", "basys3", "--expect-sw", "0x1"],  # never auto-probes
        ["--target", "basys3", "--port", "p"],  # the liveness proof is mandatory
        ["--target", "basys3", "--port", "p", "--expect-sw", "0x10000"],
        ["--target", "basys3", "--port", "p", "--expect-sw", "0x4000"],  # SW14 high
    ],
)
def test_unusable_arguments_are_rejected(argv):
    with pytest.raises(SystemExit) as excinfo:
        check.parse_args(argv)
    assert excinfo.value.code == check.EXIT_USAGE



@pytest.mark.parametrize("value", ["nan", "inf", "0"])
def test_timeout_must_be_positive_and_finite(value):
    with pytest.raises(SystemExit) as excinfo:
        check.parse_args(BASE_ARGS + ["--timeout-s", value])
    assert excinfo.value.code == check.EXIT_USAGE


def test_real_port_open_uses_pyserial_without_flow_control(monkeypatch):
    opened = {}

    class FakeSerialModule:
        @staticmethod
        def Serial(port, baud, **kwargs):
            opened.update(port=port, baud=baud, **kwargs)
            return "handle"

    monkeypatch.setitem(sys.modules, "serial", FakeSerialModule)
    assert check.open_serial("COM7", 115200) == "handle"
    assert opened["port"] == "COM7" and opened["baud"] == 115200
    assert not (opened["rtscts"] or opened["dsrdtr"] or opened["xonxoff"])


def test_git_head_falls_back_when_git_is_unavailable(monkeypatch):
    def no_git(*args, **kwargs):
        raise OSError("git not found")

    monkeypatch.setattr(check.subprocess, "run", no_git)
    assert check.git_head() == "unknown"


def test_read_gives_up_at_the_deadline_on_a_partial_frame():
    soc = FakeSoc()
    soc.tx += b"\x01\x02\x03"
    session = session_for(soc, timeout_s=0.01)
    started = time.monotonic()
    assert session._read_until_quiet() == (b"\x01\x02\x03", False)
    assert time.monotonic() - started < 1.0
