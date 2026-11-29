"""Traces rendered from scenarios.yaml: the spec's own behaviour examples as a host would log them.

Every scenario lists what the host sends and what the co-processor emits, but only the fields a
rule depends on. `render()` fills in the rest so each message encodes: a boot `ready` from a
reference co-processor, the replies to the setup commands, times from the scenario's air frames,
and neutral values (RSSI, LQI, counters) where nothing is specified. The result is a trace in the
SPECIFICATION.md §12.1 format that a conforming co-processor could have produced, so the session linter
must pass every one. It is a second view of the scenarios, not a second copy: nothing here is
hand-written per scenario.
"""

from __future__ import annotations

import struct

import yaml

from bridle import bridle

SCENARIOS_PATH = bridle.KSY_PATH.parent / "scenarios.yaml"
OQPSK_US_PER_BYTE = 32
OQPSK_OVERHEAD_BYTES = 5 + 1 + 2  # SHR + PHR + FCS
# The co-processor the traces come from: the reference descriptors of vector `ready_dual_band`.
_READY = next(v for v in bridle.POSITIVE if v[0] == "ready_dual_band")[4]
# Values a scenario leaves open and no rule depends on.
_NEUTRAL_RX = {"rssi_dbm": -60, "lqi": 0}
_NEUTRAL_ERROR_DETAIL = 0
_NEUTRAL_RSSI_DBM = -95  # a quiet channel: a scenario expects an `rssi` reply, not its level


def scenarios() -> list[dict]:
    return yaml.safe_load(SCENARIOS_PATH.read_text())["scenarios"]


class _Trace:
    def __init__(self):
        self.lines: list[str] = []
        self.event_seq = 0

    def host(self, t_us: int, msg: str, seq: int, fields: dict) -> None:
        self._line(">", t_us, msg, seq, fields)

    def event(self, t_us: int, msg: str, fields: dict) -> None:
        self._line("<", t_us, msg, self.event_seq, fields)
        self.event_seq = (self.event_seq + 1) % 256

    def boot(self, t_us: int, fields: dict | None = None) -> None:
        """The unsolicited `ready` after a boot, which restarts the message counter at 0."""
        self.event_seq = 0
        self.event(t_us, "ready", {**_READY, **(fields or {}), "cmd_seq": 0})

    def _line(self, direction: str, t_us: int, msg: str, seq: int, fields: dict) -> None:
        decoded, _ = bridle.frame(bridle.MSG_TYPE[msg], seq, bridle.encode_body(msg, fields))
        hex_text = decoded.hex()
        parts = [hex_text[i:i + 256] for i in range(0, len(hex_text), 256)]
        ms = max(t_us, 0) // 1000
        if len(parts) == 1:
            self.lines.append(f"[bridle] {direction} {ms} {hex_text}")
        else:
            self.lines += [f"[bridle] {direction} {ms} {k}/{len(parts)} {p}" for k, p in enumerate(parts, start=1)]


def _air_payload(air: dict) -> str:
    if "psdu_hex" in air:
        psdu = bytes.fromhex(air["psdu_hex"])
        return (psdu + struct.pack("<H", bridle.crc16_kermit(psdu))).hex()
    return air.get("payload_hex", "")


def _fill_rx(expect: dict, air_frames: list[dict], consumed: set) -> dict:
    """An expected rx's missing fields, from the air frame it reports: the one with its payload, or
    the next unreported frame on its frequency."""
    fields = expect["fields"]
    for i, (t_us, air) in enumerate(air_frames):
        if i in consumed or air["freq_hz"] != fields["freq_hz"]:
            continue
        if "payload" in fields and _air_payload(air) != fields["payload"]:
            continue
        consumed.add(i)
        return {"t_sync_us": air.get("sync_us", t_us), "payload": _air_payload(air), **_NEUTRAL_RX, **fields}
    raise ValueError(f"no air frame for expected rx {fields}")



def render(scenario: dict) -> str:
    """The trace a conforming co-processor could have produced for `scenario`."""
    trace = _Trace()
    steps = scenario["steps"]
    if not any("reset" in st for st in steps):
        trace.boot(0)  # a scenario without a reset starts on a booted co-processor
    for seq, command in enumerate(scenario["setup"], start=200):
        trace.host(0, command["msg_type"], seq, command["fields"])
        (reply,) = bridle.command_replies()[command["msg_type"]]
        if reply == "params_ack":
            trace.event(0, "params_ack", {"cmd_seq": seq, "radio": command["fields"]["radio"],
                                          "applied": command["fields"]["params"]})
        elif reply == "ack":
            trace.event(0, "ack", {"cmd_seq": seq})
    air_frames = [(st["t_us"], st["air"]) for st in steps if "air" in st]
    commands = {st["host"]["seq"]: (st["t_us"], st["host"]) for st in steps if "host" in st}
    consumed: set = set()
    timeline = []  # (time, order, action): host commands at their time, events at their deadline
    for order, st in enumerate(steps):
        if "host" in st:
            timeline.append((st["t_us"], order, ("host", st["host"])))
        elif "expect" in st:
            timeline.append((st["t_us"], order, ("expect", st)))
    main_frames = {st["expect_air"].get("psdu_hex"): st["t_us"] for st in steps if "expect_air" in st and "t_us" in st}
    for t_us, _, (kind, item) in sorted(timeline, key=lambda x: (x[0], x[1])):
        if kind == "host":
            trace.host(t_us, item["msg_type"], item["seq"], item["fields"])
            continue
        expect = item["expect"]
        if expect["msg_type"] == "ready" and expect["fields"].get("cmd_seq") == 0:
            trace.boot(t_us, expect["fields"])  # the scenario's `reset` step shows as this event
            continue
        for _ in range(expect.get("count", {"min": 1})["min"]):
            trace.event(t_us, expect["msg_type"],
                        _event_fields(expect, item, commands, air_frames, consumed, main_frames))
    return "\n".join(trace.lines) + "\n"


def _event_fields(expect: dict, step: dict, commands: dict, air_frames: list, consumed: set,
                  main_frames: dict) -> dict:
    msg, fields, deadline = expect["msg_type"], dict(expect["fields"]), step["t_us"]
    if msg == "rx_frame":
        return _fill_rx(expect, air_frames, consumed)
    if msg == "ready":
        return {**_READY, **fields}
    if msg == "tx_done":
        t_cmd, tx = commands[fields["cmd_seq"]]
        payload = len(bytes.fromhex(tx["fields"]["payload"]))
        strobe = tx["fields"].get("strobe")
        # The main frame starts where the scenario's expect_air puts it, else right after the
        # command, or after its strobe (SPECIFICATION.md §5).
        start = main_frames.get(tx["fields"]["payload"], t_cmd + (
            ((strobe["count"] - 1) * strobe["period_ns"] + strobe["main_gap_ns"]) // 1000 if strobe else 0))
        return {"radio": tx["fields"]["radio"], "t_main_start_us": start,
                "t_main_end_us": start + OQPSK_US_PER_BYTE * (payload + OQPSK_OVERHEAD_BYTES),
                "strobe_sent": strobe["count"] if strobe else 0, "strobe_late": 0, **fields}
    if msg in ("rx_start", "rx_abort"):
        return {"t_us": step.get("not_before_us", deadline), **fields}
    if msg == "stats":
        return {name: 0 for name in bridle.STATS_FIELDS} | fields
    if msg == "error":
        return {"detail": _NEUTRAL_ERROR_DETAIL, **fields}
    if msg == "rssi":
        return {"rssi_dbm": _NEUTRAL_RSSI_DBM, **fields}
    return fields
