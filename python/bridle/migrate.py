"""Migrate a session recording to a later protocol version (README.md §12.1 "Recordings across versions").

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
                                   "with a note on what it pinned (README.md §12.1)")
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
        f["proto_minor"] = 6
        reencode(msg)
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
        f["proto_minor"] = 7
        reencode(msg)
    retarget_header(recording, "0.6", "0.7")


RETIRED_IN_0_8_PARAMS = {"antenna": 0x05, "fem_mode": 0x06}  # the param ids README.md §10.1 retired in 0.8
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
                                   "(README.md §12.1)")
    for index, msg in enumerate(recording["messages"]):
        f = msg["fields"]
        if msg["msg_type"] in ("set_params", "params_ack"):
            for param in f.get("params", f.get("applied", [])):
                if param["id"] in RETIRED_IN_0_8_PARAMS or param["id"] in RETIRED_IN_0_8_PARAMS.values():
                    raise MigrationRefused(f"message {index}: a {msg['msg_type']} carries the param {param['id']!r}, "
                                           "which 0.8 retired; the recording pins a 0.7 behaviour, so re-record it or "
                                           "retire it with a note on what it pinned (README.md §12.1)")
        if msg["msg_type"] != "ready":
            continue
        for info in f["info"]:
            caps = info["value"].get("caps", {}) if info["id"] == "radio" else {}
            retired = [name for name in RETIRED_IN_0_8_CAPS if caps.get(name)]
            if retired:
                raise MigrationRefused(f"message {index}: a radio descriptor sets the capability {retired[0]}, which 0.8 "
                                       "retired; re-record the recording or retire it with a note on what it pinned "
                                       "(README.md §12.1)")
        if (f["proto_major"], f["proto_minor"]) != (0, 7):
            raise MigrationRefused(f"message {index}: a ready reports protocol {f['proto_major']}.{f['proto_minor']}, "
                                   "not 0.7; the recording is not a 0.7 conversation")
        f["proto_minor"] = 8
        reencode(msg)
    retarget_header(recording, "0.7", "0.8")


def load_text(path: Path) -> tuple[dict, bytes]:
    """(recording, the file's bytes)."""
    raw = path.read_bytes()
    return yaml.safe_load(raw.decode("utf-8")), raw
