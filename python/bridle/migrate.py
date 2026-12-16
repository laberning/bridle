"""Migrate a session recording to a later protocol version (SPECIFICATION.md §12.1 "Recordings across versions").

A recording's evidence is what a real co-processor did: its messages, their order and times, the payloads. Most
protocol releases change only how that is encoded, so a recording is rewritten one version at a time, never
re-recorded. Every protocol release ships the step into it (a function registered with `@step`), or declares in
`bridle.ksy` `meta` that none is possible (`-migration: none` with a `-migration-reason`); tools/check_spec.py
fails otherwise.

A step carries what it needs of the older layout itself, because the package holds only the current `bridle.ksy`.
It rewrites the decoded recording in place, re-encodes every message it changes (`hex`, with its CRC) and raises
`MigrationRefused` naming the message when the recording contains something it cannot translate. The engine
records the migration in the recording's `migrated` block:

    migrated:
      from: '0.5'               # the version the recording was made at; kept when a migration is repeated
      steps: ['0.5->0.6']       # in order
      tool: bridle-protocol 0.6.0
      original_sha256: ...      # of the file before the first migration

Dependency: PyYAML (through `session`).
"""

from __future__ import annotations

import copy
import hashlib
import re
import struct
from importlib import metadata
from pathlib import Path
from typing import Callable

import yaml

from . import bridle
from ._data import CHECKOUT_ROOT

VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+$")


class MigrationRefused(ValueError):
    """A recording a step cannot translate; the message names the message index and the reason."""


Step = Callable[[dict], None]
STEPS: dict[tuple[str, str], Step] = {}  # (from, to) -> step: the registry every protocol release adds to


def step(frm: str, to: str, registry: dict[tuple[str, str], Step] | None = None) -> Callable[[Step], Step]:
    """Register a function as the step from protocol version `frm` to `to` ("major.minor")."""
    def register(fn: Step) -> Step:
        (STEPS if registry is None else registry)[(frm, to)] = fn
        return fn
    return register


def tool_version() -> str:
    """"bridle-protocol X.Y.Z": the installed package, or the checkout's pyproject.toml."""
    try:
        return f"bridle-protocol {metadata.version('bridle-protocol')}"
    except metadata.PackageNotFoundError:
        text = (CHECKOUT_ROOT / "pyproject.toml").read_text()
        return f"bridle-protocol {re.search(r'^version = \"([^\"]+)\"', text, re.M).group(1)}"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def path_of_steps(frm: str, to: str, registry: dict[tuple[str, str], Step]) -> list[tuple[str, str]]:
    """The chain of registered steps from `frm` to `to`; raises MigrationRefused when there is a gap."""
    chain, here = [], frm
    while here != to:
        nxt = [pair for pair in registry if pair[0] == here]
        if not nxt:
            raise MigrationRefused(f"no migration step from {here} towards {to}: re-record the recording or retire it "
                                   "with a note on what it pinned (SPECIFICATION.md §12.1)")
        chain.append(min(nxt, key=lambda pair: tuple(map(int, pair[1].split(".")))))
        here = chain[-1][1]
    return chain


def migrate(recording: dict, original: bytes, to: str | None = None,
            registry: dict[tuple[str, str], Step] | None = None) -> tuple[dict, list[str]]:
    """The recording migrated to protocol version `to` (default: the current one), and the steps applied.

    `original` is the file's bytes, hashed into the `migrated` block of a recording that has none yet. A recording
    already at `to` comes back unchanged with no steps. The input is not modified."""
    registry = STEPS if registry is None else registry
    to = to or bridle.PROTO_VERSION
    if not VERSION_RE.match(to):
        raise MigrationRefused(f"target version {to!r} is not major.minor")
    here = str(recording["protocol"])
    if here == to:
        return recording, []
    out = copy.deepcopy(recording)
    applied = []
    for frm, nxt in path_of_steps(here, to, registry):
        registry[(frm, nxt)](out)
        out["protocol"] = nxt
        applied.append(f"{frm}->{nxt}")
    previous = recording.get("migrated")
    block = {"from": previous["from"] if previous else here,
             "steps": [*(previous["steps"] if previous else []), *applied],
             "tool": tool_version(),
             "original_sha256": previous["original_sha256"] if previous else sha256_hex(original)}
    # key order: protocol, header, source, migrated, messages
    ordered = {k: v for k, v in out.items() if k != "messages"}
    ordered["migrated"] = block
    ordered["messages"] = out["messages"]
    return ordered, applied


