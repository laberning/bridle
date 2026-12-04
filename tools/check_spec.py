#!/usr/bin/env python3
"""Consistency check for the Bridle spec package.

Proves that the three machine-readable parts agree with each other:

1. ``vectors.yaml`` validates against ``vectors.schema.yaml``.
2. The reference codec (``bridle.py``) regenerates ``vectors.yaml`` byte for byte, and its
   JSON copy carries the same data.
3. Every valid vector's ``wire_hex`` deframes (COBS + CRC) to its ``decoded_hex``; every invalid
   vector is rejected.
4. Every valid ``decoded_hex`` parses with a parser generated from ``bridle.ksy``, and
   the parsed message matches the vector's ``msg_type``, ``seq`` and ``fields``. When the parser
   was generated read-write (``--read-write``, the default here), writing the parsed message back
   gives the same bytes.
5. The ``.ksy`` is the single source of every enum: the code tables in ``SPECIFICATION.md`` are exactly
   what ``bridle gen-docs`` (``make gen``) renders from it, no tool module (the codec, the C++ header
   generators, the runners) holds a hand-written enum table,
   and every error code, rx_abort reason and capability the prose names exists in it.
6. ``scenarios.yaml`` validates against its schema; every command encodes and every event field
   and enum value exists in the ``.ksy``; stimuli are in time order and deadlines never decrease;
   air frames' times match the profile's airtime; an expected 802.15.4 ``rx_frame`` payload is an air
   frame's PSDU plus its correct FCS; an expected ``gfsk_raw`` transmission carries the sync word,
   payload and preamble of the ``tx`` that causes it and is not due to end before its airtime;
   every covered conformance check exists in conformance.yaml, which validates against its schema.
7. Versioning (SPECIFICATION.md §10): the handshake every version keeps is unchanged; the version is written
   once (the ``.ksy`` meta) and the scenarios agree with it, and the release version of ``pyproject.toml``
   (major.minor.patch) starts with it; a development version
   (0.y) carries no ``-since``/``-deprecated`` markers, and no ``-since`` is newer than the protocol.
   What a loader serves (§3.3, §10.3) is frozen too: the marker, the block of command types, the five messages,
   who answers them and ``ack``, the layouts of ``ready`` and ``error``, the error codes, the info ids and their
   layouts, and the image header; a command in the block is the loader's, and a
   scenario that sends an image carries the hash of its data.
8. Recordings across versions (SPECIFICATION.md §10.5, §12.1): the ``.ksy`` meta either names the version a migration
   step comes from (``-migration-from``) and ``python/bridle/migrate.py`` registers exactly that step into the
   current version, or says ``-migration: none`` with a ``-migration-reason`` and no step into it exists; no
   linter rule is newer than the protocol.

Usage:
    check_spec.py                    generates the Python parser with ``kaitai-struct-compiler``
                                     0.11 (the Java release) from PATH into a temporary directory
    check_spec.py --ksy-python DIR   uses a parser already generated with
                                     ``ksc -t python bridle.ksy``
Requires: tools/requirements-dev.txt.
"""

from __future__ import annotations

import argparse
import ast
import enum
import hashlib
import importlib.util
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import jsonschema
import yaml
from kaitaistruct import BytesIO, KaitaiStream

HERE = Path(__file__).resolve().parent
SPEC = HERE.parent
sys.path.insert(0, str(SPEC / "python"))
from bridle import bridle  # noqa: E402


