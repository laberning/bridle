#!/usr/bin/env python3
"""Reference codec for the Bridle protocol (multi-radio, multi-profile).

Encodes messages from field dictionaries (the same field names as ``bridle.ksy``) and decodes
them back, frames them (CRC-16/KERMIT + COBS + 0x00 delimiter) and deframes them. Used to generate
``vectors.yaml`` (the committed source) and ``vectors.json`` (a copy for tools
without a YAML parser), and by the session tools and the conformance runner; a port may also use it
as a known-good peer.

Usage:
    bridle gen-vectors [OUT]   write vectors.yaml (default: the one next to the .ksy, the repository root in a checkout)
    bridle gen-json OUT        write the same vectors as JSON
    bridle gen-docs            rewrite the generated tables in SPECIFICATION.md from the .ksy and conformance.yaml
    bridle gen-cpp-protocol OUT
                                  write the C++ enum header (cpp_gen.py)
    bridle gen-cpp-vectors OUT
                                  write the C++ vector-table header from vectors.yaml
    bridle gen-cpp-scenarios OUT
                                  write the co-processor side of the 802.15.4 scenarios of
                                       scenarios.yaml as a C++ table
    bridle decode HEX          deframe a captured UART byte stream (hex, delimiters
                                       included) and print each message's type, seq and body

Dependency: PyYAML.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import sys
from pathlib import Path

import yaml

from ._data import CHECKOUT_ROOT, data_path

MAX_DECODED = 255  # msg_type + seq + body + crc

# === Enumerations: read from bridle.ksy, never written here ===
#
# The .ksy is the only place an enum value, a bit position or a code table's text is written.
# This module derives its tables from it at import, `gen-docs` renders the specification tables from it,
# and check_spec.py fails if either is hand-edited (see SPECIFICATION.md "Single source of truth").

KSY_PATH = data_path("bridle.ksy")
KSY = yaml.safe_load(KSY_PATH.read_text())
PROTO_VERSION = str(KSY["meta"]["-protocol-version"])
PROTO_MAJOR, PROTO_MINOR = (int(part) for part in PROTO_VERSION.split("."))


def version_accepted(host: tuple[int, int], coproc: tuple[int, int]) -> bool:
    """True when a host speaking protocol `host` ("major", "minor") accepts a co-processor that reports `coproc`
    in its `ready` (SPECIFICATION.md §10.2). While the major version is 0 both numbers must be equal; from 1 on the
    majors must be equal and any minor, older or newer, is accepted. Pure: the versions are passed in, so the
    1.x rule is testable before a 1.0 exists."""
    if host[0] != coproc[0]:
        return False
    return host[1] == coproc[1] if host[0] == 0 else True


def loader_accepted(coproc: tuple[int, int]) -> bool:
    """True when a host that knows loader mode accepts the co-processor that reports `coproc` in its `ready`: a loader
    (`proto_major` 255, SPECIFICATION.md §3.3), whatever its revision. A host that does not know loader mode reads the same
    bytes as an unknown protocol version and refuses them (§10.3)."""
    return coproc[0] == LOADER_PROTO_MAJOR and coproc[1] >= LOADER_REVISION


def coproc_supports(coproc: tuple[int, int], since: tuple[int, int]) -> bool:
    """True when a co-processor reporting `coproc` defines what was added in `since` (a `-since` of the .ksy,
    SPECIFICATION.md §10.2): the same major and a minor that is not older. A host asks this before it sends a param or a
    message that has a `-since`."""
    return coproc[0] == since[0] and coproc[1] >= since[1]


def _enum_entries(name: str) -> dict[int, dict]:
    """{value: {"id": ..., "doc": ..., "-key": ...}} for one .ksy enum, short and long form alike."""
    return {int(k): (v if isinstance(v, dict) else {"id": v}) for k, v in KSY["enums"][name].items()}


def _enum(name: str) -> dict[str, int]:
    return {e["id"]: k for k, e in _enum_entries(name).items()}


RETIRED_BIT_PREFIX = "retired_"  # a one-bit field of this name keeps the position of a retired capability bit


def is_reserved(field_id: str) -> bool:
    """A flags-type field that is not a named bit: `reserved`, or the placeholder of a retired bit."""
    return field_id == "reserved" or field_id.startswith(RETIRED_BIT_PREFIX)


def _bit_fields(type_name: str) -> list[dict]:
    """The one-bit fields of a .ksy flags type, in bit order (bit 0 first). A retired bit keeps its position as a
    `retired_<n>` placeholder, so a bit number is an index into this list and is never given to another capability."""
    fields = KSY["types"][type_name]["seq"]
    assert all(f["type"] == "b1" for f in fields if f["id"] != "reserved"), type_name
    return [f for f in fields if f["id"] != "reserved"]


MSG_TYPE = _enum("msg_type")
PARAM_ID = _enum("param_id")
INFO_ID = _enum("info_id")
PHY_PROFILE = _enum("phy_profile")
PULSE_SHAPE = _enum("pulse_shape")
RX_STAGE = _enum("rx_stage")
FCS_STATE = _enum("fcs_state")
CHIP = _enum("chip")
RX_ABORT_REASON = _enum("rx_abort_reason")
ERROR_CODE = _enum("error_code")
RESET_CAUSE = _enum("reset_cause")
LOG_LEVEL = _enum("log_level")
DEVICE_CAPS_BITS = [f["id"] for f in _bit_fields("device_caps")]
RADIO_CAPS_BITS = [f["id"] for f in _bit_fields("radio_caps")]
PROFILE_BITS = [f["id"] for f in _bit_fields("phy_profiles")]
EVENT_MASK_BITS = [f["id"] for f in _bit_fields("event_mask")]
STATS_FIELDS = [f["id"] for f in KSY["types"]["stats"]["seq"] if f["id"] != "cmd_seq"]
DEVICE_SCOPE = 0xFF  # set_params radio value for device-scope params (event_mask)

# === Message directions and field indices: derived from the .ksy ===

RANGES = {kind: (int(lo), int(hi)) for kind, (lo, hi) in KSY["meta"]["-ranges"].items()}  # SPECIFICATION.md §2.2
REPLY_FIRST, EVENT_FIRST = RANGES["reply"][0], RANGES["event"][0]
LOADER_BLOCK = tuple(int(v) for v in KSY["meta"]["-loader"]["block"])  # SPECIFICATION.md §3.3: the command types of loader mode
LOADER_PROTO_MAJOR = int(KSY["meta"]["-loader"]["proto_major"])  # the `proto_major` a loader reports in its `ready`
LOADER_MAX_REPLY_MS = tuple(int(v) for v in KSY["meta"]["-loader"]["max_reply_ms"])  # the limits a loader's `max_reply_ms` may state
LOADER_REVISION = 1  # the `proto_minor` a loader of this specification reports: the revision of the loader protocol
_RETIRED = KSY["meta"].get("-retired", {})
RETIRED_MSG_TYPES = {int(v) for v in _RETIRED.get("msg_type", [])}
RETIRED_PARAM_IDS = {int(v) for v in _RETIRED.get("param_id", [])}
RETIRED_RADIO_CAP_BITS = {int(v) for v in _RETIRED.get("radio_cap", [])}


def _in_range(kind: str, msg_type: int) -> bool:
    lo, hi = RANGES[kind]
    return lo <= msg_type <= hi


def is_command(msg_type: int) -> bool:
    return _in_range("command", msg_type)


def is_reply(msg_type: int) -> bool:
    return _in_range("reply", msg_type)


def is_event(msg_type: int) -> bool:
    return _in_range("event", msg_type)


def answered_by(msg_type: int) -> str:
    """Who answers a defined command other than with `unknown_type`: "application", "loader" or "both" (the `-answered-by`
    key of the .ksy; `application` when it has none)."""
    return _enum_entries("msg_type")[msg_type].get("-answered-by", "application")


def is_known_command(msg_type: int) -> bool:
    """A defined, non-retired command of an application: what decides `unknown_type` there. A command only a loader
    answers is unknown to an application (SPECIFICATION.md §3.3)."""
    return (is_command(msg_type) and msg_type in MSG_TYPE.values() and msg_type not in RETIRED_MSG_TYPES
            and answered_by(msg_type) != "loader")


def is_loader_command(msg_type: int) -> bool:
    """A command a loader answers: `hello` and the update messages; everything else is `unknown_type` there."""
    return is_command(msg_type) and msg_type in MSG_TYPE.values() and answered_by(msg_type) in ("loader", "both")


def body_types() -> dict[str, str]:
    """{msg_type name: the .ksy type of its body}."""
    body = next(f for f in KSY["seq"] if f["id"] == "body")
    return {k.split("::")[1]: v for k, v in body["type"]["cases"].items()}


def field_index(msg: str, field: str) -> int:
    """The `out_of_range` detail of a command field (SPECIFICATION.md §2.2): its 0-based position in the
    command's `seq`, counting every entry (bit-fields and `reserved` included, a nested type or a
    `repeat` field as one entry, conditional fields at their place)."""
    seq = KSY["types"][body_types()[msg]]["seq"]
    return next(i for i, f in enumerate(seq) if f["id"] == field)


# === Timing limits of a `tx` (SPECIFICATION.md §5, "Parameter limits") ===

AT_TIME_MIN_US = 1_000  # an `at_time` main frame starts at least this long after its command arrives
AT_TIME_MAX_US = 1_100_000  # and at most this long; also the longest strobe, `count · period_ns`


def untimely_tx(f: dict, main_after_arrival_us: float, ramp_us: float) -> bool:
    """Whether the `at_time` limits refuse a `tx` with `t_main_start_us` (`out_of_range` naming `t_main_start_us`): its main
    frame starts `main_after_arrival_us` after the command arrives, outside AT_TIME_MIN_US to AT_TIME_MAX_US; its
    strobe is longer than AT_TIME_MAX_US (`count · period_ns`); or its first strobe frame starts less than the
    radio's ramp-up (`ramp_us`) after the command arrives. A `tx` without `t_main_start_us` is never refused here."""
    if "t_main_start_us" not in f:
        return False
    if not AT_TIME_MIN_US <= main_after_arrival_us <= AT_TIME_MAX_US:
        return True
    strobe = f.get("strobe")
    if strobe is None:
        return False
    first_after_arrival_ns = (main_after_arrival_us * 1000 - strobe["main_gap_ns"]
                              - (strobe["count"] - 1) * strobe["period_ns"])
    return strobe["count"] * strobe["period_ns"] > AT_TIME_MAX_US * 1000 or first_after_arrival_ns < ramp_us * 1000


