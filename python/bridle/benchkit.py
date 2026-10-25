#!/usr/bin/env python3
"""The pieces every hand-driven bench tool for a Bridle co-processor shares: open the link, reset and
boot the co-processor, set its 802.15.4 radio up as a host does, and keep the conversation as a trace.

The bench tools of a co-processor firmware and of a host are built on it, so the bring-up
and the trace writer exist once. The commands and the framing are `conformance.py`'s and `bridle.py`'s;
nothing is written again here. A failure raises BenchError, which a tool's `main()` turns into its exit
message. Dependencies: PyYAML (through `conformance`), and pyserial for `--port`.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import bridle
from . import conformance

BOOT_TIMEOUT_S = 20.0  # a USB co-processor that resets re-enumerates first: seconds, and more under WSL2's usbipd
TRACE_PART_HEX = 256  # spec §12.1: a message longer than 128 bytes is split into parts of this many hex digits
DEFAULT_BAUD = 1_000_000
KEEP_ALIVE_S = 25.0  # a command at least this often keeps the host link (spec §2.1, §7: the limit is 30 s)


class BenchError(Exception):
    """The co-processor did not do what the tool needs; the message says what, for the person at the bench."""


# === The trace ===

def trace_lines(recording: list[dict]) -> list[str]:
    """The trace (spec §12.1) of a peer's recording: `[bridle] <dir> <ms> <hex>`, a long message split into
    numbered parts."""
    lines = []
    for message in recording:
        direction = ">" if message["dir"] == "host_to_coproc" else "<"
        text = message["hex"]
        parts = [text[i:i + TRACE_PART_HEX] for i in range(0, len(text), TRACE_PART_HEX)] or [""]
        for k, part in enumerate(parts, 1):
            prefix = f"{k}/{len(parts)} " if len(parts) > 1 else ""
            lines.append(f"[bridle] {direction} {message['host_ms']} {prefix}{part}")
    return lines


def free_trace_path(path: Path) -> Path:
    """`path` when no file has that name, else the first of `<stem>-2<suffix>`, `<stem>-3<suffix>`, ... that
    is free: a run never overwrites the trace of an earlier one."""
    candidate, number = path, 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
        number += 1
    return candidate


def write_trace(path: Path, recording: list[dict], out=None) -> Path:
    """Write the recording as a trace that `bridle-session check` can lint, under the first free name from
    `path` on (`free_trace_path`), say which on `out` (default stderr) and return it."""
    path = free_trace_path(path)
    path.write_text("\n".join(trace_lines(recording)) + "\n")
    print(f"trace written to {path}", file=out or sys.stderr)
    return path


# === The link ===

def add_link_arguments(parser: argparse.ArgumentParser) -> None:
    """The arguments that say which co-processor to talk to and where to keep the conversation."""
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--port", help="the co-processor's serial port")
    target.add_argument("--exec", nargs=argparse.REMAINDER, dest="exec_argv",
                        help="a program that speaks Bridle on its stdin and stdout (the simulator); takes the rest of the line")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    parser.add_argument("--trace", type=Path, help="write the conversation as a trace (spec §12.1)")
    parser.add_argument("--no-reset", action="store_true", help="ask `hello` instead of resetting the co-processor")


def open_peer(args: argparse.Namespace) -> conformance.Peer:
    """The Peer for `--port` or `--exec`."""
    if args.exec_argv:
        return conformance.Peer(conformance.ProcessLink(args.exec_argv))
    return conformance.Peer(conformance.SerialLink(args.port, args.baud))


# === Boot and set-up ===

def describe_ready(ready: conformance.Message) -> str:
    """One line on what a `ready` says: firmware, board, chip, protocol and why the co-processor booted."""
    info = {item["id"]: item["value"] for item in ready.fields["info"] if item["id"] != "radio"}
    return (f"ready: {info.get('fw_version')} on {info.get('board')}, chip {ready.fields['chip_id']}, "
            f"protocol {ready.fields['proto_major']}.{ready.fields['proto_minor']}, reset cause {info.get('reset_cause')}")


def check_version(ready: conformance.Message) -> None:
    """Raise BenchError naming both versions when the host rule of spec §10.2 does not accept the `ready`."""
    theirs = (ready.fields["proto_major"], ready.fields["proto_minor"])
    if not bridle.version_accepted((bridle.PROTO_MAJOR, bridle.PROTO_MINOR), theirs):
        raise BenchError(f"the co-processor speaks protocol {theirs[0]}.{theirs[1]}, this tool {bridle.PROTO_VERSION}: "
                         "use the tool of the co-processor's release, or update the firmware")


def keep_alive(peer: conformance.Peer) -> bool:
    """Call it from a long wait (a listen loop): sends `get_stats` when no command has gone out for KEEP_ALIVE_S,
    so the co-processor's host link is not taken over by another host (spec §2.1, §7). True when it sent one; the
    `stats` reply arrives like any other message."""
    now = peer.clock()
    if peer.last_command_at is not None and now - peer.last_command_at < KEEP_ALIVE_S:
        return False
    peer.send("get_stats", {"reset_after_read": False})
    return True


def boot_ready(peer: conformance.Peer, reset: bool = True, timeout_s: float = BOOT_TIMEOUT_S) -> conformance.Message:
    """Reset the co-processor (or, without `reset`, only ask it `hello`) and return the `ready` it answers
    with. Raises BenchError when none arrives, or when the one that arrives is not the reset's."""
    peer.drain()
    if reset:
        try:
            conformance.claim_link(peer)  # only a `hello` takes a co-processor another tool has let go of (spec §2.1)
        except conformance.LinkInUse as in_use:
            raise BenchError(str(in_use)) from None
    peer.send("soft_reset" if reset else "hello", {})
    try:
        ready = (conformance.wait_boot_ready(peer, timeout_s) if reset
                 else peer.wait_for(timeout_s, lambda m: m.name == "ready"))
    except conformance.CheckFailed as failed:
        raise BenchError(str(failed)) from None
    if ready is None:
        raise BenchError(f"no ready within {timeout_s:.0f} s of the {'reset' if reset else 'hello'}")
    check_version(ready)
    return ready