# === Helpers for steps ===

def reencode(msg: dict) -> None:
    """Rewrite `msg["hex"]` (with its CRC) from its decoded type, seq and fields."""
    body = bridle.encode_body(msg["msg_type"], msg["fields"])
    msg["hex"] = bridle.frame(bridle.MSG_TYPE[msg["msg_type"]], msg["seq"], body)[0].hex()


def set_ready_minor(msg: dict, minor: int) -> None:
    """Make a recorded `ready` report `proto_minor` `minor`: the field and the one byte of `hex` that carries it
    (§10.3 fixes its place), with the CRC. It works on the bytes, so a step needs no codec of the older layout."""
    decoded = bytes.fromhex(msg["hex"])
    body = bytearray(decoded[2:-2])
    body[2] = minor  # cmd_seq, proto_major, proto_minor
    msg["hex"] = bridle.frame(decoded[0], decoded[1], bytes(body))[0].hex()
    msg["fields"]["proto_minor"] = minor


def retarget_header(recording: dict, frm: str, to: str) -> None:
    """Move the header's reported `proto` from `frm` to `to` when it names `frm`."""
    if recording["header"].get("proto") == frm:
        recording["header"]["proto"] = to


# === The steps ===

@step("0.5", "0.6")
def _step_0_5_to_0_6(recording: dict) -> None:
    """0.5 -> 0.6: `ready` reports `proto_minor` 6. Nothing else on the wire changes in 0.6 and no 0.5 message changes
    meaning; the one new value, `reset_cause` `link_takeover`, cannot occur in a recording of a 0.5 co-processor."""
    for index, msg in enumerate(recording["messages"]):
        if msg["msg_type"] != "ready":
            continue
        f = msg["fields"]
        if (f["proto_major"], f["proto_minor"]) != (0, 5):
            raise MigrationRefused(f"message {index}: a ready reports protocol {f['proto_major']}.{f['proto_minor']}, "
                                   "not 0.5; the recording is not a 0.5 conversation")
        set_ready_minor(msg, 6)
    retarget_header(recording, "0.5", "0.6")


@step("0.6", "0.7")
def _step_0_6_to_0_7(recording: dict) -> None:
    """0.6 -> 0.7: `ready` reports `proto_minor` 7. The new param `rx_min_psdu` is absent from a 0.6 recording, which
    means 0 (every frame is reported), and a shorter `stats` body is read as far as it goes, so nothing else changes."""
    for index, msg in enumerate(recording["messages"]):
        if msg["msg_type"] != "ready":
            continue
        f = msg["fields"]
        if (f["proto_major"], f["proto_minor"]) != (0, 6):
            raise MigrationRefused(f"message {index}: a ready reports protocol {f['proto_major']}.{f['proto_minor']}, "
                                   "not 0.6; the recording is not a 0.6 conversation")
        set_ready_minor(msg, 7)
    retarget_header(recording, "0.6", "0.7")


RETIRED_IN_0_8_PARAMS = {"antenna": 0x05, "fem_mode": 0x06}  # the param ids SPECIFICATION.md §10.1 retired in 0.8
RETIRED_IN_0_8_CAPS = ("antenna_diversity", "fem_control")  # the radio capability bits 4 and 5, retired with them