# === Framing ===

def crc16_kermit(data: bytes) -> int:
    """CRC-16/KERMIT: poly 0x1021 reflected (0x8408), init 0, no xorout (= io CRC = 802.15.4 FCS)."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc


def cobs_encode(data: bytes) -> bytes:
    out = bytearray()
    block = bytearray()
    for byte in data:
        if byte == 0:
            out.append(len(block) + 1)
            out += block
            block.clear()
        else:
            block.append(byte)
            if len(block) == 254:
                out.append(255)
                out += block
                block.clear()
    out.append(len(block) + 1)
    out += block
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        code = data[i]
        if code == 0:
            raise ValueError("zero byte inside COBS frame")
        i += 1
        block = data[i:i + code - 1]
        if len(block) != code - 1:
            raise ValueError("truncated COBS block")
        if 0 in block:
            raise ValueError("zero byte inside COBS frame")
        out += block
        i += code - 1
        if code != 255 and i < len(data):
            out.append(0)
    return bytes(out)


def frame(msg_type: int, seq: int, body: bytes) -> tuple[bytes, bytes]:
    """Return (decoded message incl. CRC, encoded bytes on the wire incl. the trailing 0x00 delimiter). The delimiter
    that starts a frame is added by link_bytes(), where a sender writes it."""
    head = bytes([msg_type, seq]) + body
    decoded = head + struct.pack("<H", crc16_kermit(head))
    if len(decoded) > MAX_DECODED:
        raise ValueError(f"message is {len(decoded)} bytes, max {MAX_DECODED}")
    return decoded, cobs_encode(decoded) + b"\x00"


def deframe(wire: bytes) -> tuple[int, int, bytes]:
    """Inverse of frame(); wire excludes the 0x00 delimiter. Raises ValueError on any error."""
    return parse_message(cobs_decode(wire))


DELIMITER = b"\x00"


def link_bytes(wire: bytes) -> bytes:
    """What a sender puts on the link for one frame: the 0x00 that starts it (SPECIFICATION.md §2.2), then `wire` as
    frame() returns it. A noise byte that arrives before the frame then ends at this delimiter, as one dropped frame,
    and the frame itself is read from a boundary."""
    return DELIMITER + wire


class StreamDeframer:
    """Splits a received byte stream at its 0x00 delimiters (SPECIFICATION.md §2.2). One rule for every Python reader:
    an empty frame, two delimiters in a row, is no frame, and nothing counts it.

    feed() returns each complete non-empty frame as (zeros, chunk): `chunk` the COBS bytes without delimiter, `zeros`
    the 0x00 bytes that stood immediately before it, the previous frame's own delimiter included. The conformance
    check of the leading delimiter reads `zeros`; every other reader ignores it. State carries over between calls,
    so a frame or a run of delimiters may be split across reads."""

    def __init__(self) -> None:
        self.rest = b""   # the bytes of a frame whose delimiter has not arrived
        self.zeros = 0    # 0x00 bytes seen since the last byte that was not one

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        *chunks, self.rest = (self.rest + data).split(DELIMITER)
        frames = []
        for chunk in chunks:
            if chunk:
                frames.append((self.zeros, chunk))
                self.zeros = 1  # the delimiter that ended it
            else:
                self.zeros += 1
        return frames


def parse_message(decoded: bytes) -> tuple[int, int, bytes]:
    """(msg_type, seq, body) of a decoded message (msg_type · seq · body · crc), checked for length
    and CRC. Raises ValueError on either."""
    if len(decoded) < 4 or len(decoded) > MAX_DECODED:
        raise ValueError("bad length")
    head, crc = decoded[:-2], struct.unpack("<H", decoded[-2:])[0]
    if crc16_kermit(head) != crc:
        raise ValueError("bad crc")
    return head[0], head[1], head[2:]


# === Firmware images (SPECIFICATION.md §3.3): the header of a file, and the body of `fw_begin` ===

def _contents(type_name: str) -> bytes:
    """The fixed bytes (`contents`) of a .ksy type's first field."""
    return bytes(KSY["types"][type_name]["seq"][0]["contents"])


IMAGE_MAGIC = _contents("image_header")
IMAGE_HEADER_VERSION = 1
IMAGE_STRING_BYTES = 32  # `board` and `fw_version` of the header: ASCII, padded with 0 to this length (the info TLVs' bound)
IMAGE_SIGNATURE_BYTES = 64  # the reserved field: sent as 0 (ADR 0019)
_IMAGE_FIXED = struct.Struct("<BBBI32s")  # header_version, app_proto_major, app_proto_minor, body_bytes, sha256
IMAGE_HEADER_BYTES = len(IMAGE_MAGIC) + _IMAGE_FIXED.size + 2 * IMAGE_STRING_BYTES + IMAGE_SIGNATURE_BYTES
FW_DATA_MAX_BYTES = 240  # the most bytes one `fw_data` carries (SPECIFICATION.md §3.3)


def _padded_ascii(text: str) -> bytes:
    raw = text.encode("ascii")
    if len(raw) > IMAGE_STRING_BYTES:
        raise ValueError(f"{text!r} is longer than {IMAGE_STRING_BYTES} bytes")
    return raw.ljust(IMAGE_STRING_BYTES, b"\0")


def image_header_bytes(f: dict) -> bytes:
    """The bytes of a firmware image header from its fields, named as in the .ksy type `image_header`
    (`header_version` defaults to 1; the reserved `signature` is always 0)."""
    sha256 = bytes.fromhex(f["sha256"])
    if len(sha256) != 32:
        raise ValueError("sha256 is 32 bytes")
    return (IMAGE_MAGIC + _IMAGE_FIXED.pack(f.get("header_version", IMAGE_HEADER_VERSION), f["app_proto_major"],
                                            f["app_proto_minor"], f["body_bytes"], sha256)
            + _padded_ascii(f["board"]) + _padded_ascii(f["fw_version"]) + bytes(IMAGE_SIGNATURE_BYTES))


def _image_header_from(raw: bytes) -> dict:
    """The fields of an image header; the inverse of image_header_bytes(). Raises ValueError on a wrong magic or length."""
    if len(raw) != IMAGE_HEADER_BYTES or raw[:len(IMAGE_MAGIC)] != IMAGE_MAGIC:
        raise ValueError("not a firmware image header")
    at = len(IMAGE_MAGIC)
    version, major, minor, body_bytes, sha256 = _IMAGE_FIXED.unpack_from(raw, at)
    at += _IMAGE_FIXED.size
    board, fw_version = (raw[at + i * IMAGE_STRING_BYTES:at + (i + 1) * IMAGE_STRING_BYTES].split(b"\0")[0].decode("ascii")
                         for i in (0, 1))
    return {"header_version": version, "app_proto_major": major, "app_proto_minor": minor, "body_bytes": body_bytes,
            "sha256": sha256.hex(), "board": board, "fw_version": fw_version}


def build_image(body: bytes, board: str, fw_version: str, app_proto: tuple[int, int] = (PROTO_MAJOR, PROTO_MINOR)) -> bytes:
    """A firmware image file: the header for `body` (its length and SHA-256) followed by `body`."""
    header = {"app_proto_major": app_proto[0], "app_proto_minor": app_proto[1], "body_bytes": len(body),
              "sha256": hashlib.sha256(body).hexdigest(), "board": board, "fw_version": fw_version}
    return image_header_bytes(header) + body


def read_image(data: bytes) -> tuple[dict, bytes]:
    """(header fields, application body) of an image file. Raises ValueError when the file is not an image: a wrong
    magic or header version, a length that is not the body's, or a SHA-256 that is not the body's. A host calls this
    to refuse an image before it sends anything (SPECIFICATION.md §3.3)."""
    header = _image_header_from(data[:IMAGE_HEADER_BYTES])
    body = data[IMAGE_HEADER_BYTES:]
    if header["header_version"] != IMAGE_HEADER_VERSION:
        raise ValueError(f"image header version {header['header_version']}, this codec reads {IMAGE_HEADER_VERSION}")
    if header["body_bytes"] != len(body):
        raise ValueError(f"the header says {header['body_bytes']} bytes of application, the file holds {len(body)}")
    if hashlib.sha256(body).hexdigest() != header["sha256"]:
        raise ValueError("the SHA-256 of the application is not the header's")
    return header, body


def fw_data_chunks(body: bytes, chunk_bytes: int = FW_DATA_MAX_BYTES) -> list[dict]:
    """The `fw_data` fields that send `body` in order, `chunk_bytes` at a time (at most FW_DATA_MAX_BYTES)."""
    if not 1 <= chunk_bytes <= FW_DATA_MAX_BYTES:
        raise ValueError(f"a chunk is 1 to {FW_DATA_MAX_BYTES} bytes")
    return [{"offset": at, "data": body[at:at + chunk_bytes].hex()} for at in range(0, len(body), chunk_bytes)]