def radio_of(ready: conformance.Message) -> dict:
    """The descriptor of the first radio in a `ready` that offers 802.15.4."""
    radios = [item["value"] for item in ready.fields["info"] if item["id"] == "radio"]
    radio = next((r for r in radios if r["profiles"].get("ieee802154_oqpsk_250k")), None)
    if radio is None:
        raise BenchError("no radio offers ieee802154_oqpsk_250k")
    return radio


def refuse_on_error(command: str, errors: list[conformance.Message]) -> None:
    """Raise BenchError with the reason when `command` was answered with an error."""
    if errors:
        raise BenchError(f"{command} refused: {errors[0].fields['code']} (detail {errors[0].fields['detail']})")


def set_up(peer: conformance.Peer, radio: dict, sfd: int, freq_hz: int, *, listen: bool,
           event_mask: dict[str, bool]) -> None:
    """Configure the radio as an io-homecontrol host does (spec vector `set_params_io2g4`, but with `sfd`), set the
    device-wide `event_mask` (the bits named True) and, when `listen`, receive on `freq_hz`."""
    params = [{**p, "value": sfd} if p["id"] == "sfd" else p for p in conformance._vector("set_params_io2g4")["params"]]
    for scope, scope_params in ((radio["radio"], params),
                                (bridle.DEVICE_SCOPE, [{"id": "event_mask", "value": event_mask}])):
        ack, errors = peer.request("set_params", {"radio": scope, "params": scope_params}, "params_ack")
        if ack is None or errors:
            raise BenchError(f"set_params refused: {[e.fields for e in errors] or 'no answer'}")
    # `rx_on` carries the frequency, so it is the whole of "tune and receive"; a bench that only transmits
    # leaves the radio idle (its `tx` names its own frequency).
    if listen:
        ack, errors = peer.request("rx_on", {"radio": radio["radio"], "freq_hz": freq_hz, "force": False}, "ack", 0.5)
        refuse_on_error("rx_on", errors)
        if ack is None:
            raise BenchError("rx_on was not acknowledged")