@step("0.7", "0.8")
def _step_0_7_to_0_8(recording: dict) -> None:
    """0.7 -> 0.8: `ready` reports `proto_minor` 8. Two things cannot be translated and are refused, naming the message:
    a `set_params` or `params_ack` that carries the retired param `antenna` or `fem_mode`, and a radio descriptor that
    sets the retired capability `antenna_diversity` or `fem_control`; a 0.8 co-processor would answer the first
    `unsupported` and never sets the second. A reading in an `rssi` reply is what the radio reported and stays: 0.8
    states what a reading means (§3.1) but does not rewrite what an older co-processor answered."""
    for radio in recording["header"].get("radios", []):
        retired = [name for name in RETIRED_IN_0_8_CAPS if radio.get("caps", {}).get(name)]
        if retired:
            raise MigrationRefused(f"the header's radio {radio['radio']} sets the capability {retired[0]}, which 0.8 "
                                   "retired; re-record the recording or retire it with a note on what it pinned "
                                   "(SPECIFICATION.md §12.1)")
    for index, msg in enumerate(recording["messages"]):
        f = msg["fields"]
        if msg["msg_type"] in ("set_params", "params_ack"):
            for param in f.get("params", f.get("applied", [])):
                if param["id"] in RETIRED_IN_0_8_PARAMS or param["id"] in RETIRED_IN_0_8_PARAMS.values():
                    raise MigrationRefused(f"message {index}: a {msg['msg_type']} carries the param {param['id']!r}, "
                                           "which 0.8 retired; the recording pins a 0.7 behaviour, so re-record it or "
                                           "retire it with a note on what it pinned (SPECIFICATION.md §12.1)")
        if msg["msg_type"] != "ready":
            continue
        for info in f["info"]:
            caps = info["value"].get("caps", {}) if info["id"] == "radio" else {}
            retired = [name for name in RETIRED_IN_0_8_CAPS if caps.get(name)]
            if retired:
                raise MigrationRefused(f"message {index}: a radio descriptor sets the capability {retired[0]}, which 0.8 "
                                       "retired; re-record the recording or retire it with a note on what it pinned "
                                       "(SPECIFICATION.md §12.1)")
        if (f["proto_major"], f["proto_minor"]) != (0, 7):
            raise MigrationRefused(f"message {index}: a ready reports protocol {f['proto_major']}.{f['proto_minor']}, "
                                   "not 0.7; the recording is not a 0.7 conversation")
        set_ready_minor(msg, 8)
    retarget_header(recording, "0.7", "0.8")