# === Body encoders (field names = .ksy attribute names) ===

def _bits(names: list[str], fields: dict, width: int) -> bytes:
    value = sum(1 << i for i, name in enumerate(names) if fields.get(name))
    return value.to_bytes(width, "little")


def _param_value(pid: str, value) -> bytes:
    if pid in ("sfd", "rx_capture_bytes", "preamble_detect_bits", "rx_min_psdu"):
        return bytes([value])
    if pid == "tx_power_dbm":
        return struct.pack("<b", value)
    if pid == "event_mask":
        return _bits(EVENT_MASK_BITS, value, 1)
    if pid == "phy_profile":
        return bytes([PHY_PROFILE[value]])
    if pid == "pulse_shape":
        return bytes([PULSE_SHAPE[value]])
    if pid in ("bitrate_bps", "fdev_hz", "rx_bw_hz", "sync_timeout_us"):
        return struct.pack("<I", value)
    if pid == "sync_word":
        return bytes.fromhex(value)
    raise KeyError(pid)


def _tlvs(items: list[dict], ids: dict, value_fn) -> bytes:
    out = bytearray()
    for item in items:
        raw = bytes.fromhex(item["raw"]) if "raw" in item else value_fn(item["id"], item["value"])
        out += bytes([ids[item["id"]] if isinstance(item["id"], str) else item["id"], len(raw)]) + raw
    return bytes(out)


def _radio_descriptor(v: dict) -> bytes:
    return (struct.pack("<BH", v["radio"], CHIP[v["chip"]]) + _bits(PROFILE_BITS, v["profiles"], 2)
            + struct.pack("<IIbbBHH", v["band_min_hz"], v["band_max_hz"], v["tx_power_min_dbm"],
                          v["tx_power_max_dbm"], v["max_payload_bytes"], v["max_preamble_bytes"], v["strobe_jitter_us"])
            + _bits(RADIO_CAPS_BITS, v["caps"], 4) + struct.pack("<H", v["strobe_min_gap_us"]))


def _info_value(iid: str, value) -> bytes:
    if iid in ("fw_version", "board", "app_fw_version"):
        return value.encode("ascii")
    if iid == "app_proto":
        return bytes([value["major"], value["minor"]])
    if iid in ("event_queue_depth", "app_valid", "loader_link"):
        return bytes([value])
    if iid == "max_reply_ms":
        return struct.pack("<H", value)
    if iid == "radio":
        return _radio_descriptor(value)
    if iid == "reset_cause":
        return bytes([RESET_CAUSE[value]])
    raise KeyError(iid)


def encode_body(msg: str, f: dict) -> bytes:
    if msg in ("hello", "soft_reset"):
        return b""
    if msg in ("idle", "get_rssi"):
        return bytes([f["radio"]])
    if msg == "set_params":
        return bytes([f["radio"]]) + _tlvs(f["params"], PARAM_ID, _param_value)
    if msg == "rx_on":
        return struct.pack("<BIB", f["radio"], f["freq_hz"], 1 if f.get("force") else 0)
    if msg == "tx":
        flags = ((1 if f.get("then_rx") else 0) | (2 if "strobe" in f else 0) | (4 if "t_main_start_us" in f else 0)
                 | (8 if "cca_threshold_dbm" in f else 0))
        out = bytearray(struct.pack("<BIBH", f["radio"], f["freq_hz"], flags, f.get("preamble_bytes", 0)))
        if "t_main_start_us" in f:
            out += struct.pack("<I", f["t_main_start_us"])
        if "cca_threshold_dbm" in f:
            out += struct.pack("<b", f["cca_threshold_dbm"])
        if "strobe" in f:
            st = f["strobe"]
            tpl = bytes.fromhex(st["frame_template"])
            out += struct.pack("<HIIBBIhB", st["count"], st["period_ns"], st["main_gap_ns"],
                               st["counter_offset"], st["counter_width"], st["counter_unit_ns"],
                               st["counter_adjust"], len(tpl)) + tpl
        payload = bytes.fromhex(f["payload"])
        return bytes(out) + bytes([len(payload)]) + payload
    if msg == "rx_scan":
        return (struct.pack("<BHHB", f["radio"], f["dwell_us"], f["hold_us"], len(f["freqs_hz"]))
                + b"".join(struct.pack("<I", x) for x in f["freqs_hz"]))
    if msg == "get_stats":
        return bytes([1 if f.get("reset_after_read") else 0])
    if msg == "enter_bootloader":
        return struct.pack("<I", 0xB00710AD)
    if msg == "enter_loader":
        return _contents("enter_loader")
    if msg == "fw_begin":
        return image_header_bytes(f)
    if msg == "fw_data":
        return struct.pack("<I", f["offset"]) + bytes.fromhex(f["data"])
    if msg in ("fw_end", "loader_exit"):
        return b""
    if msg == "ready":
        head = bytes([f["cmd_seq"], f["proto_major"], f["proto_minor"]])
        if f["proto_major"] != LOADER_PROTO_MAJOR:  # a loader has no `mcu` and no `caps`
            head += struct.pack("<H", CHIP[f["mcu"]]) + _bits(DEVICE_CAPS_BITS, f["caps"], 4)
        return head + _tlvs(f.get("info", []), INFO_ID, _info_value)
    if msg == "ack":
        return bytes([f["cmd_seq"]])
    if msg == "params_ack":
        return bytes([f["cmd_seq"], f["radio"]]) + _tlvs(f["applied"], PARAM_ID, _param_value)
    if msg == "rx_start":
        return struct.pack("<BIIB", f["radio"], f["t_us"], f["freq_hz"], RX_STAGE[f["stage"]])
    if msg == "rx_frame":
        payload = bytes.fromhex(f["payload"])
        return struct.pack("<BIIbBBB", f["radio"], f["t_sync_us"], f["freq_hz"], f["rssi_dbm"], f["lqi"],
                           FCS_STATE[f["fcs"]], len(payload)) + payload
    if msg == "rx_abort":
        return struct.pack("<BIIB", f["radio"], f["t_us"], f["freq_hz"], RX_ABORT_REASON[f["reason"]])
    if msg == "tx_done":
        return struct.pack("<BBIIHH", f["cmd_seq"], f["radio"], f["t_main_start_us"], f["t_main_end_us"],
                           f["strobe_sent"], f["strobe_late"])
    if msg == "rssi":
        return struct.pack("<BBb", f["cmd_seq"], f["radio"], f["rssi_dbm"])
    if msg == "stats":
        return bytes([f["cmd_seq"]]) + b"".join(struct.pack("<I", f[n]) for n in STATS_FIELDS if n in f)
    if msg == "error":
        body = struct.pack("<BBH", f["cmd_seq"], ERROR_CODE[f["code"]], f["detail"])
        return body + struct.pack("<I", f["expected_offset"]) if f["code"] == "out_of_order" else body
    if msg == "log":
        return bytes([LOG_LEVEL[f["level"]]]) + f["text"].encode("ascii")
    if msg == "rx_overflow":
        return struct.pack("<H", f["dropped"])
    raise KeyError(msg)


# === Body decoders (the inverse of encode_body; field names = .ksy attribute names) ===

