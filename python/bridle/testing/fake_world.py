"""A bench in one process, for the reference-radio driver's tests: two co-processors (the one under
test and the reference radio), their links, and an air between them, on one fake clock.

Nothing here is a model of a real radio. A fake co-processor answers each command at once, keeps
the little state the driver and the checks look at (SFD, frequency, whether it listens, the event
mask), and puts the frames of a `tx` on the air at the times the command names. Time moves only when
the runner waits: `FakeCoproc.read_timed()` and the driver's sleep advance the world, which runs the
events due on the way, in order.
"""

from __future__ import annotations

import heapq
import itertools
import math

from .. import air
from .. import bridle
from .. import conformance
from . import stub_coproc

TX_POWER_STEPS = (8, 7, 6, 5, 4, 3, 2, 0, -4, -8, -12, -16, -20, -40)  # highest first, the nRF52840's
RAMP_US = 40  # from a command to be on the air, or a frame's end to be listening
IMMEDIATE_US = 60  # a tx with no time starts this long after it arrives
U32 = air.U32


class World:
    """The shared clock, the event queue and the air."""

    def __init__(self):
        self.time_s = 0.0
        self._queue: list[tuple[float, int, object]] = []
        self._ids = itertools.count()
        self.ref = FakeCoproc(self, "reference", epoch_us=7_000_000)
        self.dut = FakeCoproc(self, "device", epoch_us=U32 - 5_000)  # its clock wraps early in the run
        self.ref.other, self.dut.other = self.dut, self.ref

    # === Time ===

    @property
    def now_us(self) -> float:
        return self.time_s * 1e6

    def clock(self) -> float:
        return self.time_s

    def schedule(self, at_us: float, action) -> None:
        heapq.heappush(self._queue, (at_us, next(self._ids), action))

    def advance(self, seconds: float, stop=None) -> None:
        """Let `seconds` pass, running the events that fall due in order. With `stop`, a function, return as
        soon as it is true after an event: the time is then that event's, not the end of the wait."""
        target_us = self.now_us + seconds * 1e6
        while self._queue and self._queue[0][0] <= target_us:
            at_us, _, action = heapq.heappop(self._queue)
            self.time_s = max(self.time_s, at_us / 1e6)
            action()
            if stop is not None and stop():
                return
        self.time_s = target_us / 1e6

    def sleep(self, seconds: float) -> None:
        self.advance(seconds)