# 0.9 renamed messages, fields, codes, profile keys, examples and checks by the rules of ADR 0015 and changed no
# byte (ADR 0012). The whole
# mapping is this table: the step below applies it to a recording, tools/names_guard.py applies it to the 0.8 release
# to prove that nothing but names differs, and the release notes print it.
RENAMES_0_9: dict[str, dict] = {
    # .ksy type (a message body or a structure inside one) -> its new name
    "types": {"rx": "rx_frame", "frame_start": "rx_start"},
    # .ksy type (by its 0.8 name) -> {field: new name}
    "fields": {
        "rx": {"t_us": "t_sync_us", "crc": "fcs"},
        "ready": {"chip_id": "mcu"},
        "tx": {"t_main_us": "t_main_start_us"},
        "strobe": {"len_template": "len_frame_template", "template": "frame_template"},
        "radio_descriptor": {"max_payload": "max_payload_bytes"},
        "radio_caps": {"scheduled_tx": "at_time"},
        "event_mask": {"frame_start": "rx_start", "crc_error_rx": "rx_fcs_bad"},
        "stats": {"rx_crc_err": "rx_fcs_bad"},
    },
    # enum -> its new name
    "enums": {"frame_stage": "rx_stage", "crc_state": "fcs_state", "chip_id": "chip"},
    # enum (by its 0.8 name) -> {value: new name}
    "values": {
        "msg_type": {"rx": "rx_frame", "frame_start": "rx_start"},
        "param_id": {"rx_len": "rx_capture_bytes"},
        "info_id": {"rx_queue_depth": "event_queue_depth"},
        "rx_abort_reason": {"aborted_for_tx": "tx_started"},
        "error_code": {"busy": "radio_busy", "param_range": "out_of_range", "bad_length": "malformed"},
    },
    # keys of a `phy_profile` value in the .ksy
    "profile_keys": {"-crc": "-fcs", "-turnaround-us": "-then-rx-turnaround-us", "-rx-start-us": "-rx-on-latency-us",
                     "-tx-start-us": "-tx-latency-us", "-rssi-reply-us": "-get-rssi-reply-us"},
    # the constants of a profile in the generated C++ header
    "constants": {"TURNAROUND_US": "THEN_RX_TURNAROUND_US", "RX_START_US": "RX_ON_LATENCY_US",
                  "TX_START_US": "TX_LATENCY_US", "TX_START_CCA_US": "TX_CCA_LATENCY_US",
                  "RSSI_REPLY_US": "GET_RSSI_REPLY_US"},
    "vectors": {
        "tx_io_wake_strobe": "tx_io2g4_wake_strobe", "tx_io_short_wake_strobe": "tx_io2g4_short_wake_strobe",
        "rx_scan_io_idle": "rx_scan_io2g4_idle", "frame_start_sync": "rx_start_sync",
        "frame_start_preamble_868": "rx_start_preamble_io868", "rx_crc_ok": "rx_frame_fcs_ok",
        "rx_crc_bad": "rx_frame_fcs_bad", "rx_io868_raw": "rx_frame_io868_raw",
        "rx_abort_for_tx": "rx_abort_tx_started", "rx_abort_no_sync_868": "rx_abort_no_sync_io868",
        "error_bad_length": "error_malformed", "error_param_range_field": "error_out_of_range_field",
    },
    "scenarios": {
        "newer_rx_on_replaces_a_pending_retune": "newer_rx_on_replaces_a_waiting_retune",
        "rx_on_to_the_current_frequency_cancels_a_pending_retune":
            "rx_on_to_the_current_frequency_cancels_a_waiting_retune",
    },
    # conformance checks: C keeps the common checks, the 802.15.4 checks take Q; F (gfsk_raw) is unchanged
    "checks": {
        "C1": "C1", "C8": "C2", "C9": "C3", "C10": "C4", "C11": "C5", "C12": "C6", "C14": "C7", "C16": "C8",
        "C17": "C9", "C18": "C10",
        "C2": "Q1", "C3": "Q2", "C4": "Q3", "C5": "Q4", "C6": "Q5", "C7": "Q6", "C13": "Q7", "C15": "Q8",
        "C19": "Q9", "C20": "Q10",
    },
    "release_files": {"bridle_enums.h": "bridle_protocol.h"},
}

# Where a decoded message nests a structure of another .ksy type: (message, path) -> type. A path names the keys from
# the message's fields down; `[]` stands for every item of a list.
_NESTED_0_8 = {
    ("tx", ("strobe",)): "strobe",
}
_ENUM_FIELDS_0_8 = {("error", "code"): "error_code", ("rx_abort", "reason"): "rx_abort_reason"}


def _renamed_keys(old_type: str, data: dict) -> dict:
    """`data` with the keys that `old_type` renames in 0.9, order kept."""
    names = RENAMES_0_9["fields"].get(old_type, {})
    return {names.get(key, key): value for key, value in data.items()}


def _rename_param(param: dict) -> dict:
    """One decoded param TLV of `set_params` or `params_ack` with its 0.9 names."""
    out = dict(param)
    if out["id"] == "event_mask" and isinstance(out.get("value"), dict):
        out["value"] = _renamed_keys("event_mask", out["value"])
    if isinstance(out["id"], str):
        out["id"] = RENAMES_0_9["values"]["param_id"].get(out["id"], out["id"])
    return out


def rename_radio_0_9(radio: dict) -> dict:
    """A decoded radio descriptor (in a `ready` or in a recording's header) with its 0.9 names."""
    out = _renamed_keys("radio_descriptor", radio)
    if isinstance(out.get("caps"), dict):
        out["caps"] = _renamed_keys("radio_caps", out["caps"])
    return out