class _Reader:
    """Little-endian reads from a body; running past its end raises ValueError."""

    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def take(self, fmt: str):
        size = struct.calcsize("<" + fmt)
        if self.pos + size > len(self.data):
            raise ValueError("body too short")
        values = struct.unpack_from("<" + fmt, self.data, self.pos)
        self.pos += size
        return values if len(values) > 1 else values[0]

    def raw(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise ValueError("body too short")
        self.pos += n
        return self.data[self.pos - n:self.pos]

    def rest(self) -> bytes:
        return self.raw(len(self.data) - self.pos)

    def done(self) -> bool:
        return self.pos >= len(self.data)


def _name(enum: dict[str, int], value: int):
    """The .ksy name of `value`, or the number itself when the enum does not define it."""
    return next((k for k, v in enum.items() if v == value), value)


def _unbits(names: list[str], data: bytes) -> dict:
    value = int.from_bytes(data, "little")
    return {name: True for i, name in enumerate(names) if value >> i & 1}


_PARAM_DECODERS = {
    "tx_power_dbm": lambda b: struct.unpack("<b", b)[0],
    "event_mask": lambda b: _unbits(EVENT_MASK_BITS, b),
    "phy_profile": lambda b: _name(PHY_PROFILE, b[0]),
    "pulse_shape": lambda b: _name(PULSE_SHAPE, b[0]),
    "sync_word": lambda b: b.hex(),
}


def _param_from(pid: str, raw: bytes):
    if pid in _PARAM_DECODERS:
        return _PARAM_DECODERS[pid](raw)
    return int.from_bytes(raw, "little")  # the u8/u16/u32 params


def _radio_descriptor_from(raw: bytes) -> dict:
    r = _Reader(raw)
    radio, chip = r.take("BH")
    profiles = _unbits(PROFILE_BITS, r.raw(2))
    band_min, band_max, p_min, p_max, max_payload_bytes, max_preamble, jitter = r.take("IIbbBHH")
    return {"radio": radio, "chip": _name(CHIP, chip), "profiles": profiles, "band_min_hz": band_min,
            "band_max_hz": band_max, "tx_power_min_dbm": p_min, "tx_power_max_dbm": p_max,
            "max_payload_bytes": max_payload_bytes, "max_preamble_bytes": max_preamble, "strobe_jitter_us": jitter,
            "caps": _unbits(RADIO_CAPS_BITS, r.raw(4)), "strobe_min_gap_us": r.take("H")}


_INFO_DECODERS = {
    "fw_version": lambda b: b.decode("ascii"),
    "board": lambda b: b.decode("ascii"),
    "app_fw_version": lambda b: b.decode("ascii"),
    "app_proto": lambda b: {"major": b[0], "minor": b[1]},
    "radio": _radio_descriptor_from,
    "reset_cause": lambda b: _name(RESET_CAUSE, b[0]),
}


def _info_from(iid: str, raw: bytes):
    if iid in _INFO_DECODERS:
        return _INFO_DECODERS[iid](raw)
    return int.from_bytes(raw, "little")  # event_queue_depth


def _tlvs_from(r: _Reader, ids: dict[str, int], value_fn) -> list[dict]:
    """A TLV list to the end of the body; an id the .ksy does not name keeps its raw bytes."""
    items = []
    while not r.done():
        tid, length = r.take("BB")
        raw = r.raw(length)
        name = _name(ids, tid)
        items.append({"id": tid, "raw": raw.hex()} if isinstance(name, int) else {"id": name, "value": value_fn(name, raw)})
    return items


def decode_body(msg: str, body: bytes) -> dict:
    """Fields of a message body, named as in the .ksy and in vectors.yaml; the inverse of
    encode_body(). Bit sets hold only their set bits, and optional parts (a strobe, a preamble
    length of 0) appear only when present. Raises ValueError on a malformed body.
    """
    r = _Reader(body)
    f: dict = {}
    if msg in ("hello", "soft_reset"):
        pass
    elif msg in ("idle", "get_rssi"):
        f["radio"] = r.take("B")
    elif msg == "set_params":
        f["radio"] = r.take("B")
        f["params"] = _tlvs_from(r, PARAM_ID, _param_from)
    elif msg == "rx_on":
        f["radio"], f["freq_hz"], flags = r.take("BIB")
        f["force"] = bool(flags & 1)
    elif msg == "tx":
        f["radio"], f["freq_hz"], flags, preamble = r.take("BIBH")
        f["then_rx"] = bool(flags & 1)
        if preamble:
            f["preamble_bytes"] = preamble
        if flags & 4:
            f["t_main_start_us"] = r.take("I")
        if flags & 8:
            f["cca_threshold_dbm"] = r.take("b")
        if flags & 2:
            keys = ("count", "period_ns", "main_gap_ns", "counter_offset", "counter_width", "counter_unit_ns",
                    "counter_adjust")
            strobe = dict(zip(keys, r.take("HIIBBIh")))
            strobe["frame_template"] = r.raw(r.take("B")).hex()
            f["strobe"] = strobe
        f["payload"] = r.raw(r.take("B")).hex()
    elif msg == "rx_scan":
        f["radio"], f["dwell_us"], f["hold_us"], count = r.take("BHHB")
        f["freqs_hz"] = [r.take("I") for _ in range(count)]
    elif msg == "get_stats":
        f["reset_after_read"] = bool(r.take("B") & 1)
    elif msg == "enter_bootloader":
        if r.take("I") != 0xB00710AD:
            raise ValueError("bad bootloader magic")
    elif msg == "enter_loader":
        if r.raw(len(_contents("enter_loader"))) != _contents("enter_loader"):
            raise ValueError("bad loader magic")
    elif msg == "fw_begin":
        f.update(_image_header_from(r.raw(IMAGE_HEADER_BYTES)))
    elif msg == "fw_data":
        f["offset"] = r.take("I")
        f["data"] = r.rest().hex()
    elif msg in ("fw_end", "loader_exit"):
        pass
    elif msg == "ready":
        f["cmd_seq"], f["proto_major"], f["proto_minor"] = r.take("BBB")
        if f["proto_major"] != LOADER_PROTO_MAJOR:
            f["mcu"] = _name(CHIP, r.take("H"))
            f["caps"] = _unbits(DEVICE_CAPS_BITS, r.raw(4))
        f["info"] = _tlvs_from(r, INFO_ID, _info_from)
    elif msg == "ack":
        f["cmd_seq"] = r.take("B")
    elif msg == "params_ack":
        f["cmd_seq"], f["radio"] = r.take("BB")
        f["applied"] = _tlvs_from(r, PARAM_ID, _param_from)
    elif msg in ("rx_start", "rx_abort"):
        f["radio"], f["t_us"], f["freq_hz"], code = r.take("BIIB")
        if msg == "rx_start":
            f["stage"] = _name(RX_STAGE, code)
        else:
            f["reason"] = _name(RX_ABORT_REASON, code)
    elif msg == "rx_frame":
        f["radio"], f["t_sync_us"], f["freq_hz"], f["rssi_dbm"], f["lqi"], crc, length = r.take("BIIbBBB")
        f["fcs"] = _name(FCS_STATE, crc)
        f["payload"] = r.raw(length).hex()
    elif msg == "tx_done":
        keys = ("cmd_seq", "radio", "t_main_start_us", "t_main_end_us", "strobe_sent", "strobe_late")
        f.update(zip(keys, r.take("BBIIHH")))
    elif msg == "rssi":
        f["cmd_seq"], f["radio"], f["rssi_dbm"] = r.take("BBb")
    elif msg == "stats":
        f["cmd_seq"] = r.take("B")
        for name in STATS_FIELDS:  # append-only: take as many as the body holds
            if r.done():
                break
            f[name] = r.take("I")
    elif msg == "error":
        f["cmd_seq"], code, f["detail"] = r.take("BBH")
        f["code"] = _name(ERROR_CODE, code)
        if f["code"] == "out_of_order":
            f["expected_offset"] = r.take("I")
    elif msg == "log":
        f["level"] = _name(LOG_LEVEL, r.take("B"))
        f["text"] = r.rest().decode("ascii")
    elif msg == "rx_overflow":
        f["dropped"] = r.take("H")
    else:
        raise KeyError(msg)
    if msg != "stats" and not r.done():
        raise ValueError(f"{len(body) - r.pos} trailing byte(s)")
    return f


def decode_message(decoded: bytes) -> tuple[str | int, int, dict]:
    """(msg_type name, seq, fields) of a decoded message; an unknown msg_type stays a number with
    no fields. Raises ValueError on a bad length, CRC or body."""
    msg_type, seq, body = parse_message(decoded)
    name = _name(MSG_TYPE, msg_type)
    return name, seq, ({} if isinstance(name, int) else decode_body(name, body))


# === Vectors ===

# 802.15.4 channels 15/20/25 in Hz: 2405 + 5 * (ch - 11) MHz.
CH15, CH20, CH25 = 2_425_000_000, 2_450_000_000, 2_475_000_000
# io-homecontrol 868 MHz channels.
F868_CH1, F868_CH2, F868_CH3 = 868_250_000, 868_950_000, 869_850_000

# io wake train as measured on real controllers (corpus captures velux_klf200_probe_status_poll_timed_2g4 and
# velux_klr200_probe_status_poll_timed_2g4): 510 frames, one every 1000 us, the main frame 1036 us after the last
# wake frame's start. The counter counts the milliseconds left before the frame it wakes the receiver for, minus one.
IO_WAKE_LONG = {"count": 510, "period_ns": 1_000_000, "main_gap_ns": 1_036_000, "counter_offset": 1,
                "counter_width": 2, "counter_unit_ns": 1_000_000, "counter_adjust": -1,
                "frame_template": "000000"}
IO_WAKE_SHORT = {**IO_WAKE_LONG, "count": 8}
# 01 69 6F + an example io frame (CTRL0..data), FCS appended by the radio.
EXAMPLE_PSDU = "01696f" + "0a00fedcba123456000103"
# An example UART-encoded 868 io frame as the host's soft PHY hands it to a gfsk_raw radio.
EXAMPLE_GFSK_PAYLOAD = "a0f02a7ce0c75fc2a0ff00ff1e5f2c0f"
RADIO_2G4 = {"radio": 0, "chip": "nrf52840", "profiles": {"ieee802154_oqpsk_250k": True},
             "band_min_hz": 2_400_000_000, "band_max_hz": 2_483_500_000, "tx_power_min_dbm": -40,
             "tx_power_max_dbm": 8, "max_payload_bytes": 125, "max_preamble_bytes": 0, "strobe_jitter_us": 2, "strobe_min_gap_us": 71,
             "caps": {"strobe": True, "at_time": True, "rx_scan": True, "cca": True}}
# The gfsk_raw radio of a board with an SX1262 behind the nRF52840: the EU 868 MHz band, frames that fit one
# event-queue entry, and no timed transmission (the chip has none), so no `strobe` or `at_time`.
RADIO_868 = {"radio": 1, "chip": "sx1262", "profiles": {"gfsk_raw": True}, "band_min_hz": 863_000_000,
             "band_max_hz": 870_000_000, "tx_power_min_dbm": -9, "tx_power_max_dbm": 22, "max_payload_bytes": 147,
             "max_preamble_bytes": 8191, "strobe_jitter_us": 0, "strobe_min_gap_us": 0, "caps": {"rx_scan": True, "cca": True}}

# An example firmware image: a 600-byte application for the board of vector `ready_loader_no_app` (SPECIFICATION.md §3.3).
EXAMPLE_APP = bytes(range(256)) * 2 + bytes(88)
EXAMPLE_IMAGE_HEADER = {"header_version": IMAGE_HEADER_VERSION, "app_proto_major": PROTO_MAJOR, "app_proto_minor": PROTO_MINOR,
                        "body_bytes": len(EXAMPLE_APP), "sha256": hashlib.sha256(EXAMPLE_APP).hexdigest(),
                        "board": "itsybitsy-nrf52840", "fw_version": "0.2.0"}

POSITIVE = [
    ("hello", "host_to_coproc", "hello", 1, {}),
    ("set_params_device_event_mask", "host_to_coproc", "set_params", 2, {"radio": DEVICE_SCOPE, "params": [
        {"id": "event_mask", "value": {"rx_start": True, "rx_fcs_bad": True, "rx_abort": True}}]}),
    ("set_params_io2g4", "host_to_coproc", "set_params", 3, {"radio": 0, "params": [
        {"id": "phy_profile", "value": "ieee802154_oqpsk_250k"},
        {"id": "sfd", "value": 0x56},
        {"id": "tx_power_dbm", "value": 8}]}),
    ("set_params_io868", "host_to_coproc", "set_params", 4, {"radio": 1, "params": [
        {"id": "phy_profile", "value": "gfsk_raw"},
        {"id": "bitrate_bps", "value": 38400},
        {"id": "fdev_hz", "value": 19200},
        {"id": "rx_bw_hz", "value": 117300},
        {"id": "pulse_shape", "value": "gaussian_bt_1_0"},
        {"id": "sync_word", "value": "57fd99"},
        {"id": "rx_capture_bytes", "value": 48},
        {"id": "preamble_detect_bits", "value": 16},
        {"id": "sync_timeout_us", "value": 250000},
        {"id": "tx_power_dbm", "value": 14}]}),
    # A receiver that reports only frames of at least 6 bytes PHR length (a host whose smallest frame is 6 bytes);
    # after `phy_profile`, which resets every profile param (SPECIFICATION.md §4).
    ("set_params_io2g4_min_psdu", "host_to_coproc", "set_params", 8, {"radio": 0, "params": [
        {"id": "phy_profile", "value": "ieee802154_oqpsk_250k"},
        {"id": "sfd", "value": 0x56},
        {"id": "rx_min_psdu", "value": 6}]}),
    ("set_params_vendor_tlv", "host_to_coproc", "set_params", 5, {"radio": 0, "params": [
        {"id": 0x80, "raw": "0102"}]}),
    ("rx_on", "host_to_coproc", "rx_on", 6, {"radio": 0, "freq_hz": CH20, "force": False}),
    ("rx_on_force", "host_to_coproc", "rx_on", 7, {"radio": 1, "freq_hz": F868_CH2, "force": True}),
    ("set_params_atomic_refused", "coproc_to_host", "error", 20,
     {"cmd_seq": 4, "code": "out_of_range", "detail": PARAM_ID["rx_capture_bytes"]}),
    ("ack", "coproc_to_host", "ack", 21, {"cmd_seq": 9}),
    ("idle", "host_to_coproc", "idle", 9, {"radio": 1}),
    ("tx_plain_then_rx", "host_to_coproc", "tx", 10, {"radio": 0, "freq_hz": CH20, "then_rx": True,
                                                      "payload": EXAMPLE_PSDU}),
    ("tx_io2g4_wake_strobe", "host_to_coproc", "tx", 11, {"radio": 0, "freq_hz": CH20, "then_rx": True,
                                                       "strobe": IO_WAKE_LONG, "payload": EXAMPLE_PSDU}),
    ("tx_io2g4_short_wake_strobe", "host_to_coproc", "tx", 12, {"radio": 0, "freq_hz": CH20, "then_rx": True,
                                                             "strobe": IO_WAKE_SHORT, "payload": EXAMPLE_PSDU}),
    ("tx_at_time", "host_to_coproc", "tx", 13, {"radio": 0, "freq_hz": CH15, "then_rx": False,
                                                "t_main_start_us": 123456789, "payload": "01696f00"}),
    ("tx_io868_long_preamble", "host_to_coproc", "tx", 14, {"radio": 1, "freq_hz": F868_CH2, "then_rx": True,
                                                             "preamble_bytes": 2448,
                                                             "payload": EXAMPLE_GFSK_PAYLOAD}),
    ("rx_scan_io2g4_idle", "host_to_coproc", "rx_scan", 15, {"radio": 0, "dwell_us": 1500, "hold_us": 8000,
                                                          "freqs_hz": [CH15, CH20, CH25]}),
    ("rx_scan_io868_idle", "host_to_coproc", "rx_scan", 16, {"radio": 1, "dwell_us": 2700, "hold_us": 0,
                                                             "freqs_hz": [F868_CH1, F868_CH2, F868_CH3]}),
    ("get_rssi", "host_to_coproc", "get_rssi", 17, {"radio": 1}),
    ("get_stats_reset", "host_to_coproc", "get_stats", 18, {"reset_after_read": True}),
    ("soft_reset", "host_to_coproc", "soft_reset", 19, {}),
    ("enter_bootloader", "host_to_coproc", "enter_bootloader", 20, {}),
    ("enter_loader", "host_to_coproc", "enter_loader", 23, {}),
    ("fw_begin", "host_to_coproc", "fw_begin", 24, EXAMPLE_IMAGE_HEADER),
    ("fw_data_first", "host_to_coproc", "fw_data", 25, {"offset": 0, "data": EXAMPLE_APP[:240].hex()}),
    ("fw_data_last", "host_to_coproc", "fw_data", 26, {"offset": 480, "data": EXAMPLE_APP[480:].hex()}),
    ("fw_end", "host_to_coproc", "fw_end", 27, {}),
    ("loader_exit", "host_to_coproc", "loader_exit", 28, {}),
    ("tx_cca", "host_to_coproc", "tx", 22, {"radio": 0, "freq_hz": CH20, "then_rx": True, "cca_threshold_dbm": -75,
                                            "payload": EXAMPLE_PSDU}),
    ("ready_nrf52840_boot", "coproc_to_host", "ready", 0, {
        "cmd_seq": 0, "proto_major": PROTO_MAJOR, "proto_minor": PROTO_MINOR, "mcu": "nrf52840",
        "caps": {"bootloader": True},
        "info": [{"id": "fw_version", "value": "0.1.0+g1a2b3c4"},
                 {"id": "board", "value": "itsybitsy-nrf52840"},
                 {"id": "radio", "value": RADIO_2G4},
                 {"id": "event_queue_depth", "value": 16},
                 {"id": "reset_cause", "value": "pin"}]}),
    ("ready_dual_band", "coproc_to_host", "ready", 0, {
        "cmd_seq": 0, "proto_major": PROTO_MAJOR, "proto_minor": PROTO_MINOR, "mcu": "nrf52840",
        "caps": {"bootloader": True, "concurrent_radios": False},
        "info": [{"id": "fw_version", "value": "0.2.0"},
                 {"id": "board", "value": "xiao-nrf52840-wio-sx1262"},
                 {"id": "radio", "value": RADIO_2G4},
                 {"id": "radio", "value": RADIO_868},
                 {"id": "reset_cause", "value": "power_on"}]}),
    # A loader (SPECIFICATION.md §3.3): `proto_major` 255, no radio, the loader's own `fw_version`, and the application it holds.
    ("ready_loader_no_app", "coproc_to_host", "ready", 0, {
        "cmd_seq": 0, "proto_major": LOADER_PROTO_MAJOR, "proto_minor": LOADER_REVISION,
        "info": [{"id": "fw_version", "value": "0.1.0"},
                 {"id": "board", "value": "itsybitsy-nrf52840"},
                 {"id": "reset_cause", "value": "pin"},
                 {"id": "app_valid", "value": 0},
                 {"id": "max_reply_ms", "value": 1000}]}),
    ("ready_loader_with_app", "coproc_to_host", "ready", 0, {
        "cmd_seq": 29, "proto_major": LOADER_PROTO_MAJOR, "proto_minor": LOADER_REVISION,
        "info": [{"id": "fw_version", "value": "0.1.0"},
                 {"id": "board", "value": "itsybitsy-nrf52840"},
                 {"id": "reset_cause", "value": "soft"},
                 {"id": "app_valid", "value": 1},
                 {"id": "max_reply_ms", "value": 30000},
                 {"id": "app_fw_version", "value": "0.2.0"},
                 {"id": "app_proto", "value": {"major": PROTO_MAJOR, "minor": PROTO_MINOR}}]}),
    ("ready_application_with_loader_entry", "coproc_to_host", "ready", 0, {
        "cmd_seq": 0, "proto_major": PROTO_MAJOR, "proto_minor": PROTO_MINOR, "mcu": "nrf52840",
        "caps": {"bootloader": True, "loader_entry": True},
        "info": [{"id": "fw_version", "value": "0.2.0"},
                 {"id": "board", "value": "itsybitsy-nrf52840"},
                 {"id": "radio", "value": RADIO_2G4},
                 {"id": "event_queue_depth", "value": 16},
                 {"id": "reset_cause", "value": "soft"},
                 {"id": "loader_link", "value": 1}]}),
    # The same application on a link its loader does not serve (SPECIFICATION.md §3.3).
    ("ready_application_loader_not_served", "coproc_to_host", "ready", 0, {
        "cmd_seq": 0, "proto_major": PROTO_MAJOR, "proto_minor": PROTO_MINOR, "mcu": "nrf52840",
        "caps": {"bootloader": True, "loader_entry": True},
        "info": [{"id": "fw_version", "value": "0.2.0"},
                 {"id": "board", "value": "itsybitsy-nrf52840"},
                 {"id": "radio", "value": RADIO_2G4},
                 {"id": "event_queue_depth", "value": 16},
                 {"id": "reset_cause", "value": "soft"},
                 {"id": "loader_link", "value": 0}]}),
    ("params_ack_clamped", "coproc_to_host", "params_ack", 1, {"cmd_seq": 3, "radio": 0, "applied": [
        {"id": "sfd", "value": 0x56}, {"id": "tx_power_dbm", "value": 8}]}),
    # The reply to `set_params_io868`: every value, `rx_bw_hz` as the chip applies it (SPECIFICATION.md §4, F1).
    ("params_ack_io868", "coproc_to_host", "params_ack", 2, {"cmd_seq": 4, "radio": 1, "applied": [
        {"id": "phy_profile", "value": "gfsk_raw"}, {"id": "bitrate_bps", "value": 38400},
        {"id": "fdev_hz", "value": 19200}, {"id": "rx_bw_hz", "value": 117300},
        {"id": "pulse_shape", "value": "gaussian_bt_1_0"}, {"id": "sync_word", "value": "57fd99"},
        {"id": "rx_capture_bytes", "value": 48}, {"id": "preamble_detect_bits", "value": 16},
        {"id": "sync_timeout_us", "value": 250000}, {"id": "tx_power_dbm", "value": 14}]}),
    ("rx_start_sync", "coproc_to_host", "rx_start", 3, {"radio": 0, "t_us": 1000, "freq_hz": CH20,
                                                              "stage": "sync"}),
    ("rx_start_preamble_io868", "coproc_to_host", "rx_start", 4, {"radio": 1, "t_us": 1500,
                                                                      "freq_hz": F868_CH2, "stage": "preamble"}),
    ("rx_frame_fcs_ok", "coproc_to_host", "rx_frame", 5, {"radio": 0, "t_sync_us": 1001, "freq_hz": CH20, "rssi_dbm": -67,
                                              "lqi": 200, "fcs": "ok", "payload": EXAMPLE_PSDU + "1234"}),
    ("rx_frame_fcs_bad", "coproc_to_host", "rx_frame", 6, {"radio": 0, "t_sync_us": 2002, "freq_hz": CH25, "rssi_dbm": -95,
                                               "lqi": 30, "fcs": "bad", "payload": "01696f0a00ffff"}),
    ("rx_frame_io868_raw", "coproc_to_host", "rx_frame", 7, {"radio": 1, "t_sync_us": 3003, "freq_hz": F868_CH2, "rssi_dbm": -72,
                                                 "lqi": 0, "fcs": "not_checked",
                                                 "payload": EXAMPLE_GFSK_PAYLOAD * 3}),
    ("rx_abort_tx_started", "coproc_to_host", "rx_abort", 8, {"radio": 0, "t_us": 3003, "freq_hz": CH20,
                                                          "reason": "tx_started"}),
    ("rx_abort_no_sync_io868", "coproc_to_host", "rx_abort", 9, {"radio": 1, "t_us": 4004, "freq_hz": F868_CH1,
                                                               "reason": "no_sync_after_preamble"}),
    ("tx_done_strobe", "coproc_to_host", "tx_done", 10, {"cmd_seq": 11, "radio": 0, "t_main_start_us": 600000,
                                                         "t_main_end_us": 600640, "strobe_sent": 510,
                                                         "strobe_late": 0}),
    ("rssi", "coproc_to_host", "rssi", 11, {"cmd_seq": 17, "radio": 1, "rssi_dbm": -98}),
    ("stats_full", "coproc_to_host", "stats", 12, {"cmd_seq": 18, "rx_ok": 10, "rx_fcs_bad": 1, "rx_abort": 0,
                                                   "rx_overflow": 0, "tx_ok": 5, "tx_err": 0, "link_err": 0,
                                                   "uptime_ms": 3600000, "log_dropped": 0,
                                                   "rx_short": 510}),
    ("stats_truncated_older_peer", "coproc_to_host", "stats", 13, {"cmd_seq": 18, "rx_ok": 10, "rx_fcs_bad": 1}),
    ("error_unsupported_param", "coproc_to_host", "error", 14, {"cmd_seq": 5, "code": "unsupported", "detail": 0x80}),
    ("error_no_such_radio", "coproc_to_host", "error", 15, {"cmd_seq": 9, "code": "no_such_radio", "detail": 1}),
    ("error_channel_busy", "coproc_to_host", "error", 18, {"cmd_seq": 22, "code": "channel_busy", "detail": 0xFFBA}),
    ("error_malformed", "coproc_to_host", "error", 19, {"cmd_seq": 6, "code": "malformed", "detail": 0}),
    ("error_not_receiving", "coproc_to_host", "error", 22, {"cmd_seq": 17, "code": "not_receiving", "detail": 0}),
    # `detail` of out_of_range for a command is the field's index in the .ksy (SPECIFICATION.md §2.2).
    ("error_out_of_range_field", "coproc_to_host", "error", 23,
     {"cmd_seq": 10, "code": "out_of_range", "detail": field_index("tx", "preamble_bytes")}),
    # A strobe that leaves a gap below the radio's `strobe_min_gap_us` names the `strobe` field (§5).
    ("error_out_of_range_strobe_gap", "coproc_to_host", "error", 25,
     {"cmd_seq": 11, "code": "out_of_range", "detail": field_index("tx", "strobe")}),
    # `detail` of unsupported for a command is the bit of the missing capability (radio cap rx_scan).
    ("error_unsupported_cap", "coproc_to_host", "error", 24,
     {"cmd_seq": 15, "code": "unsupported", "detail": RADIO_CAPS_BITS.index("rx_scan")}),
    # The refusals of a loader (SPECIFICATION.md §3.3). `out_of_order` names the offset it expects, past 16 bits here.
    ("error_wrong_board", "coproc_to_host", "error", 26, {"cmd_seq": 24, "code": "wrong_board", "detail": 0}),
    ("error_bad_image", "coproc_to_host", "error", 27, {"cmd_seq": 24, "code": "bad_image", "detail": 0}),
    ("error_bad_hash", "coproc_to_host", "error", 28, {"cmd_seq": 27, "code": "bad_hash", "detail": 0}),
    ("error_out_of_order", "coproc_to_host", "error", 29, {"cmd_seq": 26, "code": "out_of_order", "detail": 0,
                                                       "expected_offset": 70_080}),
    ("error_flash_fail", "coproc_to_host", "error", 30, {"cmd_seq": 25, "code": "flash_fail", "detail": 1}),
    ("error_no_app", "coproc_to_host", "error", 31, {"cmd_seq": 28, "code": "no_app", "detail": 0}),
    ("ack_fw_data", "coproc_to_host", "ack", 32, {"cmd_seq": 25}),
    ("log_info", "coproc_to_host", "log", 16, {"level": "info", "text": "strobe done"}),
    ("rx_overflow", "coproc_to_host", "rx_overflow", 17, {"dropped": 3}),
]


def build_vectors() -> dict:
    vectors = []
    for name, direction, msg, seq, fields in POSITIVE:
        decoded, wire = frame(MSG_TYPE[msg], seq, encode_body(msg, fields))
        vectors.append({"name": name, "direction": direction, "valid": True,
                        "msg_type": msg, "seq": seq, "fields": fields,
                        "decoded_hex": decoded.hex(), "wire_hex": wire.hex()})
    # COBS edge case: a body full of zeros.
    decoded, wire = frame(MSG_TYPE["log"], 18, bytes([3]) + b"\x00" * 20)
    vectors.append({"name": "cobs_zero_run", "direction": "coproc_to_host", "valid": True,
                    "msg_type": "log", "seq": 18, "fields": {"level": "info"},
                    "decoded_hex": decoded.hex(), "wire_hex": wire.hex()})
    # COBS edge case: > 254 non-zero bytes cannot happen (255-byte max), but a 254-byte run can.
    body = bytes([3]) + b"A" * 249
    decoded, wire = frame(MSG_TYPE["log"], 19, body)
    vectors.append({"name": "cobs_254_block", "direction": "coproc_to_host", "valid": True,
                    "msg_type": "log", "seq": 19, "fields": {"level": "info", "text": "A" * 249},
                    "decoded_hex": decoded.hex(), "wire_hex": wire.hex()})
    # Negative vectors: must be rejected by the deframer.
    good = bytes.fromhex(vectors[0]["wire_hex"])[:-1]
    bad_crc = bytearray(cobs_decode(good))
    bad_crc[-1] ^= 0xFF
    negatives = [
        ("bad_crc", cobs_encode(bytes(bad_crc)) + b"\x00", "bad crc"),
        ("truncated_cobs", good[:-1] + b"\x00", "truncated"),
        ("too_short", cobs_encode(b"\x01\x01") + b"\x00", "bad length"),
        ("too_long", cobs_encode(b"\xc4\x01" + b"A" * 252 + b"\x00\x00") + b"\x00", "bad length"),
    ]
    for name, wire, reason in negatives:
        vectors.append({"name": name, "direction": "either", "valid": False,
                        "wire_hex": wire.hex(), "reject_reason": reason})
    return {"protocol": f"{PROTO_MAJOR}.{PROTO_MINOR}",
            "crc": "CRC-16/KERMIT", "framing": "COBS, 0x00 delimiter", "vectors": vectors}


def command_replies() -> dict[str, set[str]]:
    """The reply type each command draws besides `error`, from the .ksy `-replies` key. Every command
    is answered by exactly one of these or by `error`."""
    return {entry["id"]: set(entry["-replies"]) for entry in _enum_entries("msg_type").values()
            if "-replies" in entry}


def _set_bits_only(value):
    """Vector fields may spell out a clear bit (`concurrent_radios: false`); a decoded bit set lists
    only set bits. Drop clear bits so the two compare."""
    if isinstance(value, dict):
        return {k: _set_bits_only(v) for k, v in value.items() if v is not False}
    if isinstance(value, list):
        return [_set_bits_only(v) for v in value]
    return value


def field_mismatches(expected, got, path: str = "") -> list[str]:
    """Where decoded fields `got` differ from `expected`, a subset: every key of `expected` must be
    in `got` with the same value (clear bits aside, see _set_bits_only)."""
    expected = _set_bits_only(expected)
    if isinstance(expected, dict):
        if not isinstance(got, dict):
            return [f"{path}: {got!r} is not a mapping"]
        out = []
        for key, value in expected.items():
            out += ([f"{path}.{key}: missing"] if key not in got else field_mismatches(value, got[key], f"{path}.{key}"))
        return out
    if isinstance(expected, list):
        if not isinstance(got, list) or len(got) != len(expected):
            return [f"{path}: {got!r} does not have {len(expected)} entries"]
        return [m for i, (e, g) in enumerate(zip(expected, got)) for m in field_mismatches(e, g, f"{path}[{i}]")]
    return [] if expected == got else [f"{path}: {got!r} != {expected!r}"]


def vector_errors(vectors: list[dict]) -> list[str]:
    """Conformance check C6 against this codec: every valid vector deframes to its decoded bytes,
    decodes to its fields and re-encodes to the same bytes; every invalid one is rejected."""
    errors = []
    for vec in vectors:
        wire = bytes.fromhex(vec["wire_hex"])
        wire = wire[:-1] if wire.endswith(b"\x00") else wire
        if not vec["valid"]:
            try:
                deframe(wire)
                errors.append(f"{vec['name']}: invalid vector was accepted")
            except ValueError:
                pass
            continue
        decoded = bytes.fromhex(vec["decoded_hex"])
        try:
            msg_type, seq, body = deframe(wire)
            name, _, fields = decode_message(decoded)
        except (ValueError, KeyError) as exc:
            errors.append(f"{vec['name']}: does not decode: {exc}")
            continue
        if bytes([msg_type, seq]) + body != decoded[:-2]:
            errors.append(f"{vec['name']}: wire does not deframe to decoded_hex")
        if (name, seq) != (vec["msg_type"], vec["seq"]):
            errors.append(f"{vec['name']}: decodes as {name} seq {seq}")
        errors += [f"{vec['name']}{m}" for m in field_mismatches(vec["fields"], fields)]
        if frame(msg_type, seq, encode_body(name, fields))[0] != decoded:
            errors.append(f"{vec['name']}: decoded fields do not encode to the same bytes")
    return errors


# === YAML output ===

HEX_KEYS = {"decoded_hex", "wire_hex", "payload", "frame_template", "raw"}
YAML_HEADER = (
    "# yaml-language-server: $schema=vectors.schema.yaml\n"
    "# GENERATED by bridle gen-vectors -- DO NOT EDIT. Change the reference codec\n"
    "# or its vector list and regenerate; tools/check_spec.py fails on any hand edit.\n"
)


class _QuotedStr(str):
    """A string that is always double-quoted, so no YAML loader reads hex like `00` as a number."""


class _Dumper(yaml.SafeDumper):
    """Indents block sequences under their key, as the repo's yamllint config requires."""

    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


_Dumper.add_representer(_QuotedStr, lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", v, style='"'))


def _quote_hex(node):
    if isinstance(node, dict):
        return {k: _QuotedStr(v) if k in HEX_KEYS and isinstance(v, str) else _quote_hex(v)
                for k, v in node.items()}
    if isinstance(node, list):
        return [_quote_hex(v) for v in node]
    return node


def vectors_yaml() -> str:
    body = yaml.dump(_quote_hex(build_vectors()), Dumper=_Dumper, sort_keys=False,
                     allow_unicode=False, width=100)
    return YAML_HEADER + body


# === Specification tables, rendered from the .ksy and conformance.yaml ===

SPEC_PATH = CHECKOUT_ROOT / "SPECIFICATION.md"  # gen-docs rewrites it; the installed package carries none
_GEN_BEGIN = "<!-- generated from {source} by bridle gen-docs: {name} -->"
_GEN_END = "<!-- /generated -->"


def _hex(value: int) -> str:
    return f"`0x{value:02X}`"


def _name_cell(entry: dict) -> str:
    """The name column; a deprecated code says so (SPECIFICATION.md §10.2)."""
    return f"`{entry['id']}`" + (" (deprecated)" if entry.get("-deprecated") else "")


def _table(header: list[str], rows: list[tuple[list[str], dict]]) -> list[str]:
    """Render rows; a "Since" column appears once any row carries `-since` (SPECIFICATION.md §10.2)."""
    since = any("-since" in entry for _, entry in rows)
    header = header + (["Since"] if since else [])
    out = [f"| {' | '.join(header)} |", "|" + "---|" * len(header)]
    for cells, entry in rows:
        out.append("| " + " | ".join(cells + ([str(entry.get("-since", ""))] if since else [])) + " |")
    return out


def _enum_table(enum: str, key_fmt, header: list[str], columns: list[str], keep=lambda k: True) -> list[str]:
    rows = [([key_fmt(k), _name_cell(e)] + [e[c] for c in columns], e)
            for k, e in sorted(_enum_entries(enum).items()) if keep(k)]
    return _table(header, rows)


RETIRED_ROW = "Never reused; the bit is sent as 0 and ignored"
RETIRED_PARAM_ROW = ("Never reused; a `set_params` that carries it is answered `error(unsupported)` naming it (§4)")


def _bits_table(type_name: str) -> list[str]:
    """The bits of a flags type; a retired bit is a row of its own."""
    rows = [([str(i), "*retired*", RETIRED_ROW] if f["id"].startswith(RETIRED_BIT_PREFIX)
             else [str(i), _name_cell(f), f["doc"]], {} if f["id"].startswith(RETIRED_BIT_PREFIX) else f)
            for i, f in enumerate(_bit_fields(type_name))]
    return _table(["Bit", "Name", "Meaning"], rows)


def _reply_cell(entry: dict) -> str:
    return " or ".join(f"`{r}`" for r in entry["-replies"]) + (" or `error`" if "error" not in entry["-replies"] else "")


def _msg_type_host_table() -> list[str]:
    rows = [([_hex(k), _name_cell(e), e["doc"], _reply_cell(e)], e)
            for k, e in sorted(_enum_entries("msg_type").items()) if is_command(k)]
    rows += [([_hex(k), "*retired*", "Never reused; a message of this type is answered `error(unknown_type)`", "`error`"], {})
             for k in sorted(RETIRED_MSG_TYPES)]
    return _table(["Type", "Name", "Purpose", "Reply"], rows)


def _param_id_table() -> list[str]:
    """The params, with each retired id as a row of its own (meta `-retired`)."""
    rows = [(k, [_hex(k), _name_cell(e), e["-scope"], e["doc"]], e) for k, e in sorted(_enum_entries("param_id").items())]
    rows += [(k, [_hex(k), "*retired*", "radio", RETIRED_PARAM_ROW], {}) for k in RETIRED_PARAM_IDS]
    return _table(["Id", "Param", "Scope", "Value"], [(cells, entry) for _, cells, entry in sorted(rows, key=lambda r: r[0])])


def _msg_type_table(keep) -> list[str]:
    return _enum_table("msg_type", _hex, ["Type", "Name", "Purpose"], ["doc"], keep)


def _field_indices_table() -> list[str]:
    """One row per command: the index of each of its fields (the `out_of_range` detail, SPECIFICATION.md §2.2)."""
    rows = []
    for k, e in sorted(_enum_entries("msg_type").items()):
        if not is_command(k):
            continue
        seq = KSY["types"].get(body_types().get(e["id"], ""), {}).get("seq", [])
        cells = ", ".join(f"`{f['id']}` {i}" for i, f in enumerate(seq) if f["id"] != "reserved") or "none"
        rows.append(([f"`{e['id']}`", cells], e))
    return _table(["Command", "Fields (0-based index)"], rows)


def _profile_events(entry: dict) -> str:
    return ", ".join(f"`{ev}`" for ev in entry["-events"])


def _profile_preamble(entry: dict) -> str:
    pre = entry["-preamble"]
    return f"{pre['standard_bytes']} B" + (", per packet up to the radio's `max_preamble_bytes`" if pre["per_packet"]
                                           else ", fixed")


def _phy_profile_table() -> list[str]:
    rows = [([str(k), _name_cell(e), e["doc"], e["-frame-arriving-from"], e["-fcs"], _profile_events(e),
              f"{e['-then-rx-turnaround-us']} \u00b5s", _profile_preamble(e)], e)
            for k, e in sorted(_enum_entries("phy_profile").items())]
    return _table(["Value", "Name", "Payload", "Frame arriving from", "FCS", "Events", "`then_rx` turnaround",
                   "Standard preamble"], rows)


RSSI_REPLY_PENDING = "pending"  # the value of `-get-rssi-reply-us` until the bound is measured (tools/release.py refuses it)


def rssi_reply_bound_us(entry: dict) -> int | None:
    """The `get_rssi` reply bound of a phy_profile entry in µs, or None while it is still `pending` (SPECIFICATION.md §4)."""
    value = entry["-get-rssi-reply-us"]
    if value == RSSI_REPLY_PENDING:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"phy_profile {entry['id']}: -get-rssi-reply-us must be a positive number of µs or "
                         f"'{RSSI_REPLY_PENDING}', not {value!r}")
    return value


def _phy_start_table() -> list[str]:
    """The start latencies and the `get_rssi` reply bound of each profile (SPECIFICATION.md §3.1, §4 and §5)."""
    rows = []
    for _, e in sorted(_enum_entries("phy_profile").items()):
        tx, bound = e["-tx-latency-us"], rssi_reply_bound_us(e)
        rows.append(([f"`{e['id']}`", f"{e['-rx-on-latency-us']} \u00b5s", f"{tx['plain']} \u00b5s",
                      f"{tx['cca']} \u00b5s", "*to be measured*" if bound is None else f"{bound} \u00b5s"], e))
    return _table(["Profile", "`rx_on` to listening", "`tx` to main frame", "`tx` with `cca` to main frame",
                   "`get_rssi` reply"], rows)


def _info_id_table() -> list[str]:
    """The info TLVs; a string states its bound from `-max-bytes`."""
    rows = []
    for k, e in sorted(_enum_entries("info_id").items()):
        bound = f", at most {e['-max-bytes']} bytes" if "-max-bytes" in e else ""
        rows.append(([_hex(k), _name_cell(e), e["-required"], e["doc"] + bound], e))
    return _table(["Id", "Info", "Required", "Value"], rows)


_KSY_WIDTHS = {"u1": "u8", "u2": "u16", "u4": "u32", "s1": "s8", "s2": "s16"}


def _radio_descriptor_table() -> list[str]:
    """The fields of the `radio` info TLV, in wire order, with their sizes."""
    from . import cpp_gen  # imports this module, so it is loaded only when needed
    rows = []
    for field in KSY["types"]["radio_descriptor"]["seq"]:
        kind = field["type"]
        if kind in KSY["types"]:
            kind = {"phy_profiles": "u16 bitmask", "radio_caps": "u32 bitmask"}[kind]
        elif field.get("enum") == "chip":
            kind = "u16 (`chip`)"
        else:
            kind = _KSY_WIDTHS[kind]
        rows.append(([f"`{field['id']}`", kind, field["doc"]], field))
    total = cpp_gen._fixed_body_bytes("radio_descriptor")
    return _table(["Field", "Type", f"Meaning (the descriptor is {total} bytes)"], rows)


def example_trace_lines() -> tuple[list[str], list[str]]:
    """The two trace examples of SPECIFICATION.md §12.1, encoded from vectors so their hex cannot go stale:
    a `get_rssi` with its `rssi` reply, and a 145-byte `log` split in two parts."""
    by_name = {v["name"]: v for v in build_vectors()["vectors"]}
    rssi = [f"[bridle] > 1234 {by_name['get_rssi']['decoded_hex']}",
            f"[bridle] < 1236 {by_name['rssi']['decoded_hex']}"]
    decoded, _ = frame(MSG_TYPE["log"], 0x2B, bytes([LOG_LEVEL["info"]]) + b"x" * 140)
    text = decoded.hex()
    parts = [text[i:i + 256] for i in range(0, len(text), 256)]
    split = [f"[bridle] < 1240 {i + 1}/{len(parts)} {part}" for i, part in enumerate(parts)]
    return rssi, split


def _fence(lines: list[str]) -> list[str]:
    return ["```"] + lines + ["```"]


# === The conformance checks (conformance.yaml) ===

CONFORMANCE_GROUPS = ("common", "ieee802154_oqpsk_250k", "gfsk_raw", "loader")


def conformance_checks() -> list[dict]:
    """The checks of SPECIFICATION.md section 11, in table order: `id`, `group`, `name`, `criterion` and
    `independent_confirmation` (the dagger). The conformance runner runs exactly these ids."""
    return yaml.safe_load(data_path("conformance.yaml").read_text(encoding="utf-8"))["checks"]


def _conformance_table(group: str) -> list[str]:
    rows = [f"| {c['id']}{'†' if c['independent_confirmation'] else ''} | {c['name']} | {c['criterion']} |"
            for c in conformance_checks() if c["group"] == group]
    return ["| # | Check | Pass criterion |", "|---|---|---|"] + rows


def _version_line() -> list[str]:
    stage = " (development)" if PROTO_MAJOR == 0 else ""
    return [f"**Protocol version {PROTO_VERSION}{stage}.** This page follows `main`; the text of each release is at its "
            "tag `bridle-vX.Y.Z`."]


SPEC_TABLES = {
    "msg_type_host": _msg_type_host_table,
    "msg_type_replies": lambda: _msg_type_table(is_reply),
    "msg_type_events": lambda: _msg_type_table(is_event),
    "field_indices": _field_indices_table,
    "device_caps": lambda: _bits_table("device_caps"),
    "radio_caps": lambda: _bits_table("radio_caps"),
    "error_code": lambda: _enum_table("error_code", str, ["Code", "Name", "Meaning, and what `detail` holds"], ["doc"]),
    "rx_abort_reason": lambda: _enum_table("rx_abort_reason", str, ["Value", "Reason", "Meaning"], ["doc"]),
    "param_id": _param_id_table,
    "phy_profile": _phy_profile_table,
    "phy_start": _phy_start_table,
    "chip": lambda: _enum_table("chip", lambda k: f"`0x{k:04X}`", ["Value", "Chip", "Part"], ["doc"]),
    "pulse_shape": lambda: _enum_table("pulse_shape", str, ["Value", "Pulse shape", "Meaning"], ["doc"]),
    "reset_cause": lambda: _enum_table("reset_cause", str, ["Value", "Reset cause", "Meaning"], ["doc"]),
    "radio_descriptor": _radio_descriptor_table,
    "info_id": _info_id_table,
    "trace_example_rssi": lambda: _fence(example_trace_lines()[0]),
    "trace_example_split": lambda: _fence(example_trace_lines()[1]),
    "version": _version_line,
    "conformance_common": lambda: _conformance_table("common"),
    "conformance_ieee802154_oqpsk_250k": lambda: _conformance_table("ieee802154_oqpsk_250k"),
    "conformance_gfsk_raw": lambda: _conformance_table("gfsk_raw"),
    "conformance_loader": lambda: _conformance_table("loader"),
}

# The file a generated block is rendered from, named in its marker; every other block comes from the .ksy.
SPEC_TABLE_SOURCES = {name: "conformance.yaml" for name in SPEC_TABLES if name.startswith("conformance_")}


def render_spec(text: str) -> str:
    """Return the specification text with every generated block replaced by its table from the .ksy or conformance.yaml.

    Raises ValueError for a marker without its end, an unknown table name, or a table in
    SPEC_TABLES that has no marker, so a block can neither go stale nor go missing.
    """
    lines, out, seen, i = text.split("\n"), [], set(), 0
    begin = re.compile(r"^<!-- generated from ([a-z.]+) by bridle gen-docs: ([a-z_0-9]+) -->$")
    while i < len(lines):
        m = begin.match(lines[i])
        out.append(lines[i])
        i += 1
        if not m:
            continue
        source, name = m.groups()
        if name not in SPEC_TABLES:
            raise ValueError(f"unknown generated table {name!r}")
        if source != SPEC_TABLE_SOURCES.get(name, "bridle.ksy"):
            raise ValueError(f"generated table {name!r} is rendered from {SPEC_TABLE_SOURCES.get(name, 'bridle.ksy')}, "
                             f"not {source}")
        seen.add(name)
        while i < len(lines) and lines[i] != _GEN_END:
            i += 1
        if i == len(lines):
            raise ValueError(f"generated table {name!r} has no end marker")
        out += SPEC_TABLES[name]()
    missing = set(SPEC_TABLES) - seen
    if missing:
        raise ValueError(f"SPECIFICATION.md lacks generated blocks for {sorted(missing)}")
    return "\n".join(out)


def _decode(hex_stream: str) -> None:
    names = {v: k for k, v in MSG_TYPE.items()}
    stream = bytes.fromhex(hex_stream.replace(" ", ""))
    for _, chunk in StreamDeframer().feed(stream + DELIMITER):
        try:
            msg_type, seq, body = deframe(chunk)
            print(f"{names.get(msg_type, hex(msg_type)):<16} seq={seq:<3} body={body.hex()}")
        except ValueError as err:
            print(f"INVALID ({err}): {chunk.hex()}")


def _write(path: Path, text: str) -> None:
    """Write `text` only if it differs, so a build that regenerates on every run rebuilds nothing."""
    if not path.is_file() or path.read_text() != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        print(f"wrote {path}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="bridle", description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("gen-docs")
    vectors = sub.add_parser("gen-vectors")
    vectors.add_argument("out", nargs="?", type=Path, default=data_path("vectors.yaml"))
    sub.add_parser("gen-json").add_argument("out", type=Path)
    for command in ("gen-cpp-protocol", "gen-cpp-vectors", "gen-cpp-scenarios"):
        cpp = sub.add_parser(command)
        cpp.add_argument("out", type=Path)
    sub.add_parser("decode").add_argument("hex")
    args = parser.parse_args(argv[1:])

    if args.command == "gen-docs":
        if not (SPEC_PATH.is_file() and (CHECKOUT_ROOT / "bridle.ksy").is_file()):
            raise SystemExit("bridle gen-docs: no SPECIFICATION.md and bridle.ksy at the repository root; the command works in a "
                             "checkout of the repository (the installed package carries no specification)")
        SPEC_PATH.write_text(render_spec(SPEC_PATH.read_text()))
    elif args.command == "gen-vectors":
        args.out.write_text(vectors_yaml())
        print(f"wrote {args.out}")
    elif args.command == "gen-json":
        args.out.write_text(json.dumps(build_vectors(), indent=2) + "\n")
        print(f"wrote {args.out}")
    elif args.command in ("gen-cpp-protocol", "gen-cpp-vectors", "gen-cpp-scenarios"):
        from . import cpp_gen  # imports this module, so it is loaded only when needed
        if args.command == "gen-cpp-protocol":
            text = cpp_gen.protocol_header()
        elif args.command == "gen-cpp-vectors":
            text = cpp_gen.vectors_header(data_path("vectors.yaml"))
        else:
            text = cpp_gen.scenarios_header(data_path("scenarios.yaml"))
        _write(args.out, text)
    else:
        _decode(args.hex)
    return 0


def cli() -> int:
    """Console-script entry point."""
    return main(sys.argv)


if __name__ == "__main__":
    sys.exit(cli())
