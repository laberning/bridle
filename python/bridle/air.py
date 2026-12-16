"""The world outside the co-processor, as the conformance runner drives it (SPECIFICATION.md §11.1).

Two things live here. `AirDriver` is the reference radio: it puts frames on the air, holds a
carrier on a channel, and reports the frames the co-processor transmitted, with times on its own
clock. `SimSession` is a simulated co-processor run in lockstep: its clock moves only when the
runner says so, and everything it writes to a Bridle link comes back with the simulated time of
its emission. `SimAirDriver` is the AirDriver over a SimSession.

The runner's checks talk to an AirDriver only, so the check that qualifies the simulator is the
same one that qualifies a board with a second board as the reference radio.

Dependency: none beyond bridle.py.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import bridle

# 802.15.4 frame layout at 32 µs per byte (SPECIFICATION.md §12): the frame is on the air from its
# preamble's first bit to its last bit, and its SFD ends 160 µs in.
BYTE_US = 32
SYNC_US = (4 + 1) * BYTE_US
PHR_BYTES = 1
FCS_BYTES = 2
IO_SFD = 0x56
DEFAULT_LEVEL_DBM = -60  # a typical received level; what a driver sends at unless its bench says otherwise
U32 = 1 << 32
# gfsk_raw has no framing of its own (SPECIFICATION.md §4): a frame is a preamble, a sync word and the bytes
# after it, each byte 8 bit times at the radio's bit rate.
GFSK_BITS_PER_BYTE = 8
# SPECIFICATION.md §11 F3: a transmitted preamble is within this many bytes of the one asked for.
GFSK_PREAMBLE_TOLERANCE_BYTES = 1
# The resolution of the co-processor's `t_us` clock, in µs: what two of its timestamps differ by at least.
TIMESTAMP_RESOLUTION_US = 1


def frame_times(start_us: float, psdu_len: int) -> tuple[float, float, float]:
    """(start, SFD end, last bit) of a frame whose PSDU is `psdu_len` bytes without FCS."""
    sync = start_us + SYNC_US
    return start_us, sync, sync + (PHR_BYTES + psdu_len + FCS_BYTES) * BYTE_US


def strobe_gap_us(strobe: dict) -> float:
    """The gap a `tx.strobe` leaves between the end of one strobe frame and the start of the next, in µs: its period
    less the airtime of the frame (SPECIFICATION.md §5, `strobe_min_gap_us`)."""
    return strobe["period_ns"] / 1000 - frame_times(0, len(bytes.fromhex(strobe["frame_template"])))[2]


def gfsk_frame_times(start_us: float, preamble_bytes: int, sync_bytes: int, payload_bytes: int,
                     bitrate_bps: int) -> tuple[float, float, float]:
    """(start, sync word end, last bit) of a `gfsk_raw` frame; with no sync word the second value is
    the end of the preamble and the payload is empty."""
    def byte_us(n: int) -> float:
        return n * GFSK_BITS_PER_BYTE * 1e6 / bitrate_bps
    sync = start_us + byte_us(preamble_bytes + sync_bytes)
    return start_us, sync, sync + byte_us(payload_bytes)


def with_fcs(psdu: bytes, bad: bool = False) -> bytes:
    """`psdu` and its CRC-16/KERMIT FCS, low byte first; `bad` corrupts the FCS."""
    fcs = bridle.crc16_kermit(psdu) ^ (0xFFFF if bad else 0)
    return psdu + bytes([fcs & 0xFF, fcs >> 8])


@dataclass(frozen=True)
class AirFrame:
    """A frame the co-processor transmitted, as the reference radio saw it (times on its clock, µs)."""
    freq_hz: int
    start_us: float
    sync_us: float
    end_us: float
    sfd: int
    psdu: bytes  # as on air, FCS included

    @property
    def phr(self) -> int:
        """What the PHR announces: the PSDU length with the FCS."""
        return len(self.psdu)

    @property
    def payload(self) -> bytes:
        """The PSDU without its FCS."""
        return self.psdu[:-FCS_BYTES]

    @property
    def fcs_ok(self) -> bool:
        return len(self.psdu) >= FCS_BYTES and with_fcs(self.payload) == self.psdu


@dataclass(frozen=True)
class GfskAirFrame:
    """A `gfsk_raw` frame the co-processor transmitted, as the reference radio saw it (times on its
    clock, µs). `sync_us` is the end of the sync word; an empty `sync` is a preamble only."""
    freq_hz: int
    start_us: float
    sync_us: float
    end_us: float
    bitrate_bps: int
    preamble_bytes: int
    sync: bytes
    payload: bytes

    @property
    def measured_preamble_bytes(self) -> float:
        """The preamble as the frame's own times show it: from its start to the end of the sync word,
        less the sync word, in bytes at its bit rate (a receiver can only time the frame, not read the
        count the transmitter was asked for; SPECIFICATION.md §11 F3 allows ±1 byte)."""
        return (self.sync_us - self.start_us) * self.bitrate_bps / (GFSK_BITS_PER_BYTE * 1e6) - len(self.sync)

    def preamble_within(self, requested_bytes: int, tolerance_bytes: int = GFSK_PREAMBLE_TOLERANCE_BYTES) -> bool:
        """Whether the measured preamble is within @p tolerance_bytes of @p requested_bytes, allowing for the
        1 µs resolution of the times it is measured from."""
        resolution_bytes = self.bitrate_bps / (GFSK_BITS_PER_BYTE * 1e6)
        return abs(self.measured_preamble_bytes - requested_bytes) <= tolerance_bytes + resolution_bytes


# A port does not report when its clear-channel check sampled the channel, and its `t_main_start_us` is not held to the
# air (SPECIFICATION.md §3.2), so no driver of a carrier with gaps can place the check in a gap or on a frame (ADR 0009).
CARRIER_POSITION_UNKNOWN = ("(the runner cannot tell whether its clear-channel check fell in a gap between the carrier's "
                            "frames or on a frame)")


class AirDriver:
    """A reference radio. Times are µs on the driver's own clock; `to_air_us` maps a co-processor
    `t_us` onto it, since the two clocks are not synchronized (SPECIFICATION.md §5)."""

    lockstep = False  # True when time moves only through sleep_us (a simulator)
    # How far ahead of now_us() a frame, or a co-processor command with `t_main_start_us`, has to be placed
    # for the driver to meet it: a real reference radio is a second co-processor behind a link whose
    # latency is milliseconds. A check that places something in the future adds it to its lead.
    min_lead_us = 0
    # How often a check that needs a continuous carrier tries: a driver whose train has gaps asks for more.
    carrier_attempts = 1
    # Whether the carrier is made of frames a receiver detects (an SFD, a preamble): a check that needs a reception in
    # progress on the carrier judges it only then. An external transmitter may hold an unmodulated carrier.
    carrier_is_receivable = True
    # Whether the reference radio sends `gfsk_raw` frames, and whether it receives them. A check that needs a `gfsk_raw`
    # frame from the reference radio or its reception of the port's transmissions asks here, never by trying: a radio
    # with an 802.15.4 PHY only refuses a `gfsk_raw` frame by its own error, which says nothing of the bench.
    sends_gfsk = True
    hears_gfsk = True
    # The level of a frame a check does not give one: the level the co-processor hears it at, in dBm.
    default_level_dbm = DEFAULT_LEVEL_DBM
    # How many dB the energy of the last carrier exceeds the level asked for: a reference radio's power steps
    # can be far apart, and a carrier is never weaker than asked, so it may be stronger by up to a step.
    power_overshoot_db = 0
    # What a check allows on top of a few-µs bound when the reference radio's link has latency the
    # runner cannot see: a transmission is timed on the host, so its start is only known that well.
    latency_slack_us = 0

    def now_us(self) -> float:
        raise NotImplementedError

    def sleep_us(self, us: float) -> None:
        """Let `us` pass; everything the co-processor does meanwhile reaches its links."""
        raise NotImplementedError

    def soonest_us(self, level_dbm: int | None = None, sfd: int = IO_SFD, fcs_bad: bool = False) -> float:
        """The earliest start a check can ask of a frame or train, on the driver's clock, for a frame at
        `level_dbm` (None: `default_level_dbm`) with `sfd`, and a bad FCS if `fcs_bad`: now plus `min_lead_us`.
        A check that places something in the future starts from this and never from `now_us()`: a driver
        whose radio needs steps before a frame (its power, its SFD) does them first, so that the lead covers
        only the frame's own command."""
        return self.now_us() + self.min_lead_us

    def send(self, freq_hz: int, psdu: bytes, *, at_us: float | None = None, fcs_bad: bool = False,
             sfd: int = IO_SFD, level_dbm: int | None = None) -> tuple[float, float, float]:
        """Send an 802.15.4 frame (`psdu` without FCS, which the radio appends) starting at `at_us`,
        or now, at `level_dbm` (None: `default_level_dbm`). Returns its (start, SFD end, last bit)."""
        raise NotImplementedError

    def send_gfsk(self, freq_hz: int, *, preamble_bytes: int, sync: bytes, payload: bytes, bitrate_bps: int,
                  at_us: float | None = None, level_dbm: int | None = None) -> tuple[float, float, float]:
        """Send a `gfsk_raw` frame starting at `at_us`, or now: `preamble_bytes` of preamble, the `sync`
        word (empty: a preamble only) and `payload`, at `bitrate_bps`. Returns its (start, sync word
        end, last bit)."""
        raise NotImplementedError

    def carrier(self, freq_hz: int, level_dbm: int, duration_us: float) -> float:
        """Hold energy at `level_dbm` on `freq_hz` for `duration_us` from now, as a continuous
        frame train does. Returns when the carrier ends, on the driver's clock: a reference radio cannot
        receive until then."""
        raise NotImplementedError

    def carrier_position(self, device_t_us: int, start_us: float, end_us: float) -> str:
        """Where a transmission that started at the co-processor's `t_us` (a `tx_done`'s `t_main_start_us`) lies on
        the carrier last held, as a phrase that continues "the port transmitted" in a result. The carrier was asked
        for from `start_us` to `end_us` on the driver's clock. Only a driver whose carrier has no gaps can say more
        than that it cannot tell (ADR 0009)."""
        return CARRIER_POSITION_UNKNOWN

    def transmissions(self, since_us: float = 0.0) -> list[AirFrame]:
        """Every frame the co-processor started at or after `since_us`, oldest first."""
        raise NotImplementedError

    def gfsk_transmissions(self, since_us: float = 0.0) -> list[GfskAirFrame]:
        """Every `gfsk_raw` frame the co-processor started at or after `since_us`, oldest first."""
        raise NotImplementedError

    def send_series(self, freq_hz: int, psdus: list[bytes], *, spacing_us: float, at_us: float,
                    main_gap_us: float | None = None, level_dbm: int | None = None
                    ) -> list[tuple[float, float, float]]:
        """Send `psdus` as a train: frame k starts at `at_us + k * spacing_us`, except the last, the
        main frame, which starts `main_gap_us` (default `spacing_us`) after the one before it. This is
        the shape of a strobe (SPECIFICATION.md §5), so a driver whose reference radio cannot place frames
        that close one by one can send it as one. A train that spaced the frames closer than the
        driver can place needs the payloads before the last to be a counter that falls by one per
        frame, in a window of one or two bytes, and nothing else varying. Returns every frame's
        (start, SFD end, last bit)."""
        gap = spacing_us if main_gap_us is None else main_gap_us
        times = []
        for k, psdu in enumerate(psdus):
            start = at_us + (k * spacing_us if k < len(psdus) - 1 else (k - 1) * spacing_us + gap)
            times.append(self.send(freq_hz, psdu, at_us=start, level_dbm=level_dbm))
        return times

    def sync(self, peer, radio: int, freq_hz: int) -> None:
        """Called after the co-processor booted and listens on `freq_hz` (through `peer`, the first
        link): a driver whose clock is not the co-processor's ties the two together here. A
        simulator's clock is the co-processor's, so the default does nothing."""

    def to_air_us(self, device_t_us: int) -> float:
        """The co-processor's 32-bit `t_us` on this driver's clock (the nearest matching instant)."""
        raise NotImplementedError

    def to_device_us(self, air_us: float) -> int:
        """An instant of this driver's clock as the co-processor's 32-bit `t_us`: what goes into a
        command's `t_main_start_us` to have it happen at `air_us`."""
        raise NotImplementedError

    def pulse_reset(self) -> None:
        """Pulse the co-processor's reset line."""
        raise NotImplementedError