def rename_message_0_9(msg_type: str, fields: dict) -> tuple[str, dict]:
    """A decoded 0.8 message as 0.9 names it: (message type, fields). No value changes, only names."""
    out = _renamed_keys(msg_type, fields)
    for (message, path), nested in _NESTED_0_8.items():
        if message == msg_type and isinstance(out.get(path[0]), dict):
            out[path[0]] = _renamed_keys(nested, out[path[0]])
    for (message, field), enum in _ENUM_FIELDS_0_8.items():
        if message == msg_type and isinstance(out.get(field), str):
            out[field] = RENAMES_0_9["values"][enum].get(out[field], out[field])
    if msg_type in ("set_params", "params_ack"):
        key = "params" if msg_type == "set_params" else "applied"
        if key in out:
            out[key] = [_rename_param(param) for param in out[key]]
    if msg_type == "ready" and "info" in out:
        info = []
        for item in out["info"]:
            item = dict(item)
            if item["id"] == "radio" and isinstance(item.get("value"), dict):
                item["value"] = rename_radio_0_9(item["value"])
            if isinstance(item["id"], str):
                item["id"] = RENAMES_0_9["values"]["info_id"].get(item["id"], item["id"])
            info.append(item)
        out["info"] = info
    return RENAMES_0_9["values"]["msg_type"].get(msg_type, msg_type), out


def renamed_0_9(recording: dict) -> dict:
    """A copy of a recording made before 0.9 with every name as 0.9 spells it: the header and each decoded message.
    Its `protocol`, its `hex` and its values stay."""
    out = copy.deepcopy(recording)
    header = {("mcu" if key == "chip_id" else key): value for key, value in out["header"].items()}
    if "radios" in header:
        header["radios"] = [rename_radio_0_9(radio) for radio in header["radios"]]
    out["header"] = header
    for msg in out["messages"]:
        if isinstance(msg.get("msg_type"), str) and "fields" in msg:  # an undecoded message stays as its bytes
            msg["msg_type"], msg["fields"] = rename_message_0_9(msg["msg_type"], msg["fields"])
    return out


def in_current_names(recording: dict) -> dict:
    """The recording as the current codec and schema read it: one of a protocol before 0.9 is renamed
    (`renamed_0_9`), one before 0.10 has its radio descriptors laid out as 0.10 does (`lifted_0_10`), any other
    comes back as it is. For checking an older recording against the current tools without migrating it."""
    version = tuple(map(int, str(recording["protocol"]).split(".")))
    out = renamed_0_9(recording) if version < (0, 9) else recording
    return lifted_0_10(out) if version < (0, 10) else out


READY_FIXED_BYTES = 9  # cmd_seq, proto_major, proto_minor, mcu (2), caps (4): where a `ready`'s info TLVs begin


def with_strobe_min_gap(ready_hex: str) -> str:
    """A recorded `ready` of 0.9 or earlier as 0.10 lays it out: each radio descriptor gets the two bytes of
    `strobe_min_gap_us`, 0, and the message its CRC again. It lets a step that works in the names of an older
    version prove that a message still encodes to its recorded bytes with the current codec."""
    raw = bytes.fromhex(ready_hex)
    body, tlvs = raw[2:-2][:READY_FIXED_BYTES], raw[2:-2][READY_FIXED_BYTES:]
    out, at = bytearray(), 0
    while at < len(tlvs):
        info_id, length = tlvs[at], tlvs[at + 1]
        value = tlvs[at + 2:at + 2 + length]
        if info_id == bridle.INFO_ID["radio"]:
            value += bytes(2)
        out += bytes([info_id, len(value)]) + value
        at += 2 + length
    return bridle.frame(raw[0], raw[1], body + bytes(out))[0].hex()


def lifted_0_10(recording: dict) -> dict:
    """A copy of a recording made before 0.10 with each radio descriptor as 0.10 lays it out: `strobe_min_gap_us` 0 in
    the fields and its two bytes in the `hex` of each `ready`. Its `protocol` and the version a `ready` reports stay."""
    out = copy.deepcopy(recording)
    for radio in out["header"].get("radios", []):
        radio.setdefault("strobe_min_gap_us", 0)
    for msg in out["messages"]:
        if msg.get("msg_type") == "ready" and "fields" in msg:
            msg["hex"] = with_strobe_min_gap(msg["hex"])
            for info in msg["fields"]["info"]:
                if info["id"] == "radio":
                    info["value"].setdefault("strobe_min_gap_us", 0)
    return out