def load_parser(directory: Path):
    spec = importlib.util.spec_from_file_location("bridle_ksy", directory / "bridle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Bridle


def to_plain(value):
    """Normalise a parsed Kaitai value for comparison with vector fields."""
    if isinstance(value, enum.Enum):
        return value.name
    if isinstance(value, bytes):
        return value.hex()
    return value


def compare(expected, parsed, path: str, errors: list[str]) -> None:
    """Subset comparison: every key in `expected` must match the parsed object."""
    if isinstance(expected, dict):
        if "id" in expected and ("value" in expected or "raw" in expected):  # a TLV
            pid = to_plain(parsed.id)
            if pid != expected["id"]:
                errors.append(f"{path}.id: {pid!r} != {expected['id']!r}")
                return
            if "raw" in expected:
                raw = parsed.value.hex() if isinstance(parsed.value, bytes) else None
                if raw != expected["raw"]:
                    errors.append(f"{path}: raw TLV {raw!r} != {expected['raw']!r}")
                return
            inner = parsed.value
            if isinstance(expected["value"], dict):
                compare(expected["value"], inner, path + ".value", errors)
            else:
                got = to_plain(getattr(inner, "value"))
                if got != expected["value"]:
                    errors.append(f"{path}.value: {got!r} != {expected['value']!r}")
            return
        for key, exp in expected.items():
            got = getattr(parsed, key, None)
            if isinstance(exp, dict):
                compare(exp, got, f"{path}.{key}", errors)
            elif isinstance(exp, list):
                if got is None or len(got) != len(exp):
                    errors.append(f"{path}.{key}: length {None if got is None else len(got)} != {len(exp)}")
                    continue
                for i, (e, g) in enumerate(zip(exp, got)):
                    compare(e, g, f"{path}.{key}[{i}]", errors)
            elif to_plain(got) != exp:
                errors.append(f"{path}.{key}: {to_plain(got)!r} != {exp!r}")
    else:
        if to_plain(parsed) != expected:
            errors.append(f"{path}: {to_plain(parsed)!r} != {expected!r}")


# Names used in the prose that must exist in the .ksy: `error(name` and `rx_abort(name)`, and
# capabilities cited as "radio cap `name`" / "device cap `name`".
PROSE_REFS = {
    "error code": (re.compile(r"`error\(([a-z_]+)"), lambda: bridle.ERROR_CODE),
    "rx_abort reason": (re.compile(r"`rx_abort\(([a-z_]+)\)`"), lambda: bridle.RX_ABORT_REASON),
    "radio capability": (re.compile(r"radio cap `([a-z_]+)`"), lambda: bridle.RADIO_CAPS_BITS),
    "device capability": (re.compile(r"device cap `([a-z_]+)`"), lambda: bridle.DEVICE_CAPS_BITS),
}


def hand_written_tables(path: Path) -> list[str]:
    """Names of literal tables in @p path that restate a .ksy enum or flags type.

    Flags a dict literal of string keys to int values whose keys all belong to one .ksy enum, and
    a list/tuple literal of two or more strings that all name bits of one .ksy flags type. Data
    that merely uses enum names (an example message's fields) is neither, so it is left alone.
    """
    enum_ids = [set(bridle._enum(name)) for name in bridle.KSY["enums"]]
    flag_ids = [{f["id"] for f in t["seq"] if f["id"] != "reserved"}
                for t in bridle.KSY["types"].values()
                if t.get("seq") and all(f.get("type") == "b1" for f in t["seq"] if f["id"] != "reserved")]
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if not isinstance(node, ast.Assign):
            continue
        value, targets = node.value, [t.id for t in node.targets if isinstance(t, ast.Name)]
        if isinstance(value, ast.Dict) and value.keys and all(
                isinstance(k, ast.Constant) and isinstance(k.value, str) for k in value.keys) and all(
                isinstance(v, ast.Constant) and isinstance(v.value, int) for v in value.values):
            keys = {k.value for k in value.keys}
            if any(keys <= ids for ids in enum_ids):
                found += targets
        elif isinstance(value, (ast.List, ast.Tuple)) and len(value.elts) >= 2 and all(
                isinstance(e, ast.Constant) and isinstance(e.value, str) for e in value.elts):
            items = {e.value for e in value.elts}
            if any(items <= ids for ids in flag_ids):
                found += targets
    return found


def single_source_modules() -> list[Path]:
    """Every tool module that must derive its codes from the .ksy. This checker is the exception:
    its FROZEN_* tables restate the codes SPECIFICATION.md §10.3 freezes, on purpose, so that a change to
    them in the .ksy fails here.
    """
    return [module for module in sorted((SPEC / "python" / "bridle").glob("*.py"))
            if module.name not in ("__init__.py", "_data.py")]


def check_single_source(errors: list[str]) -> None:
    """The .ksy is the single source of every enum: nothing else may restate one by hand."""
    for module in single_source_modules():
        for name in hand_written_tables(module):
            errors.append(f"{module.name}: {name} restates a .ksy enum by hand; derive it from bridle.KSY "
                          "(bridle._enum() / bridle._bit_fields())")
    text = (SPEC / "SPECIFICATION.md").read_text()
    try:
        if bridle.render_spec(text) != text:
            errors.append("SPECIFICATION.md generated tables differ from the .ksy / conformance.yaml: edit those, then run `make gen`")
    except (ValueError, KeyError) as exc:
        errors.append(f"SPECIFICATION.md generated tables: {exc}")
    for what, (pattern, known) in PROSE_REFS.items():
        for ref in sorted(set(pattern.findall(text)) - set(known())):
            errors.append(f"SPECIFICATION.md names unknown {what} `{ref}`")


# === Versioning (SPECIFICATION.md §10) ===

# What every version keeps, development versions included, so any host can read any co-processor's
# version (SPECIFICATION.md §10.3): message ids, and the leading fields of the messages that carry it.
FROZEN_MSG_TYPES = {"hello": 0x01, "ready": 0x80, "error": 0x88}
FROZEN_EMPTY_BODY = ("hello",)
FROZEN_LEADING_FIELDS = {
    "ready": [("cmd_seq", "u1"), ("proto_major", "u1"), ("proto_minor", "u1")],
    "error": [("cmd_seq", "u1"), ("code", "u1")],
}
FROZEN_ERROR_CODES = {"unknown_type": 1}

# What a loader serves never changes either, from the version that defines it (SPECIFICATION.md §3.3, §10.3): the loader
# marker, the block of command types, the five messages and `ack`, the error codes and the image header.
FROZEN_LOADER_BLOCK = [0x70, 0x7F]
FROZEN_LOADER_PROTO_MAJOR = 0xFF
FROZEN_LOADER_MSG_TYPES = {"enter_loader": 0x70, "fw_begin": 0x71, "fw_data": 0x72, "fw_end": 0x73, "loader_exit": 0x74,
                           "ack": 0x82}
FROZEN_LOADER_EMPTY_BODY = ("fw_end", "loader_exit")
FROZEN_LOADER_BODY_TYPES = {"enter_loader": "enter_loader", "fw_begin": "image_header", "fw_data": "fw_data", "ack": "ack"}
FROZEN_LOADER_FIELDS = {
    "enter_loader": [("magic", None)],
    "fw_data": [("offset", "u4"), ("data", None)],
    "ack": [("cmd_seq", "u1")],
    "image_header": [("magic", None), ("header_version", "u1"), ("app_proto_major", "u1"), ("app_proto_minor", "u1"),
                     ("body_bytes", "u4"), ("sha256", None), ("board", "strz"), ("fw_version", "strz"),
                     ("signature", None)],
    # `error` is shared with the application. A loader's `ready` is checked on its own below: after the marker its content is
    # the loader's, and what an application's `ready` holds after `proto_minor` is not frozen.
    "error": [("cmd_seq", "u1"), ("code", "u1"), ("detail", "u2"), ("expected_offset", "u4")],
    "proto_version_value": [("major", "u1"), ("minor", "u1")],
    "reset_cause_value": [("value", "u1")],
}
FROZEN_INFO_TLV_FRAME = [("id", "u1"), ("len", "u1"), ("value", "len")]  # every info TLV of a `ready`: id, len, value
FROZEN_READY_LOADER_ABSENT_IF = "proto_major != 255"  # `ready.mcu` and `ready.caps` are there for an application only
FROZEN_LOADER_REPLY_LIMIT_MS = [1, 30000]  # the range a loader's `max_reply_ms` may state
FROZEN_EXPECTED_OFFSET_IF = "code == error_code::out_of_order"  # `error.expected_offset` comes with `out_of_order` only
FROZEN_LOADER_MAGIC = [0x4C, 0x44, 0x52, 0x31]  # the body of `enter_loader`
FROZEN_LOADER_INFO_VALUES = {"fw_version": "ascii_value", "board": "ascii_value", "reset_cause": "reset_cause_value",
                             "app_fw_version": "ascii_value", "app_proto": "proto_version_value",
                             "app_valid": "u1_value", "max_reply_ms": "u2_value"}
FROZEN_ANSWERED_BY = {"hello": "both", "enter_loader": "application", "fw_begin": "loader", "fw_data": "loader",
                      "fw_end": "loader", "loader_exit": "loader"}
FROZEN_IMAGE_SIZES = {"magic": 4, "sha256": 32, "board": 32, "fw_version": 32, "signature": 64}
FROZEN_IMAGE_MAGIC = [0x42, 0x52, 0x49, 0x4D]
FROZEN_LOADER_ERROR_CODES = {"out_of_range": 3, "wrong_board": 13, "bad_image": 14, "bad_hash": 15, "out_of_order": 16,
                             "flash_fail": 17, "no_app": 18}
FROZEN_LOADER_INFO = {"fw_version": 0x01, "board": 0x02, "reset_cause": 0x05, "app_fw_version": 0x06, "app_proto": 0x07,
                      "app_valid": 0x08, "max_reply_ms": 0x09}


def check_versioning(errors: list[str]) -> None:
    """Frozen handshake, one version everywhere, and no release-only markers in a 0.y version."""
    ksy = bridle.KSY
    root = [(f["id"], f.get("type")) for f in ksy["seq"]]
    if root[:2] != [("msg_type", "u1"), ("seq", "u1")] or root[-1] != ("crc", "u2"):
        errors.append("frozen: the message header must stay msg_type u1 · seq u1 · … · crc u2")
    for name, code in FROZEN_MSG_TYPES.items():
        if bridle.MSG_TYPE.get(name) != code:
            errors.append(f"frozen: msg_type {name} must stay 0x{code:02X}")
    cases = _body_types()
    for name in FROZEN_EMPTY_BODY:
        if name in cases:
            errors.append(f"frozen: {name} must keep an empty body")
    for msg, expected in FROZEN_LEADING_FIELDS.items():
        seq = ksy["types"][cases[msg]]["seq"]
        got = [(f["id"], f.get("type")) for f in seq[:len(expected)]]
        if got != expected:
            errors.append(f"frozen: {msg} must start with {expected}, has {got}")
    for name, code in FROZEN_ERROR_CODES.items():
        if bridle.ERROR_CODE.get(name) != code:
            errors.append(f"frozen: error code {name} must stay {code}")
    check_loader(errors)
    check_structure(errors)

    version = bridle.PROTO_VERSION
    scenarios_version = str(yaml.safe_load((SPEC / "scenarios.yaml").read_text())["protocol"])
    if scenarios_version != version:
        errors.append(f"scenarios.yaml protocol {scenarios_version} != {version}")
    package_version = tomllib.loads((SPEC / "pyproject.toml").read_text())["project"]["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", package_version):
        errors.append(f"pyproject.toml version {package_version!r} must be major.minor.patch")
    elif package_version.rsplit(".", 1)[0] != version:
        errors.append(f"pyproject.toml version {package_version} must start with the protocol version {version} "
                      "(the patch number is free)")

    check_migration(errors)

    markers = [f"{where}.{e['id']}" for where, entries in _all_entries() for e in entries
               if "-since" in e or "-deprecated" in e]
    if bridle.PROTO_MAJOR == 0 and markers:
        errors.append(f"version {version} is a development version: -since/-deprecated start at 1.0 ({markers})")
    for where, entries in _all_entries():
        for e in entries:
            since = e.get("-since")
            if since is not None and tuple(map(int, str(since).split("."))) > (bridle.PROTO_MAJOR, bridle.PROTO_MINOR):
                errors.append(f"{where}.{e['id']}: -since {since} is newer than the protocol ({version})")


def check_loader(errors: list[str]) -> None:
    """What a loader serves is unchanged (SPECIFICATION.md §3.3, §10.3), and the commands of its block are the loader's:
    the marker and block, the messages and their layouts, the error codes, the info ids and the image header; every
    command in the block names who answers it, and no command outside it is the loader's alone."""
    ksy = bridle.KSY
    loader = ksy["meta"].get("-loader", {})
    if [int(v) for v in loader.get("block", [])] != FROZEN_LOADER_BLOCK:
        errors.append(f"frozen: the loader's block of command types must stay {FROZEN_LOADER_BLOCK}")
    if loader.get("proto_major") != FROZEN_LOADER_PROTO_MAJOR:
        errors.append(f"frozen: the loader's proto_major must stay {FROZEN_LOADER_PROTO_MAJOR}")
    cases = _body_types()
    for name, code in FROZEN_LOADER_MSG_TYPES.items():
        if bridle.MSG_TYPE.get(name) != code:
            errors.append(f"frozen: msg_type {name} must stay 0x{code:02X}")
    for name in FROZEN_LOADER_EMPTY_BODY:
        if name in cases:
            errors.append(f"frozen: {name} must keep an empty body")
    for msg, type_name in FROZEN_LOADER_BODY_TYPES.items():
        if cases.get(msg) != type_name:
            errors.append(f"frozen: {msg} must keep its body type {type_name}")
    for type_name, expected in FROZEN_LOADER_FIELDS.items():
        got = [(f["id"], f.get("type")) for f in ksy["types"].get(type_name, {}).get("seq", [])]
        if got != expected:
            errors.append(f"frozen: {type_name} must be {expected}, has {got}")
    header = {f["id"]: f for f in ksy["types"].get("image_header", {}).get("seq", [])}
    for field, size in FROZEN_IMAGE_SIZES.items():
        if field != "magic" and header.get(field, {}).get("size") != size:
            errors.append(f"frozen: image_header.{field} must stay {size} bytes")
    if header.get("magic", {}).get("contents") != FROZEN_IMAGE_MAGIC:
        errors.append(f"frozen: the image header's magic must stay {FROZEN_IMAGE_MAGIC}")
    if ksy["types"].get("enter_loader", {}).get("seq", [{}])[0].get("contents") != FROZEN_LOADER_MAGIC:
        errors.append(f"frozen: the magic of enter_loader must stay {FROZEN_LOADER_MAGIC}")
    expected = next((f for f in ksy["types"].get("error", {}).get("seq", []) if f["id"] == "expected_offset"), {})
    if expected.get("if") != FROZEN_EXPECTED_OFFSET_IF:
        errors.append(f"frozen: error.expected_offset must stay present exactly when {FROZEN_EXPECTED_OFFSET_IF}")
    ready = {f["id"]: f for f in ksy["types"].get("ready", {}).get("seq", [])}
    for field in ("mcu", "caps"):
        if ready.get(field, {}).get("if") != FROZEN_READY_LOADER_ABSENT_IF:
            errors.append(f"frozen: ready.{field} must be there exactly when {FROZEN_READY_LOADER_ABSENT_IF} "
                          "(a loader sends neither)")
    if [int(v) for v in loader.get("max_reply_ms", [])] != FROZEN_LOADER_REPLY_LIMIT_MS:
        errors.append(f"frozen: the loader's max_reply_ms must stay within {FROZEN_LOADER_REPLY_LIMIT_MS}")
    tlv = ksy["types"].get("info_tlv", {}).get("seq", [])
    frame = [(f["id"], f.get("type") if f["id"] != "value" else f.get("size")) for f in tlv]
    if frame != FROZEN_INFO_TLV_FRAME:
        errors.append(f"frozen: info_tlv must stay {FROZEN_INFO_TLV_FRAME} (id, len, a value of len bytes), has {frame}")
    if next((f for f in ksy["types"].get("ready", {}).get("seq", []) if f["id"] == "info"), {}).get("repeat") != "eos":
        errors.append("frozen: ready.info must stay info TLVs to the end of the body (repeat: eos)")
    info_cases = next((f for f in tlv if f["id"] == "value"), {}).get("type", {}).get("cases", {})
    for name, type_name in FROZEN_LOADER_INFO_VALUES.items():
        if info_cases.get(f"info_id::{name}") != type_name:
            errors.append(f"frozen: info {name} must keep its value layout {type_name}")
    roles = {entry["id"]: entry.get("-answered-by", "application") for entry in bridle._enum_entries("msg_type").values()}
    for name, who in FROZEN_ANSWERED_BY.items():
        if roles.get(name) != who:
            errors.append(f"frozen: {name} must stay answered by {who}")
    for name, code in FROZEN_LOADER_ERROR_CODES.items():
        if bridle.ERROR_CODE.get(name) != code:
            errors.append(f"frozen: error code {name} must stay {code}")
    for name, code in FROZEN_LOADER_INFO.items():
        if bridle.INFO_ID.get(name) != code:
            errors.append(f"frozen: info id {name} must stay 0x{code:02X}")
    low, high = bridle.LOADER_BLOCK
    for code, entry in bridle._enum_entries("msg_type").items():
        if not bridle.is_command(code):
            continue
        key = entry.get("-answered-by")
        if key not in (None, "application", "loader", "both"):
            errors.append(f"command {entry['id']}: -answered-by {key!r} is not application, loader or both")
        in_block = low <= code <= high
        if key == "loader" and not in_block:
            errors.append(f"command {entry['id']} is answered by a loader only, so its type 0x{code:02X} must lie in the "
                          f"loader's block 0x{low:02X}-0x{high:02X}")
        if in_block and entry["id"] not in FROZEN_LOADER_MSG_TYPES:
            errors.append(f"command {entry['id']} lies in the loader's block, whose messages are frozen "
                          "(SPECIFICATION.md §10.3): a new one is a new revision of the loader protocol")
        if key == "both" and entry["id"] != "hello":
            errors.append(f"command {entry['id']}: only `hello` is answered by application and loader alike")
    if ksy["meta"].get("-protocol-version") and bridle.PROTO_MAJOR == bridle.LOADER_PROTO_MAJOR:
        errors.append("the loader's proto_major 255 is the marker of a loader, not a protocol version")


def check_migration(errors: list[str]) -> None:
    """Every protocol release ships the step into it, or declares that none is possible (SPECIFICATION.md §10.5)."""
    from bridle import migrate, session

    meta, version = bridle.KSY["meta"], bridle.PROTO_VERSION
    frm, none, reason = meta.get("-migration-from"), meta.get("-migration"), meta.get("-migration-reason")
    steps_in = sorted(pair for pair in migrate.STEPS if pair[1] == version)
    if (frm is None) == (none is None):
        errors.append("meta: give exactly one of -migration-from (the version the migration step into this "
                      "version comes from) and -migration: none (with -migration-reason)")
    elif frm is not None:
        if steps_in != [(str(frm), version)]:
            errors.append(f"meta: -migration-from {frm} needs exactly the step {frm}->{version} in migrate.py, "
                          f"which registers {[f'{a}->{b}' for a, b in steps_in] or 'none'} into {version}")
    else:
        if none != "none":
            errors.append(f"meta: -migration must be 'none', not {none!r}")
        if not isinstance(reason, str) or not reason.strip():
            errors.append("meta: -migration: none needs a -migration-reason")
        if steps_in:
            errors.append(f"meta: -migration: none, but migrate.py registers a step into {version}")
    for a, b in migrate.STEPS:
        if not (migrate.VERSION_RE.match(a) and migrate.VERSION_RE.match(b)):
            errors.append(f"migrate.py: step {a}->{b} is not major.minor")
        elif session.version_tuple(a) >= session.version_tuple(b) or \
                session.version_tuple(b) > (bridle.PROTO_MAJOR, bridle.PROTO_MINOR):
            errors.append(f"migrate.py: step {a}->{b} must go forward and stop at or before {version}")
    for rule, since in session.RULE_SINCE.items():
        if session.version_tuple(since) > (bridle.PROTO_MAJOR, bridle.PROTO_MINOR):
            errors.append(f"session.py: rule {rule} is since {since}, newer than the protocol ({version})")


# `ready` carries one radio descriptor per radio; the size bound below is checked for a board with this many
# (SPECIFICATION.md §4 "Radio descriptor").
LARGEST_BOARD_RADIOS = 2


def _range_text(kind: str) -> str:
    lo, hi = bridle.RANGES[kind]
    return f"0x{lo:02X}-0x{hi:02X}"


def check_structure(errors: list[str]) -> None:
    """Message ranges, replies, retired codes, profile keys and string bounds, all read from the .ksy."""
    ksy, cases = bridle.KSY, _body_types()
    for name, code in sorted(bridle.MSG_TYPE.items()):
        type_name = cases.get(name)
        starts_with_cmd_seq = bool(type_name) and ksy["types"][type_name]["seq"][0]["id"] == "cmd_seq"
        if bridle.is_reply(code) and type_name and not starts_with_cmd_seq:
            errors.append(f"msg_type {name} (0x{code:02X}) is in the reply range {_range_text('reply')}, so its body "
                          "must start with cmd_seq")
        if not bridle.is_reply(code) and starts_with_cmd_seq:
            errors.append(f"msg_type {name} (0x{code:02X}) starts with cmd_seq but is outside the reply range "
                          f"{_range_text('reply')}")
        if (bridle.is_reply(code) or bridle.is_event(code)) and not type_name:
            errors.append(f"msg_type {name} (0x{code:02X}) has no body type")
    entries = bridle._enum_entries("msg_type")
    for code, entry in entries.items():
        if bridle.is_command(code):
            replies = entry.get("-replies")
            if not replies:
                errors.append(f"command {entry['id']} has no -replies")
                continue
            if len(replies) != 1:
                errors.append(f"command {entry['id']} names {len(replies)} replies in -replies; the spec gives each "
                              "command exactly one besides `error`")
            for reply in replies:
                if not bridle.is_reply(bridle.MSG_TYPE.get(reply, 0)):
                    errors.append(f"command {entry['id']}: -replies names {reply!r}, which is not a reply")
        elif "-replies" in entry:
            errors.append(f"{entry['id']}: -replies belongs to commands only")
    for code in bridle.RETIRED_MSG_TYPES:
        if code in bridle.MSG_TYPE.values():
            errors.append(f"retired msg_type 0x{code:02X} appears in enum msg_type")
    for code in bridle.RETIRED_PARAM_IDS:
        if code in bridle.PARAM_ID.values():
            errors.append(f"retired param_id 0x{code:02X} appears in enum param_id")
    placeholders = {i for i, f in enumerate(bridle._bit_fields("radio_caps")) if f["id"].startswith(bridle.RETIRED_BIT_PREFIX)}
    if placeholders != bridle.RETIRED_RADIO_CAP_BITS:
        errors.append(f"meta -retired radio_cap {sorted(bridle.RETIRED_RADIO_CAP_BITS)} must be exactly the "
                      f"`{bridle.RETIRED_BIT_PREFIX}<n>` placeholders of radio_caps, which are at {sorted(placeholders)}")
    stages, crcs = bridle._enum("rx_stage"), bridle._enum("fcs_state")
    for entry in bridle._enum_entries("phy_profile").values():
        for key in ("-events", "-then-rx-turnaround-us", "-rx-on-latency-us", "-tx-latency-us", "-preamble"):  # -get-rssi-reply-us below
            if key not in entry:
                errors.append(f"phy_profile {entry['id']} lacks {key}")
        if set(entry.get("-tx-latency-us", {"plain": 0, "cca": 0})) != {"plain", "cca"}:
            errors.append(f"phy_profile {entry['id']}: -tx-latency-us must be {{plain, cca}}")
        for ref in entry.get("-events", []):
            message, _, value = ref.partition(".")
            known = {"rx_start": stages, "rx_frame": crcs}.get(message, {} if not value else None)
            if not bridle.is_event(bridle.MSG_TYPE.get(message, 0)) or (value and (known is None or value not in known)) \
                    or (not value and message in ("rx_start", "rx_frame")):
                errors.append(f"phy_profile {entry['id']}: -events entry {ref!r} does not resolve")
        if "-get-rssi-reply-us" not in entry:
            errors.append(f"phy_profile {entry['id']} lacks -get-rssi-reply-us (a figure in µs, or "
                          f"'{bridle.RSSI_REPLY_PENDING}' until it is measured, which tools/release.py refuses)")
        else:
            try:
                bridle.rssi_reply_bound_us(entry)
            except ValueError as exc:
                errors.append(str(exc))
        pre = entry.get("-preamble", {})
        if set(pre) != {"standard_bytes", "per_packet"}:
            errors.append(f"phy_profile {entry['id']}: -preamble must be {{standard_bytes, per_packet}}")
    check_ready_bound(errors)


def check_ready_bound(errors: list[str]) -> None:
    """fw_version and board state their -max-bytes, and the largest `ready` they allow fits one message."""
    from bridle import cpp_gen
    info = {e["id"]: e for e in bridle._enum_entries("info_id").values()}
    limits = {}
    for name in ("fw_version", "board"):
        limits[name] = info[name].get("-max-bytes")
        if not isinstance(limits[name], int) or limits[name] <= 0:
            errors.append(f"info {name} must state its -max-bytes (SPECIFICATION.md §4)")
    if not all(isinstance(v, int) for v in limits.values()):
        return
    tlv_header = 2  # id u8 · len u8
    largest = (cpp_gen._fixed_body_bytes("ready") + tlv_header + limits["fw_version"] + tlv_header + limits["board"]
               + LARGEST_BOARD_RADIOS * (tlv_header + cpp_gen._fixed_body_bytes("radio_descriptor"))
               + 2 * (tlv_header + 1))  # event_queue_depth and reset_cause, one byte each
    if largest > bridle.MAX_DECODED - 4:
        errors.append(f"a `ready` with {LARGEST_BOARD_RADIOS} radios and strings at their -max-bytes is {largest} "
                      f"bytes, over the {bridle.MAX_DECODED - 4}-byte body (SPECIFICATION.md §2.2)")


def _all_entries():
    """(where, [entries]) for every enum and flags type: the places -since/-deprecated may appear."""
    for name in bridle.KSY["enums"]:
        yield f"enum {name}", list(bridle._enum_entries(name).values())
    for name, t in bridle.KSY["types"].items():
        if t.get("seq") and all(f.get("type") == "b1" for f in t["seq"] if f["id"] != "reserved"):
            yield f"flags {name}", [f for f in t["seq"] if f["id"] != "reserved"]


# === Behaviour scenarios ===

OQPSK_US_PER_BYTE = 32          # 250 kb/s
OQPSK_SHR_BYTES = 5             # 4-byte preamble + SFD
OQPSK_OVERHEAD_BYTES = 5 + 1 + 2  # SHR + PHR + FCS


def _body_types() -> dict[str, str]:
    body = next(f for f in bridle.KSY["seq"] if f["id"] == "body")
    return {k.split("::")[1]: v for k, v in body["type"]["cases"].items()}


def _conformance_ids() -> set[str]:
    return {check["id"] for check in bridle.conformance_checks()}


def check_conformance_list(errors: list[str]) -> None:
    """conformance.yaml validates against its schema and lists each check once."""
    data = yaml.safe_load((SPEC / "conformance.yaml").read_text(encoding="utf-8"))
    schema = yaml.safe_load((SPEC / "conformance.schema.yaml").read_text(encoding="utf-8"))
    try:
        jsonschema.validate(data, schema)
    except jsonschema.ValidationError as exc:
        errors.append(f"conformance.yaml: {exc.message} (at {'/'.join(str(p) for p in exc.absolute_path)})")
        return
    ids = [check["id"] for check in data["checks"]]
    for check_id in sorted({i for i in ids if ids.count(i) > 1}):
        errors.append(f"conformance.yaml lists {check_id} more than once")


def _check_event_fields(where: str, msg: str, fields: dict, errors: list[str]) -> None:
    """Every field name exists in the message's .ksy body type; enum-typed values are known names."""
    type_name = _body_types().get(msg)
    seq = bridle.KSY["types"][type_name]["seq"] if type_name else []
    by_id = {f["id"]: f for f in seq}
    for key, value in fields.items():
        if key not in by_id:
            errors.append(f"{where}: {msg} has no field {key!r} in the .ksy")
        elif "enum" in by_id[key] and value not in bridle._enum(by_id[key]["enum"]):
            errors.append(f"{where}: {msg}.{key} = {value!r} is not in enum {by_id[key]['enum']}")


def _gfsk_us(n_bytes: int, bitrate: int) -> float:
    return n_bytes * 8 * 1e6 / bitrate


def _setup_param(sc: dict, param: str):
    """The value the scenario's setup gives a radio param, or None."""
    return next((p["value"] for m in sc["setup"] if m["msg_type"] == "set_params"
                 for p in m["fields"]["params"] if p["id"] == param), None)


def _check_gfsk_transmissions(sc: dict, errors: list[str]) -> None:
    """Every `gfsk_raw` expect_air agrees with the `tx` that causes it and with the setup: the sync
    word and the payload are the configured and the sent ones, the preamble is the requested one (or
    the profile's standard one for 0), and the `tx_done` deadline is not earlier than the frame's airtime
    after the command, so a scenario cannot ask for a transmission that ends before it could."""
    bitrate, sync_word = _setup_param(sc, "bitrate_bps"), _setup_param(sc, "sync_word")
    default_preamble = next(e["-preamble"]["standard_bytes"] for e in bridle._enum_entries("phy_profile").values()
                            if e["id"] == "gfsk_raw")
    hosts = [st for st in sc["steps"] if st.get("host", {}).get("msg_type") == "tx"]
    for i, st in enumerate(sc["steps"]):
        expect = st.get("expect_air")
        if expect is None or "preamble_bytes" not in expect:
            continue
        at = f"{sc['name']} step {i}"
        cause = max((h for h in hosts if h["t_us"] <= st.get("t_us", h["t_us"]) and h["host"]["fields"]["freq_hz"] == expect["freq_hz"]),
                    key=lambda h: h["t_us"], default=None)
        if cause is None or bitrate is None:
            errors.append(f"{at}: a gfsk_raw expect_air needs the tx that causes it and a bitrate_bps in setup")
            continue
        sent = cause["host"]["fields"]
        if expect.get("sync_hex") != sync_word:
            errors.append(f"{at}: sync_hex is not the configured sync_word")
        if expect.get("payload_hex") != sent.get("payload"):
            errors.append(f"{at}: payload_hex is not the payload of the tx at {cause['t_us']} µs")
        if expect["preamble_bytes"] != (sent.get("preamble_bytes") or default_preamble):
            errors.append(f"{at}: preamble_bytes is not what the tx at {cause['t_us']} µs asks for")
        airtime = _gfsk_us(expect["preamble_bytes"] + len(sync_word or "") // 2 + len(sent["payload"]) // 2, bitrate)
        done = next((e for e in sc["steps"] if e.get("expect", {}).get("msg_type") == "tx_done"
                     and e["expect"]["fields"].get("cmd_seq") == cause["host"]["seq"]), None)
        if done is not None and done["t_us"] < cause["t_us"] + airtime:
            errors.append(f"{at}: tx_done is due before the frame's {airtime:.0f} µs airtime has passed")


def _check_out_of_range_details(sc: dict, errors: list[str]) -> None:
    """An expected `out_of_range` to a command other than set_params names a field the command has (SPECIFICATION.md
    section 2.2), by index in the .ksy: a hand-written literal cannot drift from the layout."""
    hosts = {st["host"]["seq"]: st["host"]["msg_type"] for st in sc["steps"] if "host" in st}
    for i, st in enumerate(sc["steps"]):
        ev = st.get("expect", {})
        fields = ev.get("fields", {})
        command = hosts.get(fields.get("cmd_seq"))
        if ev.get("msg_type") != "error" or fields.get("code") != "out_of_range" or command in (None, "set_params"):
            continue
        layout = bridle.KSY["types"][_body_types()[command]]["seq"]
        valid = {n for n, field in enumerate(layout) if field["id"] != "reserved"}
        if fields.get("detail") not in valid:
            errors.append(f"{sc['name']} step {i}: out_of_range detail {fields.get('detail')} is no field index of "
                          f"{command} (one of {sorted(valid)})")


def _check_start_bound(sc: dict, errors: list[str]) -> None:
    """A `..._listens_within_the_start_bound` scenario starts its frame one microsecond after the profile's `rx_on`
    start latency, counted from the `rx_on` command: a co-processor that listens later misses it."""
    if not sc["name"].endswith("listens_within_the_start_bound"):
        return
    bound = next(e["-rx-on-latency-us"] for e in bridle._enum_entries("phy_profile").values() if e["id"] == sc["profile"])
    command = next((st for st in sc["steps"] if st.get("host", {}).get("msg_type") == "rx_on"), None)
    frame = next((st for st in sc["steps"] if "air" in st), None)
    if command is None or frame is None or frame["t_us"] != command["t_us"] + bound + 1:
        errors.append(f"{sc['name']}: its frame must start 1 µs after the rx_on start latency ({bound} µs) of the "
                      "rx_on command")


def _check_rssi_deadlines(sc: dict, errors: list[str]) -> None:
    """A scenario's deadline for an `rssi` reply is what the example allows, never shorter than the profile's stated
    `get_rssi` reply bound (SPECIFICATION.md §4 and §12): a scenario must not ask for a faster reply than the bound promises.
    A bound that is still pending constrains nothing; a scenario for `any` profile or for two is held to the largest."""
    names = {sc["profile"], *sc.get("requires_profiles", [])} - {"any"}
    bounds = []
    for entry in bridle._enum_entries("phy_profile").values():
        if names and entry["id"] not in names:
            continue
        try:
            bound = bridle.rssi_reply_bound_us(entry)
        except (KeyError, ValueError):
            continue  # check_structure() reports a missing or malformed bound
        if bound is not None:
            bounds.append(bound)
    if not bounds:
        return
    bound = max(bounds)
    asked = {st["host"]["seq"]: st["t_us"] for st in sc["steps"] if st.get("host", {}).get("msg_type") == "get_rssi"}
    for st in sc["steps"]:
        ev = st.get("expect", {})
        if ev.get("msg_type") != "rssi" or ev["fields"].get("cmd_seq") not in asked:
            continue
        allowed = st["t_us"] - asked[ev["fields"]["cmd_seq"]]
        if allowed < bound:
            errors.append(f"{sc['name']}: the rssi reply to get_rssi seq {ev['fields']['cmd_seq']} has a deadline "
                          f"{allowed} µs after the command, shorter than the profile's get_rssi reply bound "
                          f"({bound} µs)")


def _check_loader_scenario(sc: dict, errors: list[str]) -> None:
    """A scenario with a loader in it states what it needs and sends images that mean what the scenario says: its
    `requires_device_caps` name device capabilities of the .ksy; it declares `replaces_application` exactly when a
    `fw_begin` is acked; and the application a scenario sends in `fw_data` chunks has the length and SHA-256 of the
    header of its `fw_begin` where `fw_end` is acked, and has not where `fw_end` is answered `error(bad_hash)`."""
    for cap in sc.get("requires_device_caps", []):
        if cap not in bridle.DEVICE_CAPS_BITS:
            errors.append(f"{sc['name']}: requires_device_caps names {cap!r}, which is no device capability of the .ksy")
    replies = {st["expect"]["fields"].get("cmd_seq"): st["expect"] for st in sc["steps"] if "expect" in st
               and st["expect"]["msg_type"] in ("ack", "error")}
    hosts = sorted((st for st in sc["steps"] if "host" in st), key=lambda st: st["t_us"])
    begun, stored, replaced = None, {}, False
    for st in hosts:
        msg, seq, fields = st["host"]["msg_type"], st["host"]["seq"], st["host"]["fields"]
        reply = replies.get(seq, {})
        accepted = reply.get("msg_type") == "ack"
        if msg == "fw_begin" and accepted:
            begun, stored, replaced = fields, {}, True
        elif msg == "fw_data" and accepted and begun is not None:
            stored[fields["offset"]] = bytes.fromhex(fields["data"])
        elif msg == "fw_end" and begun is not None:
            body = b"".join(stored[at] for at in sorted(stored))
            matches = len(body) == begun["body_bytes"] and hashlib.sha256(body).hexdigest() == begun["sha256"]
            code = reply.get("fields", {}).get("code")
            if accepted and not matches:
                errors.append(f"{sc['name']}: fw_end seq {seq} is acked, but the data sent is not the application "
                              "the header of its fw_begin states (length and SHA-256)")
            if code == "bad_hash" and matches:
                errors.append(f"{sc['name']}: fw_end seq {seq} is answered bad_hash, but the data sent is the "
                              "application the header states")
    if replaced != bool(sc.get("replaces_application")):
        errors.append(f"{sc['name']}: replaces_application must be true exactly when a fw_begin is acked")


def check_scenarios(errors: list[str], data: dict | None = None) -> int:
    """scenarios.yaml (or `data`, a parsed copy a test has mutated): schema, encodable commands, known
    event fields, consistent air timing."""
    if data is None:
        data = yaml.safe_load((SPEC / "scenarios.yaml").read_text())
    schema = yaml.safe_load((SPEC / "scenarios.schema.yaml").read_text())
    jsonschema.validate(data, schema)
    # The schema cannot read the .ksy, so its hand-written profile lists are checked against it here.
    profiles = {e["id"] for e in bridle._enum_entries("phy_profile").values()}
    listed = {"profile": set(schema["properties"]["scenarios"]["items"]["properties"]["profile"]["enum"]) - {"any"},
              "requires_profiles": set(schema["properties"]["scenarios"]["items"]["properties"]["requires_profiles"]
                                       ["items"]["enum"])}
    for key, names in listed.items():
        if names != profiles:
            errors.append(f"scenarios.schema.yaml: `{key}` lists {sorted(names)}, the .ksy defines {sorted(profiles)}")
    known_checks = _conformance_ids()
    names = [s["name"] for s in data["scenarios"]]
    for dup in sorted({n for n in names if names.count(n) > 1}):
        errors.append(f"scenario name {dup!r} used twice")
    for sc in data["scenarios"]:
        where = sc["name"]
        for check in sc["covers"]:
            if check not in known_checks:
                errors.append(f"{where}: covers unknown conformance check {check}")
        bitrate = _setup_param(sc, "bitrate_bps")
        _check_gfsk_transmissions(sc, errors)
        _check_out_of_range_details(sc, errors)
        _check_start_bound(sc, errors)
        _check_rssi_deadlines(sc, errors)
        _check_loader_scenario(sc, errors)
        ids = {st["id"] for st in sc["steps"] if "id" in st}
        commands = list(sc["setup"]) + [st["host"] for st in sc["steps"] if "host" in st]
        for m in commands:
            code = bridle.MSG_TYPE.get(m["msg_type"])
            if code is None or not bridle.is_command(code):
                errors.append(f"{where}: {m['msg_type']!r} is not a host command")
                continue
            _check_event_fields(where, m["msg_type"], m["fields"], errors)
            try:
                bridle.frame(code, m.get("seq", 1), bridle.encode_body(m["msg_type"], m["fields"]))
            except (KeyError, ValueError, TypeError, struct.error) as exc:
                errors.append(f"{where}: {m['msg_type']} does not encode: {exc!r}")
        good_fcs_payloads = set()
        last_stimulus = last_deadline = 0
        for i, st in enumerate(sc["steps"]):
            at = f"{where} step {i}"
            if any(k in st for k in ("reset", "host", "air")):
                if st["t_us"] < last_stimulus:
                    errors.append(f"{at}: stimuli must be listed in time order")
                last_stimulus = st["t_us"]
            if "expect" in st:
                ev = st["expect"]
                if bridle.is_command(bridle.MSG_TYPE.get(ev["msg_type"], 0)):
                    errors.append(f"{at}: {ev['msg_type']!r} is not a co-processor event")
                _check_event_fields(at, ev["msg_type"], ev["fields"], errors)
                if st["t_us"] < last_deadline:
                    errors.append(f"{at}: expectations are listed in emission order, so deadlines must not decrease")
                last_deadline = st["t_us"]
                if st.get("not_before_us", 0) > st["t_us"]:
                    errors.append(f"{at}: not_before_us after the deadline")
                if "count" in ev and ev["count"]["min"] > ev["count"]["max"]:
                    errors.append(f"{at}: count min > max")
                payload = ev["fields"].get("payload")
                if ev["msg_type"] == "rx_frame" and payload and ev["fields"].get("fcs") == "ok" and sc["profile"] != "gfsk_raw":
                    if payload not in good_fcs_payloads:
                        errors.append(f"{at}: rx payload is not an air frame's PSDU + FCS from this scenario")
            if "at" in st and st["at"]["step"] not in ids:
                errors.append(f"{at}: at.step {st['at']['step']!r} names no step")
            if "air" in st:
                air, t = st["air"], st["t_us"]
                if "psdu_hex" in air:
                    n = len(air["psdu_hex"]) // 2
                    if n + 2 > 127:
                        errors.append(f"{at}: PSDU longer than 802.15.4 allows")
                    if air.get("sync_us") != t + OQPSK_US_PER_BYTE * OQPSK_SHR_BYTES:
                        errors.append(f"{at}: sync_us must be t_us + {OQPSK_US_PER_BYTE * OQPSK_SHR_BYTES}")
                    if air["end_us"] != t + OQPSK_US_PER_BYTE * (n + OQPSK_OVERHEAD_BYTES):
                        errors.append(f"{at}: end_us must be t_us + {OQPSK_US_PER_BYTE} µs × (PSDU + {OQPSK_OVERHEAD_BYTES})")
                    if air.get("fcs", "good") == "good":
                        psdu = bytes.fromhex(air["psdu_hex"])
                        good_fcs_payloads.add((psdu + struct.pack("<H", bridle.crc16_kermit(psdu))).hex())
                else:
                    if bitrate is None or "preamble_bytes" not in air:
                        errors.append(f"{at}: a gfsk_raw air frame needs preamble_bytes and a bitrate_bps in setup")
                        continue
                    sync = len(air.get("sync_hex", "")) // 2
                    pay = len(air.get("payload_hex", "")) // 2
                    if "sync_us" in air and abs(air["sync_us"] - t - _gfsk_us(air["preamble_bytes"] + sync, bitrate)) > 1:
                        errors.append(f"{at}: sync_us does not match the preamble and sync airtime")
                    if abs(air["end_us"] - t - _gfsk_us(air["preamble_bytes"] + sync + pay, bitrate)) > 1:
                        errors.append(f"{at}: end_us does not match the frame's airtime")
    return len(data["scenarios"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ksy-python", type=Path)
    args = ap.parse_args()
    if args.ksy_python is None:
        ksc = shutil.which("ksc") or shutil.which("kaitai-struct-compiler")
        if ksc is None:
            print("kaitai-struct-compiler not found on PATH; install the Kaitai Struct compiler 0.11 (Java release) or pass --ksy-python DIR")
            return 2
        args.ksy_python = Path(tempfile.mkdtemp(prefix="bridle_ksy_"))
        subprocess.run([ksc, "-t", "python", "--read-write", "--outdir", str(args.ksy_python),
                        str(SPEC / "bridle.ksy")], check=True)

    text = (SPEC / "vectors.yaml").read_text()
    data = yaml.safe_load(text)
    jsonschema.validate(data, yaml.safe_load((SPEC / "vectors.schema.yaml").read_text()))

    errors: list[str] = []
    if text != bridle.vectors_yaml():
        errors.append("vectors.yaml is stale or hand-edited: regenerate with `make gen`")
    if json.loads(json.dumps(bridle.build_vectors())) != data:
        errors.append("JSON copy would differ from vectors.yaml")

    check_single_source(errors)
    check_versioning(errors)
    check_conformance_list(errors)
    n_scenarios = check_scenarios(errors)
    parser = load_parser(args.ksy_python)
    for vec in data["vectors"]:
        wire = bytes.fromhex(vec["wire_hex"])
        if not vec["valid"]:
            try:
                bridle.deframe(wire[:-1] if wire.endswith(b"\x00") else wire)
                errors.append(f"{vec['name']}: invalid vector was accepted")
            except ValueError:
                pass
            continue
        decoded = bytes.fromhex(vec["decoded_hex"])
        msg_type, seq, body = bridle.deframe(wire[:-1])
        if bytes([msg_type, seq]) + body != decoded[:-2]:
            errors.append(f"{vec['name']}: wire does not deframe to decoded_hex")
        # Read explicitly: a read-write parser never reads from its constructor.
        msg = parser(KaitaiStream(BytesIO(decoded)))
        if hasattr(msg, "_write"):
            msg._read()
        if hasattr(msg, "_write"):  # parser generated with --read-write: the layout also encodes
            stream = KaitaiStream(BytesIO(bytearray(len(decoded))))
            msg._write(stream)
            if stream.to_byte_array() != decoded:
                errors.append(f"{vec['name']}: Kaitai writes different bytes than it parsed")
        if to_plain(msg.msg_type) != vec["msg_type"]:
            errors.append(f"{vec['name']}: msg_type {to_plain(msg.msg_type)} != {vec['msg_type']}")
        if msg.seq != vec["seq"]:
            errors.append(f"{vec['name']}: seq {msg.seq} != {vec['seq']}")
        if vec["fields"]:
            compare(vec["fields"], msg.body, vec["name"], errors)

    for e in errors:
        print("FAIL", e)
    print(f"{len(data['vectors'])} vectors, {n_scenarios} scenarios, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