def _unhex(text: str) -> bytes:
    """Bytes of a hex field of `air_log`, where `-` stands for none."""
    return b"" if text == "-" else bytes.fromhex(text)


class SimError(Exception):
    """The simulator refused a control command, or died."""


class SimSession:
    """A simulated co-processor process driven over the control channel (SPECIFICATION.md §11.1).

    Everything is lockstep: the simulator's time stands still between commands. Bridle bytes to the
    co-processor go to its stdin (link 0) and to `--link2-fd-in` (link 1); what it writes to a link
    comes back in `frame` lines, stamped with the simulated time, and waits in `frames(link)`.
    """

    LINKS = 2

    def __init__(self, argv: list[str]):
        control_r, self._control_w = os.pipe()  # runner -> simulator
        self._reply_r, reply_w = os.pipe()      # simulator -> runner
        link2_r, self._link2_w = os.pipe()      # runner -> simulator, link 1
        self.proc = subprocess.Popen(
            argv + ["--control-fd-in", str(control_r), "--control-fd-out", str(reply_w),
                    "--link2-fd-in", str(link2_r)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, bufsize=0, pass_fds=(control_r, reply_w, link2_r))
        for fd in (control_r, reply_w, link2_r):
            os.close(fd)
        self._replies = os.fdopen(self._reply_r, "r", encoding="utf-8", newline="\n")
        self._queues: list[list[tuple[int, bytes, int]]] = [[] for _ in range(self.LINKS)]
        self._now_us = 0

    # === Control channel ===

    def request(self, line: str) -> list[str]:
        """Send one control command and return its data lines; raises SimError on `error ...`."""
        os.write(self._control_w, (line + "\n").encode("ascii"))
        data = []
        while True:
            reply = self._replies.readline()
            if not reply:
                raise SimError(f"the simulator ended while answering {line!r}")
            reply = reply.rstrip("\n")
            if reply == "ok":
                return data
            if reply.startswith("error"):
                raise SimError(f"{line!r}: {reply}")
            data.append(reply)

    def _take_frames(self, lines: list[str]) -> None:
        for line in lines:
            kind, *rest = line.split()
            if kind == "frame":
                link, t_us, hex_text, lead = int(rest[0]), int(rest[1]), rest[2], int(rest[3])
                self._queues[link].append((t_us, bytes.fromhex(hex_text), lead))
            elif kind == "now":
                self._now_us = int(rest[0])

    def now_us(self) -> int:
        self._take_frames(self.request("now"))
        return self._now_us

    def advance(self, us: int, stop: bool = False) -> None:
        """Run the simulation `us` µs (at least 1), or until the first frame is written on a link when
        `stop`. Frames written meanwhile wait in frames()."""
        self._take_frames(self.request(f"advance {max(int(us), 1)}{' stop' if stop else ''}"))

    def advance_to(self, t_us: float) -> None:
        """Run the simulation until absolute time `t_us`, if that lies ahead."""
        ahead = int(round(t_us)) - self.now_us()
        if ahead > 0:
            self.advance(ahead)

    def pending(self, link: int) -> bool:
        """True when frames written on `link` wait to be taken."""
        return bool(self._queues[link])

    def frames(self, link: int) -> list[tuple[int, bytes, int]]:
        """The (µs, decoded message, leading delimiters) frames written on `link` since the last call, oldest first.
        The last is the number of 0x00 bytes the co-processor wrote in front of the message, the previous frame's own
        delimiter not counted (SPECIFICATION.md §11.1)."""
        out, self._queues[link] = self._queues[link], []
        return out

    def reset(self) -> None:
        self._take_frames(self.request("reset"))

    def hold(self, link: int, on: bool, capacity: int = 0) -> None:
        """The host stops (`on`, with an outbound buffer of `capacity` bytes) or resumes draining."""
        self._take_frames(self.request(f"hold {link} on {capacity}" if on else f"hold {link} off"))

    def link_close(self, link: int) -> None:
        """The host closes the port of `link` (the simulated DTR goes low); raises SimError on a link without one."""
        self._take_frames(self.request(f"link_close {link}"))

    def link_open(self, link: int) -> None:
        """The host opens the port of `link` again (DTR high)."""
        self._take_frames(self.request(f"link_open {link}"))

    def air(self, frame: dict) -> None:
        self.request("air " + json.dumps(frame, separators=(",", ":")))

    def air_log(self) -> list[AirFrame]:
        """The 802.15.4 frames the co-processor has transmitted (`tx` lines of `air_log`)."""
        out = []
        for line in self.request("air_log"):
            kind, *fields = line.split()
            if kind == "tx":
                freq, start, sync, end, sfd, psdu = fields
                out.append(AirFrame(int(freq), int(start), int(sync), int(end), int(sfd), bytes.fromhex(psdu)))
        return out

    def gfsk_air_log(self) -> list[GfskAirFrame]:
        """The `gfsk_raw` frames the co-processor has transmitted (`txg` lines of `air_log`)."""
        out = []
        for line in self.request("air_log"):
            kind, *fields = line.split()
            if kind == "txg":
                freq, start, sync, end, bitrate, preamble, sync_hex, payload_hex = fields
                out.append(GfskAirFrame(int(freq), int(start), int(sync), int(end), int(bitrate), int(preamble),
                                        _unhex(sync_hex), _unhex(payload_hex)))
        return out

    # === Bridle bytes to the co-processor ===

    def write(self, link: int, data: bytes) -> None:
        os.write(self.proc.stdin.fileno() if link == 0 else self._link2_w, data)

    def close(self) -> None:
        for fd in (self._control_w, self._link2_w):
            os.close(fd)
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self._replies.close()


class SimAirDriver(AirDriver):
    """The reference radio of a simulated co-processor: frames go onto its simulated air."""

    lockstep = True

    def __init__(self, session: SimSession):
        self.session = session

    def now_us(self) -> float:
        return float(self.session.now_us())

    def sleep_us(self, us: float) -> None:
        if round(us) >= 1:
            self.session.advance(round(us))

    def send(self, freq_hz, psdu, *, at_us=None, fcs_bad=False, sfd=IO_SFD, level_dbm=None):
        level_dbm = self.default_level_dbm if level_dbm is None else level_dbm
        start, sync, end = frame_times(self.now_us() if at_us is None else at_us, len(psdu))
        self.session.air({"freq_hz": freq_hz, "t_us": int(round(start)), "psdu_hex": psdu.hex(),
                          "fcs": "bad" if fcs_bad else "good", "sfd": sfd, "level_dbm": level_dbm})
        return start, sync, end

    def send_gfsk(self, freq_hz, *, preamble_bytes, sync, payload, bitrate_bps, at_us=None, level_dbm=None):
        level_dbm = self.default_level_dbm if level_dbm is None else level_dbm
        start = self.now_us() if at_us is None else at_us
        times = gfsk_frame_times(start, preamble_bytes, len(sync), len(payload), bitrate_bps)
        frame = {"freq_hz": freq_hz, "t_us": int(round(start)), "preamble_bytes": preamble_bytes,
                 "bitrate_bps": bitrate_bps, "level_dbm": level_dbm}
        if sync:
            frame["sync_hex"] = sync.hex()
        if payload:
            frame["payload_hex"] = payload.hex()
        self.session.air(frame)
        return times

    def carrier(self, freq_hz, level_dbm, duration_us):
        # Back-to-back maximum-length frames leave no gap, so the energy is continuous.
        start, longest = self.now_us(), 125
        while start < self.now_us() + duration_us:
            _, _, end = self.send(freq_hz, bytes(longest), at_us=start, level_dbm=level_dbm)
            start = end
        return start

    def carrier_position(self, device_t_us, start_us, end_us):
        # The simulated carrier is frames back to back (see carrier()), and the simulated clocks are one clock.
        at = self.to_air_us(device_t_us)
        if at < start_us:
            return f"before the carrier ({start_us - at:.0f} µs ahead of it)"
        if at > end_us:
            return f"after the carrier ({at - end_us:.0f} µs after its end)"
        return "into the carrier, which has no gaps"

    def transmissions(self, since_us=0.0):
        return [f for f in self.session.air_log() if f.start_us >= since_us]

    def gfsk_transmissions(self, since_us=0.0):
        return [f for f in self.session.gfsk_air_log() if f.start_us >= since_us]

    def to_air_us(self, device_t_us):
        now = self.now_us()
        return float(device_t_us + round((now - device_t_us) / U32) * U32)

    def to_device_us(self, air_us):
        return int(round(air_us)) % U32  # the simulated clock is the co-processor's, extended to 64 bits

    def pulse_reset(self):
        self.session.reset()