@step("0.8", "0.9")
def _step_0_8_to_0_9(recording: dict) -> None:
    """0.8 -> 0.9: names only. Every message, field and code takes its 0.9 name (`RENAMES_0_9`) and `ready` reports
    `proto_minor` 9. No other byte changes: each renamed message is encoded again and must give the recorded `hex`,
    and those bytes must decode to exactly the renamed fields, so a recording this step cannot name exactly (a field
    missing, one 0.8 did not have, a value it did not define) is refused, naming the message."""
    renamed = renamed_0_9(recording)
    recording["header"], recording["messages"] = renamed["header"], renamed["messages"]
    for index, msg in enumerate(recording["messages"]):
        # A message kept by its type number (a command whose body does not decode, or a type the spec does not
        # define, SPECIFICATION.md §12.1) has no name to change and keeps its bytes.
        if not isinstance(msg.get("msg_type"), str) or "fields" not in msg:
            continue
        refusal = (f"message {index}: the {msg['msg_type']} does not encode to its recorded bytes under the 0.9 "
                   "names; 0.9 changes no byte, so the recording is not one this step can rename")
        # The codec is the current one, whose radio descriptor is longer than 0.9's: a `ready` is proved on a copy in
        # the 0.10 layout (`with_strobe_min_gap`) and keeps the bytes it was recorded with.
        probe = lifted_0_10({"header": {}, "messages": [msg]})["messages"][0]
        try:
            recorded = probe["hex"]
            reencode(probe)
            _, _, decoded = bridle.decode_message(bytes.fromhex(probe["hex"]))
        except (KeyError, ValueError, TypeError, struct.error) as exc:
            raise MigrationRefused(f"{refusal} ({exc!r})") from exc
        if probe["hex"] != recorded or decoded != probe["fields"]:
            raise MigrationRefused(refusal)
        if msg["msg_type"] != "ready":
            continue
        f = msg["fields"]
        if (f["proto_major"], f["proto_minor"]) != (0, 8):
            raise MigrationRefused(f"message {index}: a ready reports protocol {f['proto_major']}."
                                   f"{f['proto_minor']}, not 0.8; the recording is not a 0.8 conversation")
        set_ready_minor(msg, 9)
    retarget_header(recording, "0.8", "0.9")


@step("0.9", "0.10")
def _step_0_9_to_0_10(recording: dict) -> None:
    """0.9 -> 0.10: `ready` reports `proto_minor` 10, and each radio descriptor (in a `ready` and in the header) gains
    `strobe_min_gap_us`, which is 0: a 0.9 co-processor stated no gap, so the ramp-up rule of §5 was the only limit a
    host was told, and 0 says exactly that. Nothing else changes; the descriptor is longer, so each `ready` is encoded
    again, with its CRC. A recording that holds a `ready` which is not a 0.9 one is refused, naming the message."""
    for radio in recording["header"].get("radios", []):
        radio.setdefault("strobe_min_gap_us", 0)
    for index, msg in enumerate(recording["messages"]):
        if msg["msg_type"] != "ready":
            continue
        f = msg["fields"]
        if (f["proto_major"], f["proto_minor"]) != (0, 9):
            raise MigrationRefused(f"message {index}: a ready reports protocol {f['proto_major']}.{f['proto_minor']}, "
                                   "not 0.9; the recording is not a 0.9 conversation")
        f["proto_minor"] = 10
        for info in f["info"]:
            if info["id"] == "radio":
                info["value"].setdefault("strobe_min_gap_us", 0)
        reencode(msg)
    retarget_header(recording, "0.9", "0.10")