class FakeCoproc(conformance.Link):
    """A co-processor with an 802.15.4 radio, behind a link the runner reads and writes."""

    settle_s = 0.0
    link_delay_us = 0.0  # how long after the frame ends its `rx_frame` reaches the host (a slow link)

    def __init__(self, world: World, name: str, epoch_us: int, *, dev_build: bool = True):
        self.world, self.name, self.epoch_us, self.dev_build = world, name, epoch_us, dev_build
        self.other: FakeCoproc | None = None
        self.out = b""
        self.deframer = bridle.StreamDeframer()
        self.seq = 0
        self.received: list[tuple[str, dict]] = []  # every command it got
        self.air_log: list[tuple[int, int, bytes, bool]] = []  # what it sent: (freq, start µs, psdu, fcs bad)
        self._boot()

    def _boot(self) -> None:
        self.sfd, self.tx_power, self.freq = 0xA7, 0, bridle.CH20
        self.listening, self.rx_ready_at = False, 0.0
        self.event_mask: set[str] = set()
        self.fcs_xor = 0
        self.busy_until = 0.0
        self.scan_freqs: list[int] = []

    # === Clock ===

    def clock_us(self, world_us: float | None = None) -> int:
        """This co-processor's 32-bit `t_us` at a world time (default now)."""
        return (int(round(self.world.now_us if world_us is None else world_us)) + self.epoch_us) % U32

    def world_us(self, t32: int) -> float:
        """The world time, nearest to now, at which this co-processor's clock reads `t32`."""
        base = t32 - self.epoch_us
        return float(base + round((self.world.now_us - base) / U32) * U32)

    # === Link ===

    def now(self) -> float:
        return self.world.clock()

    def write(self, data: bytes) -> None:
        for _, chunk in self.deframer.feed(data):
            name, seq, fields = bridle.decode_message(bridle.cobs_decode(chunk))
            self.received.append((name, fields))
            self.handle(name, seq, fields)

    def read(self, timeout_s: float) -> bytes:
        if not self.out:
            self.world.advance(timeout_s, stop=lambda: bool(self.out))  # what arrives is read at its own time
        data, self.out = self.out, b""
        return data

    def emit(self, msg: str, fields: dict) -> None:
        self.out += bridle.link_bytes(bridle.frame(bridle.MSG_TYPE[msg], self.seq, bridle.encode_body(msg, fields))[1])
        self.seq = (self.seq + 1) % 256

    # === Commands ===

    def handle(self, msg: str, seq: int, f: dict) -> None:
        if msg == "soft_reset":
            self.emit("ack", {"cmd_seq": seq})
            self._boot()
            self.seq = 0
            self.emit("ready", stub_coproc.sim_ready("soft"))
        elif msg == "hello":
            self.emit("ready", {**stub_coproc.SIM_READY, "cmd_seq": seq})
        elif msg == "set_params":
            self._set_params(seq, f)
        elif msg == "get_stats":
            self.emit("stats", {"cmd_seq": seq, **{n: 0 for n in bridle.STATS_FIELDS},
                                "uptime_ms": int(self.world.now_us / 1000)})
        elif msg == "rx_on":
            self.emit("ack", {"cmd_seq": seq})
            self.freq, self.scan_freqs = f["freq_hz"], []
            self.listening, self.rx_ready_at = True, self.world.now_us + RAMP_US
        elif msg == "rx_scan":  # listens on every listed frequency at once; the dwell and hold are not modelled
            self.emit("ack", {"cmd_seq": seq})
            self.scan_freqs = list(f["freqs_hz"])
            self.listening, self.rx_ready_at = True, self.world.now_us + RAMP_US
        elif msg == "idle":
            self.emit("ack", {"cmd_seq": seq})
            self.listening = False
        elif msg == "tx":
            self._tx(seq, f)

    def _set_params(self, seq: int, f: dict) -> None:
        for param in f["params"]:  # all or nothing: the first TLV it cannot take refuses the command
            known = param["id"] in ("sfd", "tx_power_dbm", "event_mask", "phy_profile") or (
                param["id"] == 0x80 and self.dev_build)
            if not known:
                return self.emit("error", {"cmd_seq": seq, "code": "unsupported",
                                           "detail": param["id"] if isinstance(param["id"], int) else 0})
        applied = []
        for param in f["params"]:
            if param["id"] == "sfd":
                self.sfd = param["value"]
            elif param["id"] == "tx_power_dbm":
                # the nRF52840's steps, rounded down like the radio does
                self.tx_power = max((st for st in TX_POWER_STEPS if st <= param["value"]), default=TX_POWER_STEPS[-1])
                param = {**param, "value": self.tx_power}
            elif param["id"] == "event_mask":
                self.event_mask = {bit for bit, on in param["value"].items() if on}
            elif param["id"] == 0x80 and self.dev_build:
                self.fcs_xor = int.from_bytes(bytes.fromhex(param["raw"]), "little")
            applied.append(param)
        self.emit("params_ack", {"cmd_seq": seq, "radio": f["radio"], "applied": applied})

    def _frames_of(self, f: dict, main_us: float) -> list[tuple[int, bytes]]:
        """(start µs, PSDU without FCS) of every frame a tx puts on the air, strobe frames first."""
        frames = []
        if "strobe" in f:
            st = f["strobe"]
            template = bytearray.fromhex(st["frame_template"])
            for k in range(st["count"]):
                start = round(main_us - st["main_gap_ns"] / 1000 - (st["count"] - 1 - k) * st["period_ns"] / 1000)
                counter = math.floor((main_us - start) * 1000 / st["counter_unit_ns"]) + st["counter_adjust"]
                for i in range(st["counter_width"]):
                    template[st["counter_offset"] + i] = (counter >> (8 * (st["counter_width"] - 1 - i))) & 0xFF
                frames.append((start, bytes(template)))
        frames.append((round(main_us), bytes.fromhex(f["payload"])))
        return frames

    def _refuse_untimely(self, seq: int, f: dict, main_us: float) -> bool:
        """Refuse a `tx` that breaks the `at_time` limits of SPECIFICATION.md §5 (bridle.untimely_tx)."""
        if bridle.untimely_tx(f, main_us - self.world.now_us, RAMP_US):
            self.emit("error", {"cmd_seq": seq, "code": "out_of_range", "detail": bridle.field_index("tx", "t_main_start_us")})
            return True
        return False

    def _tx(self, seq: int, f: dict) -> None:
        w = self.world
        main_us = self.world_us(f["t_main_start_us"]) if "t_main_start_us" in f else w.now_us + IMMEDIATE_US
        if self._refuse_untimely(seq, f, main_us):
            return
        if "strobe" in f and air.strobe_gap_us(f["strobe"]) < max(RAMP_US, stub_coproc.RADIO_154["strobe_min_gap_us"]):
            self.emit("error", {"cmd_seq": seq, "code": "out_of_range", "detail": bridle.field_index("tx", "strobe")})
            return
        frames = self._frames_of(f, main_us)
        self.freq, self.scan_freqs = f["freq_hz"], []  # a `then_rx` listens on the frequency sent on
        self.listening = False
        for k, (start, psdu) in enumerate(frames):
            bad = bool(self.fcs_xor) and k == 0
            self.fcs_xor = 0 if k == 0 else self.fcs_xor  # the param covers the next frame only
            self.air_log.append((f["freq_hz"], start, psdu, bad))
            on_air = air.with_fcs(psdu, bad=bad)
            w.schedule(start, lambda start=start, on_air=on_air: self.other.hear(f["freq_hz"], start, self.sfd, on_air))
        last_start, last_psdu = frames[-1]
        end = air.frame_times(last_start, len(last_psdu))[2]
        sent = len(frames) - 1

        def done() -> None:
            if f.get("then_rx"):
                self.listening, self.rx_ready_at = True, w.now_us + RAMP_US
            self.emit("tx_done", {"cmd_seq": seq, "radio": 0, "t_main_start_us": self.clock_us(last_start),
                                  "t_main_end_us": self.clock_us(end), "strobe_sent": sent, "strobe_late": 0})
        w.schedule(end, done)

    def hear(self, freq_hz: int, start_us: float, sfd: int, on_air: bytes) -> None:
        """A frame starts on the air: report it when this radio listens on its frequency (while it scans, on one of the
        scan's) with its SFD."""
        heard_on = freq_hz in self.scan_freqs if self.scan_freqs else freq_hz == self.freq
        if not (self.listening and start_us >= self.rx_ready_at and heard_on and sfd == self.sfd):
            return
        frame = air.AirFrame(freq_hz, start_us, *air.frame_times(start_us, len(on_air) - air.FCS_BYTES)[1:], sfd, on_air)
        if not frame.fcs_ok and "rx_fcs_bad" not in self.event_mask:
            return
        self.world.schedule(frame.end_us + self.link_delay_us, lambda: self.emit("rx_frame", {
            "radio": 0, "t_sync_us": self.clock_us(frame.sync_us), "freq_hz": freq_hz, "rssi_dbm": -50, "lqi": 0,
            "fcs": "ok" if frame.fcs_ok else "bad", "payload": on_air.hex()}))