@step("0.10", "0.11")
def _step_0_10_to_0_11(recording: dict) -> None:
    """0.10 -> 0.11: `ready` reports `proto_minor` 11. An application's messages are laid out as before: 0.11 adds the
    capability bit `loader_entry` (a 0.10 co-processor does not set it, and an unset bit is what the recording shows),
    the command `enter_loader` and the update messages of the loader. A message of a type 0.10 left undefined and 0.11
    defines (`enter_loader` and the update messages) is refused, naming it: its bytes mean a command in 0.11 that the
    recorded reply did not answer. A type that stays undefined, the top of the command range that check C9 sends
    included, is carried over as it is."""
    low, high = bridle.LOADER_BLOCK
    for index, msg in enumerate(recording["messages"]):
        code = msg["msg_type"]
        if isinstance(code, int) and low <= code <= high and code in bridle.MSG_TYPE.values():
            raise MigrationRefused(f"message {index}: type 0x{code:02X} is {bridle._name(bridle.MSG_TYPE, code)} in 0.11 "
                                   "and undefined in 0.10; the recording cannot say how 0.11 answers it")
        if msg["msg_type"] != "ready":
            continue
        f = msg["fields"]
        if (f["proto_major"], f["proto_minor"]) != (0, 10):
            raise MigrationRefused(f"message {index}: a ready reports protocol {f['proto_major']}.{f['proto_minor']}, "
                                   "not 0.10; the recording is not a 0.10 conversation")
        set_ready_minor(msg, 11)
    retarget_header(recording, "0.10", "0.11")


@step("0.11", "0.12")
def _step_0_11_to_0_12(recording: dict) -> None:
    """0.11 -> 0.12: `ready` reports `proto_minor` 12. Every message is laid out as before: 0.12 puts a `0x00` in front
    of every link frame (spec §2.2), which a recording of decoded messages does not hold, and a loader's `ready`
    (`proto_major` 255) keeps its bytes."""
    for index, msg in enumerate(recording["messages"]):
        if msg["msg_type"] != "ready" or msg["fields"]["proto_major"] == bridle.LOADER_PROTO_MAJOR:
            continue
        f = msg["fields"]
        if (f["proto_major"], f["proto_minor"]) != (0, 11):
            raise MigrationRefused(f"message {index}: a ready reports protocol {f['proto_major']}.{f['proto_minor']}, "
                                   "not 0.11; the recording is not a 0.11 conversation")
        set_ready_minor(msg, 12)
    retarget_header(recording, "0.11", "0.12")


def renames_markdown(table: dict[str, dict]) -> str:
    """A rename table (`RENAMES_0_9`) as the Markdown tables of the release notes: one row per name, old and new."""
    def rows(title: str, pairs: list[tuple[str, str]]) -> list[str]:
        return [f"**{title}**", "", "| Before | Now |", "|---|---|", *(f"| `{old}` | `{new}` |" for old, new in pairs), ""]

    types = table["types"]
    out = rows("Messages", sorted(table["values"].get("msg_type", {}).items()))
    out += rows("Fields", [(f"{owner}.{old}", f"{types.get(owner, owner)}.{new}")
                           for owner, names in table["fields"].items() for old, new in names.items()])
    out += rows("Enums", sorted(table["enums"].items()))
    out += rows("Codes and ids", [(f"{enum}: {old}", f"{table['enums'].get(enum, enum)}: {new}")
                                  for enum, names in table["values"].items() if enum != "msg_type"
                                  for old, new in names.items()])
    out += rows("Profile keys in the `.ksy`", list(table["profile_keys"].items()))
    out += rows("Profile constants in the generated header", list(table["constants"].items()))
    out += rows("Release files", list(table["release_files"].items()))
    out += rows("Vectors", list(table["vectors"].items()))
    out += rows("Scenarios", list(table["scenarios"].items()))
    out += rows("Conformance checks", [(old, new) for old, new in table["checks"].items() if old != new])
    return "\n".join(out)


def load_text(path: Path) -> tuple[dict, bytes]:
    """(recording, the file's bytes)."""
    raw = path.read_bytes()
    return yaml.safe_load(raw.decode("utf-8")), raw
