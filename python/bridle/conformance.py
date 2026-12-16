#!/usr/bin/env python3
"""Bridle conformance runner (SPECIFICATION.md §11 and §12).

    bridle-conformance --port /dev/ttyACM0 [--baud 1000000]   a co-processor on a serial port
    bridle-conformance --port DUT --ref-port REF [--port2 DUT2]
                                                          the same, with a second co-processor on REF as
                                                          the reference radio: every air-side check runs
                                                          on hardware; --port2 is the DUT's second link
                                                          (C7)
    bridle-conformance --exec CMD [ARG...]                    a co-processor as a subprocess speaking
                                                          Bridle on its stdin/stdout (a simulator)
    bridle-conformance --sim CMD [ARG...]                     a simulated co-processor run in lockstep over
                                                          its control channel (SPECIFICATION.md §11.1): it
                                                          drives the air too, so every check and
                                                          scenario that needs air runs
    bridle-conformance --offline                              only the checks that need no co-processor

    bridle-conformance --port DUT --ref-cmd COMMAND           an external transmitter that holds a carrier: the runner
                                                          calls COMMAND FREQ_HZ start (returns once the carrier is on
                                                          the air) and COMMAND FREQ_HZ stop; with --ref-port it gives the
                                                          carrier of the checks the reference radio cannot (F10;
                                                          F8 with --watch-cmd)
    bridle-conformance --port DUT --ref-cmd COMMAND --watch-cmd COMMAND
                                                          an external watcher of the co-processor's transmissions:
                                                          COMMAND FREQ_HZ start (returns once it listens) and
                                                          COMMAND FREQ_HZ stop (prints what it saw); it stands in for
                                                          a reference radio that receives gfsk_raw in F8

Options: --path-loss-db N (with --ref-port: the bench's loss between the two radios, so a level asked
of the reference radio is the level the co-processor hears; default 40; --frame-level-dbm N: the level
frames are sent at when a check names none, default the strongest the reference radio can make), --checks C1,C5 (default: all), --scenarios NAME,... (default: all), --slack-ms N (link
latency allowed on top of every scenario deadline, default 20; 0 under --sim), --expect FILE
(compare the results with an expected-results file and fail on any difference), --release-build
(the co-processor is a release build: check C8 also requires that it sends no `info` or `debug`
log).

Runs every check of conformance.yaml (SPECIFICATION.md §11) and every scenario of scenarios.yaml that the link can
drive, and prints one line per check and scenario: PASS, FAIL with the reason, or SKIP with the
reason (most often: the check needs a reference radio on the air, which --sim and --ref-port provide;
the scenarios with air traffic need frames placed to the µs, which only --sim does).
Exit 0 when nothing failed.

Framing, codes and field names all come from bridle.py; the check list comes from conformance.yaml.
Dependencies: PyYAML, and pyserial for --port.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import json
import math
import os
import random
import re
import select
import shlex
import subprocess
import sys
import time
from collections.abc import Container
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ._data import data_path
from . import air
from . import bridle
from . import session



def profile_entry(profile: str) -> dict:
    """The .ksy `phy_profile` entry of a profile: what every radio with it does (`-events`,
    `-then-rx-turnaround-us`, `-preamble`)."""
    return next(e for e in bridle._enum_entries("phy_profile").values() if e["id"] == profile)


IEEE_154, GFSK = "ieee802154_oqpsk_250k", "gfsk_raw"
BOOT_TIMEOUT_S = 2.0  # C1: `ready` within 2 s of a reset (--boot-timeout-s: longer, for a USB port that re-enumerates)
# How long a check waits for an answer when it checks what the answer says, not how fast it came.
# A deadline the spec sets (§7's 100 ms for `stats`) is asserted by its scenario, against each
# message's arrival time, so a busy test machine cannot turn a slow stub into a content failure.
ANSWER_TIMEOUT_S = 1.0
EXTRA_REPLY_WINDOW_S = 0.1  # after the first reply, how long to keep listening for a second one
DEFAULT_SLACK_MS = 20


# === Link layer ===

class Link:
    """A byte stream to a co-processor. Subclasses provide write() and read(); a link with a clock of
    its own (a simulator) provides now() and read_timed() instead."""

    settle_s = 0.05  # how long Peer.drain waits for stragglers; a lockstep link has none
    held = False     # the host is not reading (hold())
    can_reopen = False  # reopen() works: a port that went deaf can be opened again
    can_close_port = False  # close_port()/open_port() work: the host can drop DTR and raise it again (spec §2.1)
    port_losses = 0     # how often the port went away on its own (a USB co-processor that resets re-enumerates)

    def reopen(self) -> None:
        """Close and open the link again (only where can_reopen)."""
        raise NotImplementedError

    def close_port(self) -> None:
        """The host closes the port, as a PC tool does when it exits (only where can_close_port)."""
        raise NotImplementedError

    def open_port(self) -> None:
        """The host opens the port again (only where can_close_port)."""
        raise NotImplementedError

    def write(self, data: bytes) -> None:
        raise NotImplementedError

    def read(self, timeout_s: float) -> bytes:
        """Whatever arrived within `timeout_s` (possibly nothing)."""
        raise NotImplementedError

    def now(self) -> float:
        """The link's clock in seconds: the time of an arrival is read from it."""
        return time.monotonic()

    def read_timed(self, timeout_s: float) -> list[tuple[float, bytes]]:
        """What arrived within `timeout_s`, as (arrival time, bytes) chunks in order."""
        if self.held:
            time.sleep(max(timeout_s, 0))  # not draining: the bytes stay where they are
            return []
        data = self.read(timeout_s)
        return [(self.now(), data)] if data else []

    def hold(self, on: bool) -> None:
        """The host stops (or resumes) draining the link, as a busy host does (checks C4, C8)."""
        self.held = on

    def close(self) -> None:
        pass


class SerialLink(Link):
    """A co-processor on a serial port (UART adapter or USB CDC-ACM).

    A USB co-processor that resets (`soft_reset`) drops off the bus and comes back, and the port
    goes with it, for a second natively and for several under WSL2's usbipd. A read or write that
    finds the port gone closes it and opens it again, for up to `reconnect_s`; what the
    co-processor wrote while nobody had the port open waits in its own queue (spec §6) and arrives
    after the reopen. Name the port by its `/dev/serial/by-id/` path, which survives the renumbering.
    """

    REOPEN_PAUSE_S = 0.3  # between the two opens of a reconnect
    RESUME_PAUSE_S = 0.5  # after DTR is raised again by hold(False): a co-processor may wait up to 300 ms before it writes
    can_reopen = True

    def __init__(self, port: str, baud: int, reconnect_s: float = 30.0, usb: bool = True):
        """`usb`: the co-processor's side of the port is its USB binding, not a UART behind an adapter."""
        import serial  # only --port needs pyserial
        self._serial = serial
        self.name, self.baud, self.reconnect_s, self.usb = port, baud, reconnect_s, usb
        self.closed_by_host = False  # close_port() was called and open_port() not yet
        self.port = serial.Serial(port, baud, timeout=0)

    def _reconnect(self) -> None:
        try:
            self.port.close()
        except (self._serial.SerialException, OSError):
            pass
        deadline = time.monotonic() + self.reconnect_s
        while True:
            try:
                self.port = self._serial.Serial(self.name, self.baud, timeout=0)
                break
            except (self._serial.SerialException, OSError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.2)
        # The first open after the device came back is sometimes deaf in one direction (what the host
        # writes never arrives, though what the device writes does; seen under WSL2's usbipd-win), and a
        # second open always works: close and open once more. It also makes the co-processor, which saw
        # DTR drop and rise, send its boot `ready` again.
        time.sleep(self.REOPEN_PAUSE_S)
        self.port.close()
        self.port = self._serial.Serial(self.name, self.baud, timeout=0)

    def reopen(self) -> None:
        """Close the port and open it again. After a co-processor's USB device has come back, the first
        open of its port is sometimes deaf (seen under WSL2's usbipd-win: nothing arrives, not even the
        answer to a command), and a second open works: the DTR drop and rise also makes the co-processor
        send its boot `ready` again (it does so whenever a host opens the port before speaking)."""
        self._reconnect()

    def write(self, data: bytes) -> None:
        if self.closed_by_host:
            raise RuntimeError(f"{self.name} is closed (close_port()); open_port() first")
        try:
            self.port.write(data)
        except (self._serial.SerialException, OSError):
            self.port_losses += 1
            self._reconnect()
            self.port.write(data)

    def read(self, timeout_s: float) -> bytes:
        deadline = time.monotonic() + timeout_s
        if self.closed_by_host:  # a closed port is not reopened behind the caller's back
            time.sleep(max(timeout_s, 0))
            return b""
        while True:
            try:
                data = self.port.read(4096)
            except (self._serial.SerialException, OSError):
                self.port_losses += 1
                self._reconnect()
                return b""  # the deadline may have passed while the port was away: the caller decides
            if data or time.monotonic() >= deadline:
                return data
            time.sleep(0.0005)

    def hold(self, on: bool) -> None:
        """The host stops (or resumes) draining the link. Not reading is not enough for a real port: the
        operating system goes on taking what the co-processor writes. DTR low with RTS high is what tells a USB
        co-processor that nobody listens, so its output queues up (checks C4, C8); both low would be a close,
        which releases the host link (spec §2.1). A UART has no such lines, and the checks that need them cannot run
        on one."""
        super().hold(on)
        try:
            self.port.rts = True
            self.port.dtr = not on
        except (self._serial.SerialException, OSError):
            return
        if not on:
            time.sleep(self.RESUME_PAUSE_S)  # a USB co-processor waits a moment after DTR rises before it writes

    def close(self) -> None:
        self.port.close()

    def close_port(self) -> None:
        self.port.close()  # DTR and RTS drop with the close
        self.closed_by_host = True

    def open_port(self) -> None:
        self.port = self._serial.Serial(self.name, self.baud, timeout=0)
        self.closed_by_host = False

    @property
    def can_close_port(self) -> bool:  # only a close of the co-processor's USB port is a signal it sees
        return self.usb


class ProcessLink(Link):
    """A co-processor running as a subprocess, speaking Bridle on its stdin and stdout."""

    def __init__(self, argv: list[str]):
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)

    def write(self, data: bytes) -> None:
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def read(self, timeout_s: float) -> bytes:
        ready, _, _ = select.select([self.proc.stdout], [], [], max(timeout_s, 0))
        return os.read(self.proc.stdout.fileno(), 4096) if ready else b""

    def close(self) -> None:
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()


class SimLink(Link):
    """One Bridle link of a simulated co-processor run in lockstep: reading advances the simulation
    instead of sleeping, and every frame carries the simulated time it was written at."""

    settle_s = 0.0

    def __init__(self, sim: air.SimSession, index: int):
        self.sim, self.index = sim, index

    def write(self, data: bytes) -> None:
        self.sim.write(self.index, data)

    def now(self) -> float:
        return self.sim.now_us() / 1e6

    def read_timed(self, timeout_s: float) -> list[tuple[float, bytes]]:
        if timeout_s > 0 and not self.sim.pending(self.index):
            self.sim.advance(math.ceil(timeout_s * 1e6), stop=True)  # until the first frame, or the timeout
        # The simulator reports each message decoded, with the delimiters it wrote in front of it: the stream is rebuilt.
        return [(t_us / 1e6, bridle.DELIMITER * lead + bridle.cobs_encode(decoded) + bridle.DELIMITER)
                for t_us, decoded, lead in self.sim.frames(self.index)]

    def hold(self, on: bool) -> None:
        self.sim.hold(self.index, on)

    @property
    def can_close_port(self) -> bool:
        return self.index == 1  # the simulator's link 1 is USB-like (SPECIFICATION.md §11.1)

    def close_port(self) -> None:
        self.sim.link_close(self.index)

    def open_port(self) -> None:
        self.sim.link_open(self.index)


@dataclass
class Message:
    name: str | int
    seq: int
    fields: dict
    at: float  # the link's clock when it was deframed
    delimited: bool = True  # a 0x00 of its own stood in front of it (spec §2.2), the one that ends a previous frame not counted


class Peer:
    """Bridle messages over a Link: commands out, events in, framing by bridle.py. Time is the
    link's clock, so a simulator's lockstep time serves the deadlines and stamps like a wall clock.
    Every message that passes is also kept in `recording`, in the form the session linter reads."""

    def __init__(self, link: Link):
        self.link = link
        self.clock = link.now
        self.deframer = bridle.StreamDeframer()
        self.frames_read = 0  # valid messages deframed since the link was opened
        self.undelimited: list[tuple[str | int, int]] = []  # (name, seq) of each that came without a delimiter of its own
        self.inbox: list[Message] = []
        self.previous_was_message = False  # the frame before the one being read was a valid message
        self.recording: list[dict] = []
        self.next_seq = 1
        self.bad_frames = 0
        self.last_command_at: float | None = None  # the link's clock when the last command went out (SPECIFICATION.md §7)

    def _record(self, direction: str, decoded: bytes, msg: str | int, seq: int, fields: dict, at: float) -> None:
        if isinstance(msg, str):
            self.recording.append({"dir": direction, "host_ms": int(at * 1000), "hex": decoded.hex(),
                                   "msg_type": msg, "seq": seq, "fields": fields})

    def take_seq(self, avoid: Container[int] = ()) -> int:
        """The next automatic seq (1..255, never 0) that is not in `avoid`; the counter moves past it."""
        for _ in range(255):
            seq, self.next_seq = self.next_seq, self.next_seq % 255 + 1
            if seq not in avoid:
                return seq
        raise ValueError("every seq 1..255 is taken")

    def send(self, msg: str, fields: dict, seq: int | None = None) -> int:
        """Send a command; returns its seq (never 0)."""
        if seq is None:
            seq = self.take_seq()
        decoded, wire = bridle.frame(bridle.MSG_TYPE[msg], seq, bridle.encode_body(msg, fields))
        self.last_command_at = self.clock()
        self._record("host_to_coproc", decoded, msg, seq, fields, self.last_command_at)
        self.link.write(bridle.link_bytes(wire))
        return seq

    def send_raw(self, wire: bytes) -> None:
        """Write `wire` as it is, adding no leading delimiter: for the bytes a check makes invalid on purpose, and for a
        frame whose body send() would refuse to encode (the caller adds `link_bytes()`)."""
        self.link.write(wire)

    def _pump(self, timeout_s: float) -> None:
        for at, data in self.link.read_timed(timeout_s):
            for zeros, chunk in self.deframer.feed(data):
                # A frame that follows a message has that message's own delimiter in front of it: its leading
                # delimiter is the second. After noise or at the start of the stream one is all there is to see.
                delimited = zeros >= 1 + self.previous_was_message
                self.previous_was_message = False
                try:
                    decoded = bridle.cobs_decode(chunk)
                    name, seq, fields = bridle.decode_message(decoded)
                except (ValueError, KeyError):
                    self.bad_frames += 1
                    continue
                self.previous_was_message = True
                self.frames_read += 1
                if not delimited:
                    self.undelimited.append((name, seq))
                self.inbox.append(Message(name, seq, fields, at, delimited))
                self._record("coproc_to_host", decoded, name, seq, fields, at)

    def poll(self) -> None:
        """Take in what has arrived, without waiting (and without letting simulated time pass)."""
        self._pump(0)

    def take(self) -> list[Message]:
        """Every event received so far, removed from the inbox."""
        self.poll()
        events, self.inbox = self.inbox, []
        return events

    def receive(self, timeout_s: float) -> Message | None:
        """The next event, waiting at most `timeout_s`."""
        deadline = self.clock() + timeout_s
        while not self.inbox:
            left = deadline - self.clock()
            if left <= 0:
                return None
            self._pump(left)
        return self.inbox.pop(0)

    def wait_for(self, timeout_s: float, predicate) -> Message | None:
        """The first event matching `predicate`, dropping the ones before it."""
        deadline = self.clock() + timeout_s
        while (msg := self.receive(max(deadline - self.clock(), 0))) is not None:
            if predicate(msg):
                return msg
        return None

    def request(self, msg: str, fields: dict, reply: str | None,
                timeout_s: float = ANSWER_TIMEOUT_S) -> tuple[Message | None, list[Message]]:
        """Send a command and collect its replies: (the `reply` message, every error answering it).
        With `reply` None, collect errors only, until a short window after the first one."""
        seq = self.send(msg, fields)
        errors, deadline = [], self.clock() + timeout_s
        while (got := self.receive(max(deadline - self.clock(), 0))) is not None:
            if got.fields.get("cmd_seq") != seq:
                continue
            if got.name == reply:
                return got, errors
            if got.name == "error":
                if reply is None and not errors:
                    deadline = self.clock() + EXTRA_REPLY_WINDOW_S
                errors.append(got)
        return None, errors

    def pause(self, seconds: float) -> None:
        """Let `seconds` of the link's clock pass, keeping what arrives in the inbox."""
        deadline = self.clock() + seconds
        while (left := deadline - self.clock()) > 0:
            self._pump(left)

    def drain(self, quiet_s: float | None = None) -> None:
        """Discard what arrives until the link has been quiet for `quiet_s` (the link's own default)."""
        quiet_s = self.link.settle_s if quiet_s is None else quiet_s
        while self.receive(quiet_s) is not None:
            pass


REOPEN_AFTER_S = 3.0  # how long a USB port may stay silent after a reset before it is opened again
LINK_PROBES = 3  # how often wait_boot_ready() asks `hello` of a reopened port before it gives up


RESET_CAUSE_SOFT = "soft"  # `reset_cause` after a `soft_reset` command (spec §4)


def _reset_cause(ready: Message) -> str | None:
    """The `reset_cause` info of a `ready`, None when it carries none."""
    return next((item["value"] for item in ready.fields["info"] if item["id"] == "reset_cause"), None)


def claim_link(peer: Peer) -> None:
    """Say `hello` before any other command on a port just opened, as spec §2.1 asks of a host: after a USB host
    closed its port, or after the host link fell silent for 60 s, only a `hello` takes the co-processor, and a
    `soft_reset` sent first would be refused. Raises LinkInUse when another link holds it. No answer at all is left
    to the caller: a port that is deaf after opening is reopened by wait_boot_ready()."""
    reply, errors = peer.request("hello", {}, "ready")
    if reply is None and [e.fields["code"] for e in errors] == ["link_in_use"]:
        raise LinkInUse("the co-processor is in use on another link (error link_in_use): it is freed when that "
                        "link's USB port closes, when that link sends no command for 60 s, or by a reset")


def wait_boot_ready(peer: Peer, timeout_s: float, accepted_causes: tuple[str, ...] = (RESET_CAUSE_SOFT,)):
    """The boot `ready` of a co-processor that was just sent `soft_reset`, waiting at most `timeout_s`.

    On a link that can reopen its port (SerialLink), a port that stays silent for REOPEN_AFTER_S is
    reopened and waited on again, and a `ready` that did arrive is followed by a `hello`: the port can hear
    the co-processor and still be deaf the other way (see SerialLink.reopen()), and the next command would
    then vanish.

    A `ready` proves the reset only when its `reset_cause` is one of `accepted_causes`. Anything else is the
    boot `ready` of an earlier reset, which waited in the port's buffer while the `soft_reset` was lost: the
    command is sent once more (the port has just proved that it carries commands), and a second `ready` with
    another cause raises CheckFailed naming it. A reset by a reset line gives cause `pin`, so a caller that
    resets that way passes ("pin",).
    """
    deadline = peer.clock() + timeout_s
    link = peer.link
    resent = False
    while True:
        left = deadline - peer.clock()
        if left <= 0:
            return None
        got = peer.wait_for(min(left, REOPEN_AFTER_S) if link.can_reopen else left, lambda m: m.name == "ready")
        if got is None and link.can_reopen:
            link.reopen()
            continue
        if got is None:
            return None
        if link.can_reopen and not _link_answers(peer):
            continue  # the port heard the `ready` but its commands do not arrive: the reopen inside _link_answers() restarted it
        cause = _reset_cause(got)
        if cause in accepted_causes:
            return got
        if resent:
            raise CheckFailed(f"the `ready` after `soft_reset` says reset_cause {cause}, not {' or '.join(accepted_causes)}: "
                              "the co-processor did not reset")
        resent = True
        peer.send("soft_reset", {})


def _link_answers(peer: Peer) -> bool:
    """True when a `hello` is answered; reopens the port and asks again when it is not (up to LINK_PROBES times)."""
    for _ in range(LINK_PROBES):
        reply, _ = peer.request("hello", {}, "ready", ANSWER_TIMEOUT_S)
        if reply is not None:
            return True
        peer.link.reopen()
    return False


# === Checks (SPECIFICATION.md §11) ===

class CheckFailed(Exception):
    pass


class LinkInUse(CheckFailed):
    """The co-processor answers `hello` with error(link_in_use): another link holds it (spec §2.1)."""


class Skip(Exception):
    """The check does not apply to this co-processor; the message says why."""


def _require(condition: bool, text: str) -> None:
    if not condition:
        raise CheckFailed(text)


# === The reference radio on hardware ===

class AirLimit(Skip):
    """What the check asks of the air is more than this bench's reference radio can do: the check
    is skipped, with the reason. It says nothing about the co-processor under test."""


@dataclass
class _Shot:
    """One `tx` command for the reference radio: a frame, or a strobe train ending in a main frame."""
    freq_hz: int
    psdus: list[bytes]  # every frame; the last is the main frame
    main_us: float  # when the main frame starts, on the driver's clock
    spacing_us: float = 0.0  # between strobe frames
    main_gap_us: float = 0.0  # from the last strobe frame to the main frame
    level_dbm: int = air.DEFAULT_LEVEL_DBM
    sfd: int = air.IO_SFD
    fcs_bad: bool = False
    carrier: bool = False  # a carrier: never weaker than asked

    @property
    def first_us(self) -> float:
        """When the first frame starts: the main frame's start less the strobe in front of it."""
        return self.main_us - ((len(self.psdus) - 2) * self.spacing_us + self.main_gap_us if len(self.psdus) > 1 else 0)

    @property
    def end_us(self) -> float:
        """When the last bit of the main frame is on the air."""
        return air.frame_times(self.main_us, len(self.psdus[-1]))[2]


class RefRadioAirDriver(air.AirDriver):
    """The air of a bench with a second co-processor as the reference radio (SPECIFICATION.md §11, §12).

    The reference radio is any Bridle co-processor with an 802.15.4 radio that offers `strobe` and
    `at_time`, on its own link (`ref`). The driver runs its radio at the I/O SFD, listening on
    channel 20 with every frame reported, and turns the `AirDriver` calls into Bridle commands:

    - **Clocks.** The driver's clock is the reference radio's `t_us`, extended to 64 bits, estimated
      from the host clock and corrected by every timestamp the reference radio sends (the smallest
      latency seen wins). The co-processor under test has a clock of its own; sync() ties the two with
      a frame the reference radio sends and the co-processor receives, so to_air_us() and
      to_device_us() are as exact as the two radios' SFD timestamps, a few µs.
    - **Frames.** `send()` becomes a `tx` with `t_main_start_us`, one at a time: the reference radio
      refuses a `tx` while it transmits, so frames closer than SEQUENTIAL_SPACING_US cannot follow each
      other. `send_series()` sends such a train as one `tx` with a strobe, which is what a train is.
      The frames go out at the SFD they ask for (the radio has one SFD for both directions, so it
      listens with the wrong one for as long as the frame takes to go out); a corrupted FCS needs the
      reference radio's development-build param `0x80` (`test_fcs_xor`).
    - **Reception.** `transmissions()` lists the frames the reference radio received, on channel 20
      only, so a transmission on another channel is not seen.
    - **Level.** The reference radio's transmit power is the level asked for plus the bench's path loss
      (`path_loss_db`, measured once with the co-processor's `get_rssi`), clamped to its range and raised to
      the next step the radio has: a frame is never weaker than asked, so it is not drowned by other
      traffic on the band, and a carrier is not below the threshold it must beat. `power_overshoot_db` says
      how much stronger than asked the last one was; a check that bounds a level from above allows for it.

    A request the reference radio cannot place (a frame sooner than its command can reach it, two
    frames closer than it can follow, a train too long for its `at_time` limits) raises AirLimit, which
    skips the check with the reason.
    """

    sends_gfsk = hears_gfsk = False  # its radio is 802.15.4
    carrier_attempts = 3  # a train of frames has a gap of a few percent: a clear-channel check may land in one
    min_lead_us = 30_000  # a command's round trip plus the reference radio's own 1 ms minimum, with room
    latency_slack_us = 60_000  # the links' latency, both ways (tens of ms under WSL2's usbipd): what a check allows where it
    # waits for a report to arrive or asks for a bound a few µs tight

    COMMAND_LEAD_US = 8_000  # the least a frame may be ahead of the clock when its `tx` is sent
    SEQUENTIAL_SPACING_US = 8_000  # the least gap between one frame's end and the next frame's start
    DISPATCH_AHEAD_US = 500_000  # a `tx` is sent this long before its first frame (the radio takes 1.1 s)
    # A `tx` is not sent earlier than this before its main frame. The command arrives after it is sent, and the clock
    # estimate lags the radio's clock by the link delay of its samples, so both only shorten the lead; the 100 ms
    # inside the `at_time` limit cover an estimate that runs ahead (the host clock drifts by a percent between samples).
    MAIN_AHEAD_MAX_US = bridle.AT_TIME_MAX_US - 100_000
    # The window a long train leaves for its dispatch, besides COMMAND_LEAD_US: it absorbs the power and SFD
    # `set_params` round trips sent before the `tx`, and a pump that comes late.
    DISPATCH_SLACK_US = 50_000
    STROBE_FRAMES_MAX = 1024  # `tx.strobe.count`
    STROBE_TEMPLATE_MAX = 32  # bytes of `tx.strobe.template`
    CARRIER_TEMPLATE = bytes([0xA5]) * 32
    CARRIER_RAMP_US = 60  # added to a frame's airtime for the strobe period: ramp-up and margin
    CLOCK_TOLERANCE_US = 10_000  # how far the clock estimate may be off: see transmissions()
    CARRIER_START_MARGIN_US = 20_000  # the train starts this much later than the clock estimate says, at worst
    DEFAULT_PATH_LOSS_DB = 40
    SAMPLE_AGE_S = 0.6  # a timestamp older than this no longer counts: the host clock drifts (a percent under WSL2)
    REFRESH_S = 0.25  # the clock is refreshed from the reference radio's `uptime_ms` when its newest sample is this old

    def __init__(self, ref: Peer, *, clock=time.monotonic, sleep=time.sleep, path_loss_db: int = DEFAULT_PATH_LOSS_DB,
                 frame_level_dbm: int | None = None):
        self.ref, self.clock, self.sleep, self.path_loss_db = ref, clock, sleep, path_loss_db
        self._frame_level_dbm = frame_level_dbm
        self.radio = 0
        self.tx_power_range = (-40, 8)
        self.strobe_min_gap_us = 0  # the reference radio's `strobe_min_gap_us`: the least gap its strobe slots keep
        self._offsets: collections.deque[tuple[float, float]] = collections.deque(maxlen=64)  # (host s, t_us - host µs)
        self._uptime_to_t_us = 0.0  # reference t_us minus its `uptime_ms` * 1000, found at configure()
        self._stats_seq: int | None = None  # a `get_stats` sent for the clock and not yet answered
        self._pending: list[_Shot] = []
        self._inflight: tuple[int, _Shot | None] | None = None
        self._heard: list[air.AirFrame] = []
        self._replies: dict[int, Message] = {}  # the answer to each command: its `params_ack` or `tx_done`
        self._refused: dict[int, Message] = {}  # the first `error` that answered each command
        self._errors: list[str] = []
        self._sfd = air.IO_SFD
        self._power_want: int | None = None  # the power last asked for
        self.power_overshoot_db = 0  # see air.AirDriver
        self._fcs_corruption: bool | None = None  # whether the reference radio takes param 0x80
        self._fcs_armed = False  # param 0x80 is set for the next frame, ahead of its dispatch
        self._device_offset: int | None = None  # reference t_us minus the co-processor's, mod 2^32

    @property
    def default_level_dbm(self) -> int:
        """The level frames are sent at when a check gives none: as strong as the reference radio can make them
        (its highest power less the path loss), unless `frame_level_dbm` names one. A bench is about delivery, not
        about level, and a weak frame is lost under the other traffic on the band: at -55 dBm 1 to 1.5 percent of
        the frames on 2425 MHz were, at -27 dBm 0.03 percent."""
        if self._frame_level_dbm is not None:
            return self._frame_level_dbm
        return self.tx_power_range[1] - self.path_loss_db

    # === Clock ===

    def _host_us(self) -> float:
        return self.clock() * 1e6

    def now_us(self) -> float:
        if not self._offsets:
            raise AirLimit("the reference radio's clock is not known yet: configure() was not called")
        return self._host_us() + self._clock_offset()

    def _extend(self, t32: int) -> float:
        """A 32-bit `t_us` as the nearest instant to now on the 64-bit clock (as it is, before the clock is known)."""
        if not self._offsets:
            return float(t32)
        now = self.now_us()
        return float(t32 + round((now - t32) / air.U32) * air.U32)

    def _clock_offset(self) -> float:
        """Reference t_us minus host µs: the largest of the recent samples (the one with the least link delay
        in it), or the newest when none is recent."""
        recent = [o for h, o in self._offsets if self.clock() - h <= self.SAMPLE_AGE_S]
        return max(recent) if recent else self._offsets[-1][1]

    def _note(self, t_ref_us: float, host_s: float) -> None:
        """A reference-radio timestamp that was received at host time `host_s`: a clock sample."""
        self._offsets.append((host_s, t_ref_us - host_s * 1e6))

    def _refresh_clock(self) -> None:
        """Ask the reference radio for its `uptime_ms` when the newest clock sample is old: the host clock
        (which the estimate extrapolates between samples) is not trusted for long."""
        if self._stats_seq is None and self._offsets and self.clock() - self._offsets[-1][0] >= self.REFRESH_S:
            self._stats_seq = self._command("get_stats", {"reset_after_read": False})

    def sleep_us(self, us: float) -> None:
        deadline = self.clock() + max(us, 0) / 1e6
        while True:
            self.pump()
            left = deadline - self.clock()
            if left <= 0:
                return
            self.sleep(min(left, 0.001))

    # === The reference radio's link ===

    def pump(self) -> None:
        """Take in what the reference radio sent, and send what is due. The runner calls it whenever
        it waits, so the reference radio's link is read as fast as the co-processor's."""
        self._ingest()
        self._refresh_clock()
        self._dispatch()
        if self._errors:
            raise AirLimit(self._errors.pop(0))

    def _ingest(self) -> None:
        """Read the reference radio's link and handle what arrived."""
        self.ref.poll()
        for msg in self.ref.take():
            self._on_ref(msg)

    @staticmethod
    @contextlib.contextmanager
    def _refusals_as_limits(what: str):
        """An error from the reference radio to a command for `what` is a limit of the bench, not a failure of the
        co-processor under test: it skips the check with the reason."""
        try:
            yield
        except _RefRefused as refused:
            raise AirLimit(f"the reference radio refused {what}: {refused.error.fields['code']}") from None

    def _on_ref(self, msg: Message) -> None:
        f = msg.fields
        if msg.name == "rx_frame":
            t = self._extend(f["t_sync_us"])
            psdu = bytes.fromhex(f["payload"])
            start, sync, end = air.frame_times(t - air.SYNC_US, len(psdu) - air.FCS_BYTES)
            self._heard.append(air.AirFrame(f["freq_hz"], start, sync, end, self._sfd, psdu))
            self._note(t, msg.at)
        elif msg.name == "stats":
            if f["cmd_seq"] == self._stats_seq:  # the clock's own request: the uptime is a clock sample
                self._stats_seq = None
                self._note(f["uptime_ms"] * 1000.0 + self._uptime_to_t_us, msg.at)
            else:
                self._replies[f["cmd_seq"]] = msg
        elif msg.name in ("tx_done", "params_ack", "ack", "error"):
            if msg.name == "error":
                self._refused.setdefault(f["cmd_seq"], msg)  # an error is the command's one reply
            else:
                self._replies[f["cmd_seq"]] = msg
            if msg.name == "tx_done":
                self._note(self._extend(f["t_main_end_us"]), msg.at)
            if self._inflight is not None and f["cmd_seq"] == self._inflight[0]:
                shot = self._inflight[1]
                self._inflight = None
                if msg.name == "error":
                    self._errors.append(f"the reference radio refused a tx: {f['code']} {f['detail']}")
                elif shot is not None and shot.sfd != air.IO_SFD:
                    self._set_param(self._sfd_param(air.IO_SFD))  # listen with the I/O SFD again
                    self._sfd = air.IO_SFD

    def _command(self, msg: str, fields: dict) -> int:
        """Send a command to the reference radio; returns its seq. The link's seq wraps after 255 commands, and a reply
        or refusal nobody collected (a dispatched `tx`'s `tx_done`, a stats refresh) would otherwise answer the command
        that reuses its seq, so what is held under the new seq is dropped here, where every command is sent."""
        seq = self.ref.send(msg, fields)
        self._replies.pop(seq, None)
        self._refused.pop(seq, None)
        return seq

    def _call(self, msg: str, fields: dict, reply: str, timeout_s: float = ANSWER_TIMEOUT_S) -> Message:
        """Send a command to the reference radio and wait for its `reply`, passing everything else that
        arrives meanwhile on to _on_ref(). Raises _RefRefused when an error answered it: every command
        gets exactly one reply, so an error ends the wait."""
        seq = self._command(msg, fields)
        deadline = self.clock() + timeout_s
        while seq not in self._replies and seq not in self._refused:
            self._ingest()
            if self.clock() > deadline:
                raise AirLimit(f"the reference radio did not answer {msg} within {timeout_s} s")
            if seq not in self._replies and seq not in self._refused:
                self.sleep(0.0005)
        got, refused = self._replies.pop(seq, None), self._refused.pop(seq, None)
        if refused is not None:
            raise _RefRefused(refused)
        _require(got.name == reply, f"the reference radio answered {msg} with {got.name}, not {reply}")
        return got

    def _set_param(self, param: dict) -> Message:
        with self._refusals_as_limits(f"param {param['id']}"):
            return self._call("set_params", {"radio": self.radio, "params": [param]}, "params_ack")

    @staticmethod
    def _sfd_param(sfd: int) -> dict:
        return {"id": "sfd", "value": sfd}

    def configure(self) -> None:
        """Boot the reference radio and set it up: 802.15.4, the I/O SFD, every frame reported, receiving
        on channel 20. Raises AirLimit when it cannot do what the driver needs."""
        self.ref.drain()
        try:
            claim_link(self.ref)
        except LinkInUse as in_use:
            raise AirLimit(f"the reference radio: {in_use}") from None
        self._command("soft_reset", {})
        boot = wait_boot_ready(self.ref, BOOT_TIMEOUT_S)
        try:
            radios = _ready_ok(boot, "from the reference radio")
        except CheckFailed as failed:
            raise AirLimit(f"the reference radio: {failed}") from None
        radio = next((r for r in radios if r["profiles"].get("ieee802154_oqpsk_250k")), None)
        if radio is None or not (radio["caps"].get("strobe") and radio["caps"].get("at_time")):
            raise AirLimit("the reference radio needs an 802.15.4 radio with caps strobe and at_time")
        self.radio, self.tx_power_range = radio["radio"], (radio["tx_power_min_dbm"], radio["tx_power_max_dbm"])
        self.strobe_min_gap_us = radio["strobe_min_gap_us"]
        self._sfd, self._power_want, self._fcs_corruption, self._fcs_armed = air.IO_SFD, None, None, False
        for params, scope in ((_vector("set_params_io2g4")["params"], self.radio),
                              ([{"id": "event_mask", "value": {"rx_fcs_bad": True}}], bridle.DEVICE_SCOPE)):
            with self._refusals_as_limits("its setup"):
                self._call("set_params", {"radio": scope, "params": params}, "params_ack")
        with self._refusals_as_limits("rx_on"):
            self._call("rx_on", {"radio": self.radio, "freq_hz": CH20, "force": False}, "ack")
        self._calibrate_host_clock()

    def _calibrate_host_clock(self) -> None:
        """Learn the reference radio's `t_us` against the host clock with a transmission it reports."""
        self._offsets.clear()
        done = self._transmit_now(CH20, bytes([0x01, 0xCA]), level_dbm=self.default_level_dbm)
        self._note(float(done.fields["t_main_end_us"]), done.at)
        # `uptime_ms` runs on the same clock but has its own zero: learn the difference once, so that a
        # `get_stats` reply can refresh the estimate later (to a millisecond, which is all a lead needs).
        stats = self._call("get_stats", {"reset_after_read": False}, "stats")
        self._uptime_to_t_us = self._extend(done.fields["t_main_end_us"]) - stats.fields["uptime_ms"] * 1000.0

    def _transmit_now(self, freq_hz: int, psdu: bytes, *, level_dbm: int) -> Message:
        """A frame as soon as the reference radio can send it; waits for its `tx_done`."""
        self._ensure_power(level_dbm)
        with self._refusals_as_limits("a tx"):
            return self._call("tx", {"radio": self.radio, "freq_hz": freq_hz, "then_rx": True, "payload": psdu.hex()},
                              "tx_done", BOOT_TIMEOUT_S)

    def _set_power(self, power: int) -> int:
        """Ask the reference radio for `power` dBm; returns what it applied (its steps round down)."""
        ack = self._set_param({"id": "tx_power_dbm", "value": power})
        return next(p["value"] for p in ack.fields["applied"] if p["id"] == "tx_power_dbm")

    def _ensure_power(self, level_dbm: int) -> None:
        """Set the reference radio's power for a frame that should reach the co-processor at `level_dbm`
        (the level plus the bench's path loss). The radio's steps round a request down, and a frame is never
        weaker than asked: a 20 dB hole between steps would put a carrier under the threshold it must beat,
        and drop a frame under the bursts of other 2.4 GHz traffic on the bench. The request is raised until
        a step at or above it is applied; `power_overshoot_db` says by how much that exceeds it."""
        low, high = self.tx_power_range
        want = max(low, min(high, level_dbm + self.path_loss_db))
        if want == self._power_want:
            return
        power = want
        applied = self._set_power(power)
        while applied < want and power < high:
            power += 1
            applied = self._set_power(power)
        self._power_want = want
        self.power_overshoot_db = max(0, applied - want)

    # === Frames ===

    def _check_room(self, shot: _Shot) -> None:
        """Refuse a shot the reference radio could not place, before it is sent (SPECIFICATION.md §5, "Parameter
        limits"): its first frame must start after the command can reach it, and the train must fit the limits
        of `count · period_ns` and of `t_main_start_us` with room to send the `tx` in time for the first frame."""
        now = self.now_us()
        if shot.first_us - now < self.COMMAND_LEAD_US:
            raise AirLimit(f"a frame {shot.first_us - now:.0f} µs ahead is sooner than the reference radio's "
                           f"command can reach it ({self.COMMAND_LEAD_US} µs)")
        if len(shot.psdus) > 1:
            frames_us = (len(shot.psdus) - 1) * shot.spacing_us
            if frames_us > bridle.AT_TIME_MAX_US:
                raise AirLimit(f"a train of {len(shot.psdus) - 1} frames {shot.spacing_us:.0f} µs apart is {frames_us / 1000:.0f} ms "
                               f"long: the reference radio takes at most {bridle.AT_TIME_MAX_US / 1000:.0f} ms (count · period)")
            span_us = shot.main_us - shot.first_us
            if span_us + self.COMMAND_LEAD_US + self.DISPATCH_SLACK_US > self.MAIN_AHEAD_MAX_US:
                raise AirLimit(f"a train {span_us / 1000:.0f} ms long, from its first frame to the main frame, cannot be sent "
                               f"in time: the `tx` may be sent at most {self.MAIN_AHEAD_MAX_US / 1000:.0f} ms before the "
                               "main frame and at least "
                               f"{(self.COMMAND_LEAD_US + self.DISPATCH_SLACK_US) / 1000:.0f} ms before the first")
        for other in self._shots_ahead():
            gap = self.SEQUENTIAL_SPACING_US
            if not (shot.first_us >= other.end_us + gap or other.first_us >= shot.end_us + gap):
                raise AirLimit(f"two frames closer than the reference radio can follow each other ({gap} µs): "
                               "send them as one train with send_series()")

    def _schedule(self, shot: _Shot) -> None:
        if shot.fcs_bad and self._fcs_corruption is None:
            self._probe_fcs_corruption()
        if shot.fcs_bad and not self._fcs_corruption:
            raise AirLimit("the reference radio is not a development build: it has no param 0x80 (test_fcs_xor) "
                           "to send a frame with a bad FCS")
        self._check_room(shot)
        self._pending.append(shot)
        self._pending.sort(key=lambda s: s.first_us)  # the order they go on the air: they do not overlap
        self._dispatch()

    def _probe_fcs_corruption(self) -> None:
        try:
            self._call("set_params", {"radio": self.radio, "params": [{"id": 0x80, "raw": "0000"}]}, "params_ack")
            self._fcs_corruption = True
        except _RefRefused:
            self._fcs_corruption = False

    def _prepare(self, level_dbm: int, sfd: int, fcs_bad: bool) -> None:
        """The steps the reference radio needs before a `tx` (power, SFD, FCS), each a command with a reply
        that takes as long as the link does. A step already in place costs nothing."""
        self._ensure_power(level_dbm)
        if sfd != self._sfd:
            self._set_param(self._sfd_param(sfd))
            self._sfd = sfd
        if fcs_bad and not self._fcs_armed:
            self._set_param({"id": 0x80, "raw": "ffff"})  # the next frame's FCS, inverted
            self._fcs_armed = True

    def _shots_ahead(self) -> list[_Shot]:
        """The shots the reference radio has not finished: the one in flight and those waiting for their turn."""
        return [*self._pending, *([self._inflight[1]] if self._inflight and self._inflight[1] else [])]

    def soonest_us(self, level_dbm: int | None = None, sfd: int = air.IO_SFD, fcs_bad: bool = False) -> float:
        """The start of a frame or train asked for "as soon as possible": the lead after the steps before its
        `tx`, not before them, so that the lead covers only the `tx` itself. A radio still busy with an
        earlier shot is not touched; `_dispatch()` does the steps when it is its turn. The `tx` of a shot
        behind another goes out when that one's `tx_done` arrives, so its lead starts at that shot's end:
        a start before it would be refused, whatever the lead. The steps then come between that `tx_done`
        and the `tx`, so each one it will need adds `DISPATCH_SLACK_US` to the lead."""
        level = self.default_level_dbm if level_dbm is None else level_dbm
        if fcs_bad and self._fcs_corruption is None:
            self._probe_fcs_corruption()
        if self._inflight is None and not self._pending and (not fcs_bad or self._fcs_corruption):
            self._prepare(level, sfd, fcs_bad)
        start = self.now_us() + self.min_lead_us
        ahead = self._shots_ahead()
        if not ahead:
            return start
        last = max(ahead, key=lambda s: s.end_us)
        # The SFD put back after the last shot's `tx_done`, then this shot's power, SFD and FCS.
        steps = (last.sfd != air.IO_SFD) + (level != last.level_dbm) + (sfd != air.IO_SFD) + fcs_bad
        return max(start, last.end_us + self.min_lead_us + steps * self.DISPATCH_SLACK_US)

    def _dispatch(self) -> None:
        """Send the next `tx` when the reference radio is free and the shot is near enough. A train's first frame
        decides, not its main frame: the radio refuses a train whose first frame would start before the command
        arrives, and a long one has its first frame far ahead of its main frame. The `tx` still goes out no
        earlier than `MAIN_AHEAD_MAX_US` before the main frame (the radio's `at_time` limit)."""
        if self._inflight is not None or not self._pending:
            return
        shot = self._pending[0]
        if self.now_us() < max(shot.first_us - self.DISPATCH_AHEAD_US, shot.main_us - self.MAIN_AHEAD_MAX_US):
            return
        self._pending.pop(0)
        self._prepare(shot.level_dbm, shot.sfd, shot.fcs_bad)
        self._fcs_armed = False  # the tx below uses it up
        fields = {"radio": self.radio, "freq_hz": shot.freq_hz, "then_rx": True,
                  "t_main_start_us": int(round(shot.main_us)) % air.U32, "payload": shot.psdus[-1].hex()}
        if len(shot.psdus) > 1:
            fields["strobe"] = self._strobe(shot)
        seq = self._command("tx", fields)
        self._inflight = (seq, shot)

    @staticmethod
    def _counter_window(frames: list[bytes]) -> tuple[int, int]:
        """(offset, width) of the bytes that vary between `frames`; (0, 1) when none does."""
        changing = [i for i in range(len(frames[0])) if any(f[i] != frames[0][i] for f in frames)]
        return (changing[0], changing[-1] - changing[0] + 1) if changing else (0, 1)

    def _strobe(self, shot: _Shot) -> dict:
        """The `tx.strobe` that puts the frames before the last on the air. Its counter falls by one per
        frame like the payloads' counter, which fixes `counter_adjust`; the first payload is the template."""
        frames = shot.psdus[:-1]
        offset, width = self._counter_window(frames)
        gap_us = shot.spacing_us - air.frame_times(0, len(frames[0]))[2]
        if len(frames) > 1 and gap_us < self.strobe_min_gap_us:
            raise AirLimit(f"frames {shot.spacing_us:g} µs apart leave a gap of {gap_us:g} µs, less than the "
                           f"{self.strobe_min_gap_us} µs the reference radio keeps (`strobe_min_gap_us`)")
        period_ns = round(shot.spacing_us * 1000)
        gap_ns = round(shot.main_gap_us * 1000)
        strobe = {"count": len(frames), "period_ns": period_ns, "main_gap_ns": gap_ns, "counter_unit_ns": period_ns,
                  "frame_template": frames[0].hex()}
        if len(set(frames)) == 1 and len(frames) > 1:  # identical frames (a carrier): the counter is overwritten, whatever it says
            return {**strobe, "counter_offset": 0, "counter_width": 1, "counter_adjust": 0}
        first = int.from_bytes(frames[0][offset:offset + width], "big")
        # counter(k) = floor((gap + (count - 1 - k) * period) / period) + adjust = (count - 1 - k) + gap // period + adjust
        adjust = first - (len(frames) - 1) - gap_ns // period_ns
        self._require_robust_counter(frames, offset, width, period_ns, gap_ns, adjust)
        return {**strobe, "counter_offset": offset, "counter_width": width, "counter_adjust": adjust}

    @staticmethod
    def _require_robust_counter(frames, offset, width, period_ns, gap_ns, adjust) -> None:
        """A strobe's counter is read off the slot's start time, which the co-processor rounds to a whole µs
        (SPECIFICATION.md §5), so one whose slot sits exactly on a multiple of the counter's unit may come out one
        short. Counts what the counter would say when the start is rounded either way: it must be the
        payloads' counter."""
        for k, frame in enumerate(frames):
            want = int.from_bytes(frame[offset:offset + width], "big")
            remaining_ns = gap_ns + (len(frames) - 1 - k) * period_ns
            # A slot at a whole µs is started exactly; any other is rounded to the µs, 500 ns either way.
            for error_ns in ((0,) if remaining_ns % 1000 == 0 else (-500, 0, 500)):
                got = (remaining_ns + error_ns) // period_ns + adjust
                if got != want:
                    raise AirLimit(f"a strobe of period {period_ns} ns and main gap {gap_ns} ns would count {got} "
                                   f"in frame {k}, not {want}, when its start is rounded {error_ns} ns: use a "
                                   "spacing and a main gap in whole µs, or a main gap that is not a multiple "
                                   "of the spacing")

    def send(self, freq_hz, psdu, *, at_us=None, fcs_bad=False, sfd=air.IO_SFD, level_dbm=None):
        level = self.default_level_dbm if level_dbm is None else level_dbm
        at = self.soonest_us(level, sfd, fcs_bad) if at_us is None else at_us
        self._schedule(_Shot(freq_hz, [psdu], at, level_dbm=level, sfd=sfd, fcs_bad=fcs_bad))
        return air.frame_times(at, len(psdu))

    def send_gfsk(self, freq_hz, *, preamble_bytes, sync, payload, bitrate_bps, at_us=None, level_dbm=None):
        raise AirLimit("a reference radio over a Bridle link has an 802.15.4 radio: it cannot send gfsk_raw")

    def gfsk_transmissions(self, since_us=0.0):
        raise AirLimit("a reference radio over a Bridle link has an 802.15.4 radio: it cannot receive gfsk_raw")

    def send_series(self, freq_hz, psdus, *, spacing_us, at_us, main_gap_us=None, level_dbm=None):
        level_dbm = self.default_level_dbm if level_dbm is None else level_dbm
        gap = spacing_us if main_gap_us is None else main_gap_us
        if len(psdus) > 1 and spacing_us < self.SEQUENTIAL_SPACING_US:
            self._require_counter_series(psdus[:-1])
            main = at_us + (len(psdus) - 2) * spacing_us + gap
            self._schedule(_Shot(freq_hz, list(psdus), main, spacing_us, gap, level_dbm))
            return [air.frame_times(at_us + k * spacing_us if k < len(psdus) - 1 else main, len(p))
                    for k, p in enumerate(psdus)]
        return super().send_series(freq_hz, psdus, spacing_us=spacing_us, at_us=at_us, main_gap_us=main_gap_us,
                                   level_dbm=level_dbm)

    def _require_counter_series(self, frames: list[bytes]) -> None:
        """The frames before the main frame must be one template with a one- or two-byte counter that
        falls by one per frame: that is all a strobe varies."""
        if len(frames) > self.STROBE_FRAMES_MAX or len({len(f) for f in frames}) != 1 \
                or len(frames[0]) > self.STROBE_TEMPLATE_MAX:
            raise AirLimit("these frames cannot be a strobe: at most 1024 frames of at most 32 bytes, all the same length")
        offset, width = self._counter_window(frames)
        if width > 2:
            raise AirLimit("these frames cannot be a strobe: more than two bytes vary")
        values = [int.from_bytes(f[offset:offset + width], "big") for f in frames]
        if len(frames) > 1 and any(a - b != 1 for a, b in zip(values, values[1:])):
            raise AirLimit("these frames cannot be a strobe: the varying bytes are not a counter that falls by one")

    @classmethod
    def carrier_period_us(cls, min_gap_us: int = 0) -> float:
        """The period of the carrier's strobe: a 32-byte frame's airtime and the gap between two frames, the usual
        ramp or the least gap the reference radio keeps (`strobe_min_gap_us`), whichever is longer."""
        return air.frame_times(0, len(cls.CARRIER_TEMPLATE))[2] + max(cls.CARRIER_RAMP_US, min_gap_us)

    def carrier(self, freq_hz, level_dbm, duration_us):
        """Back-to-back 32-byte frames on `freq_hz` for about `duration_us`; returns once the first is
        on the air, so a command sent next finds the channel busy."""
        period_us = self.carrier_period_us(self.strobe_min_gap_us)
        duration_us += self.CARRIER_START_MARGIN_US
        count = max(1, min(self.STROBE_FRAMES_MAX, math.ceil(duration_us / period_us)))
        start = self.soonest_us(level_dbm)
        main = start + count * period_us
        frames = [self.CARRIER_TEMPLATE] * (count + 1)
        shot = _Shot(freq_hz, frames, main, period_us, period_us, level_dbm, carrier=True)
        self._schedule(shot)
        self.sleep_us(start + period_us + self.CARRIER_START_MARGIN_US - self.now_us())
        return shot.end_us

    def transmissions(self, since_us=0.0):
        self.sleep_us(self.latency_slack_us)  # the frame's `rx_frame` is still on its way to the PC
        # The clock estimate is good to a few ms (it comes from the host clock and the radio's uptime), and a
        # `since` taken from it can lie after a frame the command it preceded caused: allow for that. The
        # checks leave tens of ms between what they do, so no frame from before is let in.
        return [f for f in self._heard if f.start_us >= since_us - self.CLOCK_TOLERANCE_US]

    # === The co-processor's clock ===

    def sync(self, peer, radio, freq_hz):
        """Tie the co-processor's `t_us` to this clock: the reference radio sends a frame, and the
        SFD ends of its sending and of the co-processor's receiving are the same instant."""
        for attempt in range(3):
            psdu = bytes([0xCA, 0x1B, attempt])
            wanted = air.with_fcs(psdu).hex()
            done = self._transmit_now(freq_hz, psdu, level_dbm=self.default_level_dbm)
            heard = peer.wait_for(0.5, lambda m: m.name == "rx_frame" and m.fields["payload"] == wanted)
            if heard is not None:
                sent_sync = done.fields["t_main_start_us"] + air.SYNC_US
                self._device_offset = (sent_sync - heard.fields["t_sync_us"]) % air.U32
                return
        raise CheckFailed("the co-processor did not receive the reference radio's calibration frame on "
                          f"{freq_hz} Hz: the two do not hear each other (antennas, distance, receiver)")

    def _offset(self) -> int:
        if self._device_offset is None:
            raise AirLimit("the co-processor's clock is not tied to the reference radio's: sync() has not run")
        return self._device_offset

    def to_air_us(self, device_t_us):
        return self._extend((device_t_us + self._offset()) % air.U32)

    def to_device_us(self, air_us):
        return (int(round(air_us)) - self._offset()) % air.U32

    def pulse_reset(self):
        raise AirLimit("the bench has no reset line to pulse")


class _RefRefused(Exception):
    """The reference radio answered a command with an error."""

    def __init__(self, error: Message):
        super().__init__(error.fields)
        self.error = error


class CarrierHook:
    """A transmitter the runner does not know, driven by a command line (`--ref-cmd`): the runner appends the
    frequency in Hz and `start` or `stop` to it. `start` returns once a carrier is on the air on that frequency
    and the carrier stays until `stop` with the same frequency. The runner names no board, script or project;
    the level at the co-processor is the operator's to set (SPECIFICATION.md §11)."""

    TIMEOUT_S = 30.0

    def __init__(self, argv: list[str], run=subprocess.run):
        self.argv, self._run = argv, run
        self.active: int | None = None

    def _call(self, freq_hz: int, action: str) -> None:
        try:
            done = self._run([*self.argv, str(freq_hz), action], capture_output=True, text=True, timeout=self.TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Skip(f"the --ref-cmd could not be run for `{action} {freq_hz}`: {exc}") from exc
        if done.returncode:
            raise Skip(f"the --ref-cmd failed for `{action} {freq_hz}` (exit {done.returncode}): "
                       f"{(done.stderr or done.stdout).strip()[:80]}")

    def start(self, freq_hz: int) -> None:
        """A carrier on `freq_hz`; one already on the air is stopped first."""
        self.stop()
        self._call(freq_hz, "start")
        self.active = freq_hz

    def stop(self) -> None:
        """End the carrier that is on the air, if any."""
        if self.active is not None:
            freq_hz, self.active = self.active, None
            self._call(freq_hz, "stop")


@dataclass(frozen=True)
class Sighting:
    """One transmission on the channel that an external watcher reported (SPECIFICATION.md §11)."""
    t_s: float  # seconds after the watcher's `start` returned, on the watcher's clock
    level_dbm: float


class WatchHook:
    """A receiver the runner does not know, driven by a command line (`--watch-cmd`): the runner appends the
    frequency in Hz and `start` or `stop` to it. `start` returns once the watcher listens on that frequency; `stop`
    returns once it has stopped and prints its report, one JSON object per transmission on the channel, then a last
    line `{"transmissions": N}` (SPECIFICATION.md §11). The runner names no device, script or project and trusts the
    watcher's times to `TOLERANCE_S` only: it counts the sightings inside the window between the two calls, widened
    by that, and never places one."""

    TIMEOUT_S = 30.0
    TOLERANCE_S = 1.0  # how far a watcher's clock may be off; a sighting further outside the window is not counted

    def __init__(self, argv: list[str], run=subprocess.run, clock=time.monotonic):
        self.argv, self._run, self._clock = argv, run, clock
        self.active: int | None = None
        self._began = 0.0

    def _call(self, freq_hz: int, action: str) -> str:
        try:
            done = self._run([*self.argv, str(freq_hz), action], capture_output=True, text=True, timeout=self.TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Skip(f"the --watch-cmd could not be run for `{action} {freq_hz}`: {exc}; "
                       "the transmissions of the co-processor were not observed") from exc
        if done.returncode:
            raise Skip(f"the --watch-cmd failed for `{action} {freq_hz}` (exit {done.returncode}): "
                       f"{(done.stderr or done.stdout).strip()[:80]}; the transmissions of the co-processor were not observed")
        return done.stdout or ""

    def start(self, freq_hz: int) -> None:
        """Listen on `freq_hz`; a watcher already listening is stopped first and its report dropped."""
        self.abandon()
        self._call(freq_hz, "start")
        self.active, self._began = freq_hz, self._clock()

    def stop(self) -> list[Sighting]:
        """Stop listening and return the sightings inside the window since `start`. A report that is missing, malformed
        or whose count does not match its lines is a watcher that did not observe: Skip, never an empty list."""
        _require(self.active is not None, "the watcher was not started")
        freq_hz, self.active = self.active, None
        window_s = self._clock() - self._began
        report = self._call(freq_hz, "stop")
        sightings, announced = self._parse(report)
        if announced != len(sightings):
            raise Skip(f"the --watch-cmd report lists {len(sightings)} transmissions and announces {announced}; "
                       "the transmissions of the co-processor were not observed")
        return [s for s in sightings if -self.TOLERANCE_S <= s.t_s <= window_s + self.TOLERANCE_S]

    def abandon(self) -> None:
        """Stop the watcher that is listening, if any, and drop its report."""
        if self.active is not None:
            freq_hz, self.active = self.active, None
            self._call(freq_hz, "stop")

    @staticmethod
    def _parse(report: str) -> tuple[list[Sighting], int]:
        """The sightings and the count of the last line. Anything else is a report the runner cannot use."""
        def unusable(why: str):
            return Skip(f"the --watch-cmd report is unusable ({why}); the transmissions of the co-processor were not observed")

        def number(value) -> bool:
            return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

        lines = [line for line in report.splitlines() if line.strip()]
        if not lines:
            raise unusable("no report")
        sightings, announced = [], None
        for line in lines:
            if announced is not None:
                raise unusable("lines after the count")
            try:
                item = json.loads(line)
            except ValueError:
                raise unusable(f"not JSON: {line[:40]!r}") from None
            if isinstance(item, dict) and set(item) == {"transmissions"} and type(item["transmissions"]) is int:
                announced = item["transmissions"]
            elif isinstance(item, dict) and number(item.get("t_s")) and number(item.get("level_dbm")):
                sightings.append(Sighting(float(item["t_s"]), float(item["level_dbm"])))
            else:
                raise unusable(f"neither a sighting nor the count: {line[:40]!r}")
        if announced is None:
            raise unusable("the last line `{\"transmissions\": N}` is missing")
        return sightings, announced


class ExternalAirDriver(air.AirDriver):
    """No reference radio: only a carrier from a `CarrierHook` (`--ref-cmd`). Everything that needs frames on the air
    is reported as skipped with the reason, never passed."""

    carrier_attempts = 3  # an external transmitter's carrier may have gaps
    sends_gfsk = hears_gfsk = False  # a carrier is all it gives
    carrier_is_receivable = False  # it may be unmodulated, which no 802.15.4 receiver takes for a frame (SPECIFICATION.md §11)
    latency_slack_us = 20_000  # what a serial link adds to a reply time the runner measures
    power_overshoot_db = 10  # the carrier may be this much stronger than the check asks (SPECIFICATION.md §11)

    def __init__(self, hook: CarrierHook, clock=time.monotonic, sleep=time.sleep):
        self.hook, self.clock, self.sleep = hook, clock, sleep

    @staticmethod
    def _no_air(what: str):
        raise AirLimit(f"{what} needs a reference radio on the air; --ref-cmd gives only a carrier")

    def now_us(self) -> float:
        return self.clock() * 1e6

    def sleep_us(self, us: float) -> None:
        if us > 0:
            self.sleep(us / 1e6)

    def carrier(self, freq_hz, level_dbm, duration_us):
        self.hook.start(freq_hz)
        return self.now_us() + duration_us

    def send(self, *args, **kwargs):
        self._no_air("a frame")

    def send_gfsk(self, *args, **kwargs):
        self._no_air("a gfsk_raw frame")

    def transmissions(self, since_us=0.0):
        self._no_air("watching the air")

    def gfsk_transmissions(self, since_us=0.0):
        self._no_air("watching the air")

    def to_air_us(self, device_t_us):
        self._no_air("the co-processor's clock on the air")

    def to_device_us(self, air_us):
        self._no_air("the co-processor's clock on the air")

    def pulse_reset(self):
        self._no_air("a reset line")


class PumpedLink(Link):
    """A co-processor's link that, while it waits, keeps reading the reference radio's: the two
    radios talk to the host at once, and a reference radio nobody reads for 0.5 s (a strobe of 510
    frames) loses its events. Time is the driver's clock, which is the host's."""

    def __init__(self, inner: Link, driver: RefRadioAirDriver):
        self.inner, self.driver = inner, driver

    def write(self, data: bytes) -> None:
        self.inner.write(data)

    def hold(self, on: bool) -> None:
        super().hold(on)
        self.inner.hold(on)

    def read(self, timeout_s: float) -> bytes:
        deadline = self.driver.clock() + timeout_s
        while True:
            data = self.inner.read(min(0.001, max(deadline - self.driver.clock(), 0)))
            self.driver.pump()
            if data or self.driver.clock() >= deadline:
                return data

    def read_timed(self, timeout_s: float) -> list[tuple[float, bytes]]:
        if self.held:  # the co-processor's link is not read, the reference radio's is
            deadline = self.driver.clock() + max(timeout_s, 0)
            while self.driver.clock() < deadline:
                self.driver.pump()
                self.driver.sleep(0.001)
            return []
        return super().read_timed(timeout_s)

    def now(self) -> float:
        return self.inner.now()

    @property
    def can_reopen(self) -> bool:
        return self.inner.can_reopen

    @property
    def port_losses(self) -> int:
        return self.inner.port_losses

    def reopen(self) -> None:
        self.inner.reopen()

    @property
    def can_close_port(self) -> bool:
        return self.inner.can_close_port

    def close_port(self) -> None:
        self.inner.close_port()

    def open_port(self) -> None:
        self.inner.open_port()

    def close(self) -> None:
        self.inner.close()


def missing_info(ready_fields: dict) -> list[str]:
    """The info TLVs a `ready` must carry and does not: the .ksy's `-required` column, "always", "when a radio has cap
    `x`" when one of its radios does, or "with device cap `x`" when the `ready` sets that device cap."""
    present = {item["id"] for item in ready_fields["info"]}
    radios = [item["value"] for item in ready_fields["info"] if item["id"] == "radio"]
    missing = []
    for entry in bridle._enum_entries("info_id").values():
        rule = entry.get("-required", "no")
        device_cap = re.search(r"device cap `([a-z_]+)`", rule)
        cap = re.search(r"cap `([a-z_]+)`", rule)
        if device_cap is not None:
            needed = bool(ready_fields.get("caps", {}).get(device_cap.group(1)))
        else:
            needed = rule.startswith("always") or (cap is not None and any(r["caps"].get(cap.group(1)) for r in radios))
        if needed and entry["id"] not in present:
            missing.append(entry["id"])
    return missing


def _ready_ok(ready: Message | None, what: str) -> list[dict]:
    """The checks every `ready` passes; returns its radio descriptors."""
    _require(ready is not None, f"no ready {what}")
    f = ready.fields
    missing = missing_info(f)
    _require(not missing, f"ready {what} lacks required info {missing}")
    _require((f["proto_major"], f["proto_minor"]) == (bridle.PROTO_MAJOR, bridle.PROTO_MINOR),
             f"protocol {f['proto_major']}.{f['proto_minor']}, the runner speaks {bridle.PROTO_VERSION}")
    radios = [item["value"] for item in f["info"] if item["id"] == "radio"]
    _require(bool(radios), "ready lists no radio")
    _require(sorted(r["radio"] for r in radios) == list(range(len(radios))),
             "radio indexes are not 0..n-1, one TLV each")
    loader_link = next((item["value"] for item in f["info"] if item["id"] == "loader_link"), None)
    _require(loader_link in (None, 0, 1), f"ready {what}: loader_link is {loader_link}, not 0 or 1")
    _require(loader_link is None or f["caps"].get("loader_entry"),
             f"ready {what}: loader_link is sent without device cap loader_entry")
    for item in f["info"]:
        if item["id"] in ("fw_version", "board"):
            limit = next(e for e in bridle._enum_entries("info_id").values() if e["id"] == item["id"])["-max-bytes"]
            _require(len(item["value"]) <= limit, f"ready {what}: {item['id']} is {len(item['value'])} bytes, over {limit}")
    for r in radios:
        _require(r["caps"].get("strobe", False) == (r["strobe_jitter_us"] > 0),
                 f"radio {r['radio']}: strobe_jitter_us {r['strobe_jitter_us']} with cap strobe "
                 f"{r['caps'].get('strobe', False)} (nonzero exactly when the radio has cap strobe)")
        _require(r["caps"].get("strobe", False) or r["strobe_min_gap_us"] == 0,
                 f"radio {r['radio']}: strobe_min_gap_us {r['strobe_min_gap_us']} without cap strobe (0 without it)")
        per_packet = [p for p in r["profiles"] if profile_entry(p)["-preamble"]["per_packet"]]
        _require(bool(per_packet) == (r["max_preamble_bytes"] > 0),
                 f"radio {r['radio']}: max_preamble_bytes {r['max_preamble_bytes']} "
                 f"{'without' if not per_packet else 'with'} a per-packet-preamble profile")
    return radios


def check_c1(peer: Peer) -> str:
    """Boot handshake: soft_reset → ack, then the unsolicited ready within BOOT_TIMEOUT_S (2 s unless
    --boot-timeout-s lengthens it, for a port that re-enumerates); hello answered."""
    peer.drain()
    seq = peer.send("soft_reset", {})
    # The ack, or the boot ready if the ack was lost: a USB port that re-enumerates loses the ack with the port;
    # any other link carries it. Either message ends the wait, and the ready is kept for the checks below.
    got = peer.wait_for(BOOT_TIMEOUT_S, lambda m: m.fields.get("cmd_seq") == seq
                        or (m.name == "ready" and m.fields.get("cmd_seq") == 0))
    _require(got is not None, f"no ack and no ready within {BOOT_TIMEOUT_S:g} s of soft_reset")
    ack_lost = got.name == "ready"
    _require(got.name == "ack" or ack_lost and peer.link.can_reopen,
             f"soft_reset was answered {got.name}, not ack before the reboot")
    boot = got if ack_lost else wait_boot_ready(peer, BOOT_TIMEOUT_S)
    _require(boot is not None, f"no ready within {BOOT_TIMEOUT_S:g} s of soft_reset")
    _require((boot.seq, boot.fields["cmd_seq"]) == (0, 0),
             f"the boot ready carries message counter {boot.seq} and cmd_seq {boot.fields['cmd_seq']}, not 0 and 0")
    _ready_ok(boot, "after soft_reset")
    reply, _ = peer.request("hello", {}, "ready", BOOT_TIMEOUT_S)  # matched by cmd_seq
    _ready_ok(reply, "to hello")
    return f"ack, then ready within {BOOT_TIMEOUT_S:g} s of soft_reset; hello answered"


def _link_errors(peer: Peer) -> int:
    stats, _ = peer.request("get_stats", {"reset_after_read": False}, "stats")
    _require(stats is not None and "link_err" in stats.fields, "no stats with link_err")
    return stats.fields["link_err"]


def check_c3(peer: Peer) -> str:
    """Robustness: invalid vectors, random bytes and an oversize link frame are dropped and counted."""
    peer.drain()
    before = _link_errors(peer)
    invalid = [bytes.fromhex(v["wire_hex"]) for v in _vectors() if not v["valid"]]
    rng = random.Random(RANDOM_PHASE_SEED)
    noise = [bytes(rng.randrange(1, 256) for _ in range(rng.randrange(3, 40))) + b"\x00" for _ in range(20)]
    oversize = bytes([0x55] * 600) + b"\x00"
    for wire in invalid + noise + [oversize]:
        peer.send_raw(wire)
    peer.drain()
    reply, _ = peer.request("hello", {}, "ready", BOOT_TIMEOUT_S)
    _require(reply is not None, "no reply to hello after the invalid frames: the firmware hangs")
    after = _link_errors(peer)
    _require(after - before >= len(invalid) + 1, f"link_err rose by {after - before}, fewer than the "
                                                 f"{len(invalid) + 1} invalid and oversize link frames sent")
    return f"{len(invalid)} invalid vectors, {len(noise)} random link frames, 1 oversize link frame; link_err +{after - before}"


def check_c5(peer: Peer) -> str:
    """Params: a `set_params` with a TLV the co-processor cannot take is refused whole (one error naming the TLV,
    no params_ack, nothing applied); TX power clamped; bad radio index."""
    peer.drain()
    hello, _ = peer.request("hello", {}, "ready", BOOT_TIMEOUT_S)
    radios = _ready_ok(hello, "to hello")
    radio = radios[0]
    index = radio["radio"]
    profile = next(p for p in PROFILE_SETUP_VECTOR if radio["profiles"].get(p))
    freq = PROFILE_FREQ_HZ[profile]
    setup = next(v for v in _vectors() if v["name"] == PROFILE_SETUP_VECTOR[profile])["fields"]["params"]
    ack, errors = peer.request("set_params", {"radio": index, "params": setup}, "params_ack")
    _require(ack is not None and not errors, f"radio {index} refuses the {profile} setup of its vector")
    unknown_id = 0x7F  # reserved for this spec (SPECIFICATION.md §4), so no co-processor may know it
    # The profile TLV comes first, as the spec asks; when the unknown TLV refuses the whole set_params, the profile
    # reset that would have applied is not: the radio stays configured and `rx_on` is accepted.
    refused = [{"id": "phy_profile", "value": profile}, {"id": unknown_id, "raw": "00"},
               {"id": "tx_power_dbm", "value": 127}]
    _only_error(peer, lambda seq: peer.send("set_params", {"radio": index, "params": refused}, seq), "unsupported",
                "a set_params with an unknown TLV", detail=unknown_id)
    _only_reply(peer, lambda seq: peer.send("rx_on", {"radio": index, "freq_hz": freq, "force": False}, seq), "ack",
                "rx_on after the refused set_params: the profile reset applied")
    for retired in sorted(bridle.RETIRED_PARAM_IDS):  # a retired id is never reused, so it is unknown to everyone
        _only_error(peer, lambda seq, rid=retired: peer.send("set_params", {"radio": index, "params": [
            {"id": rid, "raw": "00"}]}, seq), "unsupported", f"a set_params with the retired param id 0x{retired:02X}",
                    detail=retired)
    ack, errors = peer.request("set_params", {"radio": index, "params": [{"id": "tx_power_dbm", "value": 127}]},
                               "params_ack")
    _require(ack is not None and not errors, "tx_power_dbm 127 on its own got no params_ack")
    power = next((p["value"] for p in ack.fields["applied"] if p["id"] == "tx_power_dbm"), None)
    _require(power is not None, "params_ack does not echo tx_power_dbm")
    _require(power <= radio["tx_power_max_dbm"], f"tx_power_dbm 127 echoed as {power}, above the radio's "
                                                 f"maximum {radio['tx_power_max_dbm']}")
    bad = len(radios)
    _, errors = peer.request("rx_on", {"radio": bad, "freq_hz": freq, "force": False}, None)
    _require(any(e.fields["code"] == "no_such_radio" and e.fields["detail"] == bad for e in errors),
             f"no error(no_such_radio, {bad}) for radio index {bad}")
    return f"unknown TLV refuses the whole set_params, TX power 127 applied as {power} dBm, radio {bad} refused"


def check_f1(peer: Peer) -> str:
    """Modem params: vector `set_params_io868` is accepted on a gfsk_raw radio, and params_ack echoes
    every value, `rx_bw_hz` as the applied bandwidth (not below the request)."""
    peer.drain()
    hello, _ = peer.request("hello", {}, "ready", BOOT_TIMEOUT_S)
    radio = next((r for r in _ready_ok(hello, "to hello") if r["profiles"].get("gfsk_raw")), None)
    if radio is None:
        raise Skip("no radio offers gfsk_raw")
    params = next(v for v in _vectors() if v["name"] == "set_params_io868")["fields"]["params"]
    ack, errors = peer.request("set_params", {"radio": radio["radio"], "params": params}, "params_ack")
    _require(not errors, f"set_params_io868 refused: {[e.fields for e in errors]}")
    _require(ack is not None, "no params_ack")
    applied = {p["id"]: p["value"] for p in ack.fields["applied"]}
    for param in params:
        _require(param["id"] in applied, f"params_ack does not echo {param['id']}")
        if param["id"] == "rx_bw_hz":
            _require(applied["rx_bw_hz"] >= param["value"], "rx_bw_hz applied below the request")
        elif param["id"] != "tx_power_dbm":  # clamped to the radio's range, checked by C5
            _require(applied[param["id"]] == param["value"], f"{param['id']} applied as {applied[param['id']]}")
    return f"radio {radio['radio']}: every value echoed, rx_bw_hz {applied['rx_bw_hz']} Hz"


# A frequency each profile's radio accepts, from the vectors' channel constants.
PROFILE_FREQ_HZ = {"ieee802154_oqpsk_250k": bridle.CH20, "gfsk_raw": bridle.F868_CH2}
PROFILE_SETUP_VECTOR = {"ieee802154_oqpsk_250k": "set_params_io2g4", "gfsk_raw": "set_params_io868"}


def _replies_to(peer: Peer, send) -> list[Message]:
    """Send a command with `send(seq)` and collect everything that names it, until a short window after the first."""
    seq = peer.take_seq()
    send(seq)
    replies, deadline = [], peer.clock() + ANSWER_TIMEOUT_S
    while (got := peer.receive(max(deadline - peer.clock(), 0))) is not None:
        if got.fields.get("cmd_seq") == seq:
            if not replies:
                deadline = peer.clock() + EXTRA_REPLY_WINDOW_S
            replies.append(got)
    return replies


def _describe(replies: list[Message]) -> list[str]:
    return [f"{m.name}({m.fields.get('code', '')})" if m.name == "error" else m.name for m in replies]


def _only_error(peer: Peer, send, code: str, what: str, detail: int | None = None) -> None:
    """Send a command with `send(seq)` and require exactly one reply naming it: error(code), with `detail` when given."""
    replies = _replies_to(peer, send)
    _require(_describe(replies) == [f"error({code})"],
             f"{what}: expected only error({code}), got {_describe(replies) or 'nothing'}")
    if detail is not None:
        _require(replies[0].fields["detail"] == detail,
                 f"{what}: error({code}) names {replies[0].fields['detail']}, not {detail}")


def _only_reply(peer: Peer, send, name: str, what: str) -> Message:
    """Send a command with `send(seq)` and require exactly one reply naming it, of type `name`: every command gets one."""
    replies = _replies_to(peer, send)
    _require(_describe(replies) == [name], f"{what}: expected only {name}, got {_describe(replies) or 'nothing'}")
    return replies[0]


# A command that a radio without the capability must refuse with error(unsupported, <the capability's bit>):
# the capability and the command that needs it.
def _needs_cap(index: int, freq: int) -> dict:
    tx = {"radio": index, "freq_hz": freq, "then_rx": False, "payload": "00"}
    return {
        "rx_scan": ("rx_scan", {"radio": index, "dwell_us": 1000, "hold_us": 0, "freqs_hz": [freq]}),
        "strobe": ("tx", {**tx, "strobe": {**bridle.IO_WAKE_LONG, "count": 1}}),
        "at_time": ("tx", {**tx, "t_main_start_us": 1_000_000}),
        "cca": ("tx", {**tx, "cca_threshold_dbm": -75}),
    }


def check_c9(peer: Peer) -> str:
    """Command errors (§2.2): each answered with exactly the error the check order names, and every accepted
    command with exactly one reply."""
    peer.drain()
    peer.send("soft_reset", {})
    boot = wait_boot_ready(peer, BOOT_TIMEOUT_S)
    radio = _ready_ok(boot, "after soft_reset")[0]
    index = radio["radio"]
    profile = next(p for p in PROFILE_SETUP_VECTOR if radio["profiles"].get(p))
    freq = PROFILE_FREQ_HZ[profile]

    def raw(msg_type: int, body: bytes):
        return lambda seq: peer.send_raw(bridle.link_bytes(bridle.frame(msg_type, seq, body)[1]))

    def command(msg: str, fields: dict):
        return lambda seq: peer.send(msg, fields, seq)

    undefined = bridle.RANGES["command"][1]  # the top of the command range: nothing defines it
    _only_error(peer, raw(undefined, b""), "unknown_type", f"msg_type 0x{undefined:02X}")
    for retired in sorted(bridle.RETIRED_MSG_TYPES):
        _only_error(peer, raw(retired, b""), "unknown_type", f"the retired msg_type 0x{retired:02X}")
    rx_on = bridle.encode_body("rx_on", {"radio": index, "freq_hz": freq, "force": False})
    _only_error(peer, raw(bridle.MSG_TYPE["rx_on"], rx_on[:-2]), "malformed", "an rx_on two bytes short")
    # The magic is layout (`contents` in the .ksy), so a wrong one is malformed, checked before the
    # bootloader capability. A firmware that reboots instead never answers and fails here.
    wrong_magic = bytes(b ^ 0xFF for b in bridle.encode_body("enter_bootloader", {}))
    _only_error(peer, raw(bridle.MSG_TYPE["enter_bootloader"], wrong_magic), "malformed",
                "an enter_bootloader with a wrong magic")
    on = {"radio": index, "freq_hz": freq, "force": False}
    _only_error(peer, command("rx_on", on), "not_configured", "rx_on before configuration")
    _only_error(peer, command("get_rssi", {"radio": index}), "not_configured", "get_rssi before configuration")

    params = next(v for v in _vectors() if v["name"] == PROFILE_SETUP_VECTOR[profile])["fields"]["params"]
    ack, errors = peer.request("set_params", {"radio": index, "params": params}, "params_ack")
    _require(ack is not None and not errors, f"radio {index} refuses the {profile} setup of its vector")
    _only_error(peer, command("get_rssi", {"radio": index}), "not_receiving", "get_rssi on a radio that is not receiving")
    done = "not_configured, not_receiving, "
    # A refused command changes nothing (§2.2): the radio that listens when the refusals below arrive still does.
    _only_reply(peer, command("rx_on", on), "ack", "rx_on before the refused commands")
    for cap, (msg, fields) in _needs_cap(index, freq).items():
        if not radio["caps"].get(cap):
            _only_error(peer, command(msg, fields), "unsupported", f"{msg} without cap {cap}",
                        detail=bridle.RADIO_CAPS_BITS.index(cap))
            done += f"unsupported(cap {cap}), "
            break
    else:
        done += "unsupported not run (the radio has every capability the check can ask for), "
    too_long = {"radio": index, "freq_hz": freq, "then_rx": False, "payload": "00" * (radio["max_payload_bytes"] + 1)}
    _only_error(peer, command("tx", too_long), "payload_too_long", f"a tx of {radio['max_payload_bytes'] + 1} bytes")
    done += "payload_too_long, "
    if radio["caps"].get("rx_scan"):
        scan = {"radio": index, "dwell_us": 100, "hold_us": 0, "freqs_hz": [freq]}
        _only_error(peer, command("rx_scan", scan), "out_of_range", "an rx_scan with a 100 µs dwell",
                    detail=bridle.field_index("rx_scan", "dwell_us"))
        done += "out_of_range, "
    _only_reply(peer, command("get_rssi", {"radio": index}), "rssi",
                "get_rssi after the refused commands (a refusal changed the radio's receive state)")
    done += "a refused command changes nothing, "
    # Every accepted command gets exactly one reply: ack for rx_on, rx_scan and idle.
    _only_reply(peer, command("rx_on", on), "ack", "rx_on")
    if radio["caps"].get("rx_scan"):
        _only_reply(peer, command("rx_scan", {"radio": index, "dwell_us": 1000, "hold_us": 0, "freqs_hz": [freq]}),
                    "ack", "rx_scan")
    _only_reply(peer, command("idle", {"radio": index}), "ack", "idle")
    done += "ack for rx_on, rx_scan and idle, "
    if profile == IEEE_154 and radio["caps"].get("strobe") and radio["caps"].get("at_time"):
        done += _c9_transmit_rules(peer, index, freq, radio["strobe_min_gap_us"])
    return f"unknown_type, malformed (short rx_on, wrong magic), {done}each alone"


def strobe_with_gap(gap_us: float, count: int = 8) -> dict:
    """The short io-homecontrol wake-up train of the vectors with its period set so that a strobe frame ends `gap_us`
    before the next one starts (SPECIFICATION.md §5)."""
    airtime_us = air.frame_times(0, len(bytes.fromhex(bridle.IO_WAKE_SHORT["frame_template"])))[2]
    return {**bridle.IO_WAKE_SHORT, "count": count, "period_ns": round((airtime_us + gap_us) * 1000)}


def _c9_transmit_rules(peer: Peer, index: int, freq: int, min_gap_us: int) -> str:
    """Three rules about a strobe (§2.2, §5): a radio param while the radio transmits is `radio_busy`, nothing
    of the `set_params` applies, and the transmission goes on to its `tx_done`; an `at_time` whose first strobe frame
    lies before the command is `out_of_range` naming `t_main_start_us`; a strobe that leaves a gap shorter than the
    radio's `strobe_min_gap_us` is `out_of_range` naming `strobe` (a radio that states none keeps every period)."""
    strobe = {**bridle.IO_WAKE_LONG, "count": 64}  # about 62 ms of strobe
    tx = {"radio": index, "freq_hz": freq, "then_rx": False, "strobe": strobe, "payload": bridle.EXAMPLE_PSDU}
    seq = peer.send("tx", tx)
    param_seq = peer.send("set_params", {"radio": index, "params": [{"id": "tx_power_dbm", "value": 0}]})
    heard, done = [], None
    deadline = peer.clock() + BOOT_TIMEOUT_S
    while done is None and (got := peer.receive(max(deadline - peer.clock(), 0))) is not None:
        heard.append(got)
        done = got if got.name == "tx_done" and got.fields["cmd_seq"] == seq else None
    answered = [m for m in heard if m.fields.get("cmd_seq") == param_seq]
    _require([(m.name, m.fields.get("code"), m.fields.get("detail")) for m in answered] == [("error", "radio_busy", 0)],
             f"a radio param during a transmission: expected error(radio_busy, 0) alone (nothing applied, no params_ack), "
             f"got {_describe(answered) or 'nothing'}")
    _require(done is not None, "the transmission that a radio param arrived during got no tx_done")
    # A train of 1.1 s that ends 300 ms from now must have begun 800 ms ago.
    late = {**tx, "t_main_start_us": (done.fields["t_main_end_us"] + 300_000) % (1 << 32),
            "strobe": {**bridle.IO_WAKE_LONG, "count": 1000, "period_ns": 1_100_000}}
    field = bridle.field_index("tx", "t_main_start_us")
    reply, errors = peer.request("tx", late, "tx_done")
    _require(reply is None and [(e.fields["code"], e.fields["detail"]) for e in errors] == [("out_of_range", field)],
             f"an at_time strobe that could not begin on time: expected error(out_of_range, {field}), got "
             f"{[e.fields for e in errors] or 'a tx_done'}")
    refused = "radio_busy for a param during a transmission, out_of_range for a strobe that starts late, "
    if min_gap_us:
        tight = {**tx, "strobe": strobe_with_gap(min_gap_us - 1)}
        field = bridle.field_index("tx", "strobe")
        reply, errors = peer.request("tx", tight, "tx_done")
        _require(reply is None and [(e.fields["code"], e.fields["detail"]) for e in errors] == [("out_of_range", field)],
                 f"a strobe with a gap of {min_gap_us - 1} µs, one below the radio's strobe_min_gap_us: expected "
                 f"error(out_of_range, {field}) and no transmission, got {[e.fields for e in errors] or 'a tx_done'}")
        refused += f"out_of_range for a strobe with a gap below the {min_gap_us} µs the radio keeps, "
    return refused


# === The loader (SPECIFICATION.md §3.3) ===

LOADER_COMMANDS = ("fw_begin", "fw_data", "fw_end", "loader_exit")  # what only a loader answers
ANY_RESET_CAUSE = tuple(bridle.RESET_CAUSE)  # the application a loader starts reports the cause its chip gives for that start


def _loader_commands_example() -> dict[str, dict]:
    """One well-formed command of each message only a loader answers, from the vectors' own values."""
    return {"fw_begin": bridle.EXAMPLE_IMAGE_HEADER, "fw_data": {"offset": 0, "data": "00"}, "fw_end": {}, "loader_exit": {}}


def _info(ready: Message) -> dict:
    """The info TLVs of a `ready` by id (a radio descriptor stays one entry per TLV, in a list)."""
    return {item["id"]: item["value"] for item in ready.fields["info"]}


def check_c11(peer: Peer) -> str:
    """Loader entry, from the application's side (§3.3): the update messages are the loader's, so an application answers
    each with `unknown_type`. An `enter_loader` with a wrong magic is `malformed` and reboots nothing (the layout is
    checked first, §2.2); a correct one is `unsupported` naming the bit of `loader_entry` on an application without the cap
    and on a link its loader does not serve (`loader_link` 0), where it reboots nothing either."""
    peer.drain()
    for msg, fields in _loader_commands_example().items():
        _only_error(peer, lambda seq, m=msg, f=fields: peer.send(m, f, seq), "unknown_type", f"{msg} to an application")
    wrong_magic = bytes(b ^ 0xFF for b in bridle.encode_body("enter_loader", {}))
    _only_error(peer, lambda seq: peer.send_raw(bridle.link_bytes(bridle.frame(bridle.MSG_TYPE["enter_loader"], seq, wrong_magic)[1])),
                "malformed", "an enter_loader with a wrong magic")
    offer = _offer(peer)
    reply, _ = peer.request("hello", {}, "ready", BOOT_TIMEOUT_S)
    _require(reply is not None and reply.fields["proto_major"] == bridle.PROTO_MAJOR,
             "after the enter_loader with a wrong magic the co-processor does not answer `hello` as an application: it rebooted")
    if offer.loader_served:
        return "the update messages are unknown_type, a wrong magic is malformed and reboots nothing"
    # A `ready` with the cap and no `loader_link` counts as not served, but such a device may not refuse either: a
    # correct `enter_loader` could strand it in a loader the link cannot reach, so none is sent.
    _require(not offer.caps.get("loader_entry") or offer.loader_link is not None,
             "the ready has device cap loader_entry and no loader_link: no correct enter_loader is sent")
    why = "without the cap" if not offer.caps.get("loader_entry") else "on a link the loader does not serve"
    _only_error(peer, lambda seq: peer.send("enter_loader", {}, seq), "unsupported", f"enter_loader {why}",
                bridle.DEVICE_CAPS_BITS.index("loader_entry"))
    reply, _ = peer.request("hello", {}, "ready", BOOT_TIMEOUT_S)
    _require(reply is not None and reply.fields["proto_major"] == bridle.PROTO_MAJOR,
             f"after the enter_loader {why} the co-processor does not answer `hello` as an application: it rebooted")
    return f"the update messages are unknown_type, a wrong magic is malformed, enter_loader is unsupported {why}"


def _loader_ready_ok(ready: Message | None, what: str, application: Message) -> float:
    """The checks every `ready` of a loader passes (§3.3); returns the seconds its `max_reply_ms` states, which a host waits
    for every reply of the loader. `application` is the `ready` of the application that entered it, whose firmware version
    and protocol version the loader names as the application it holds."""
    _require(ready is not None, f"no ready {what}")
    f, info = ready.fields, _info(ready)
    _require(f["proto_major"] == bridle.LOADER_PROTO_MAJOR and f["proto_minor"] == bridle.LOADER_REVISION,
             f"ready {what}: protocol {f['proto_major']}.{f['proto_minor']}, not the loader's "
             f"{bridle.LOADER_PROTO_MAJOR}.{bridle.LOADER_REVISION}")
    _require("mcu" not in f and "caps" not in f, f"ready {what}: a loader sends no mcu and no caps")
    for needed in ("fw_version", "board", "reset_cause", "app_valid", "max_reply_ms"):
        _require(needed in info, f"ready {what} lacks info {needed}")
    low, high = bridle.LOADER_MAX_REPLY_MS
    _require(low <= info["max_reply_ms"] <= high,
             f"ready {what}: max_reply_ms is {info['max_reply_ms']}, outside {low} to {high}")
    _require(info["app_valid"] in (0, 1), f"ready {what}: app_valid is {info['app_valid']}, not 0 or 1")
    _require(("app_fw_version" in info) == (info["app_valid"] == 1),
             f"ready {what}: app_fw_version is there exactly when app_valid is 1")
    _require("radio" not in info and "event_queue_depth" not in info and "loader_link" not in info,
             f"ready {what}: a loader has no radio, no event queue and no loader_link (info radio, event_queue_depth or loader_link)")
    for name in ("fw_version", "board", "app_fw_version"):
        if name in info:
            limit = next(e for e in bridle._enum_entries("info_id").values() if e["id"] == name)["-max-bytes"]
            _require(len(info[name]) <= limit, f"ready {what}: {name} is {len(info[name])} bytes, over {limit}")
    _require(("app_fw_version" in info) == ("app_proto" in info), f"ready {what}: app_fw_version and app_proto go together")
    want = _info(application)
    _require(info.get("app_fw_version") == want.get("fw_version")
             and info.get("app_proto") == {"major": application.fields["proto_major"], "minor": application.fields["proto_minor"]},
             f"ready {what} names the application {info.get('app_fw_version')!r} {info.get('app_proto')}, not the one that "
             f"entered the loader ({want.get('fw_version')!r})")
    _require("board" not in want or info["board"] == want["board"],
             f"ready {what}: the loader's board {info['board']!r} is not the application's {want.get('board')!r}")
    return info["max_reply_ms"] / 1000


def check_l1(peer: Peer) -> str:
    """Loader handshake (§3.3): `enter_loader` is acked, the loader's boot `ready` follows within BOOT_TIMEOUT_S, and a
    `hello` is answered alike; `loader_exit` is acked and the application boots again. The scenarios of L1 play the rest."""
    peer.drain()
    before, _ = peer.request("hello", {}, "ready", BOOT_TIMEOUT_S)
    _ready_ok(before, "before enter_loader")
    if not before.fields["caps"].get("loader_entry"):
        raise Skip("the device lacks cap loader_entry")
    if _info(before).get("loader_link") != 1:
        raise Skip(LOADER_NOT_SERVED)
    seq = peer.send("enter_loader", {})
    got = peer.wait_for(BOOT_TIMEOUT_S, lambda m: m.fields.get("cmd_seq") == seq
                        or (m.name == "ready" and m.fields.get("cmd_seq") == 0))
    _require(got is not None, f"no ack and no ready within {BOOT_TIMEOUT_S:g} s of enter_loader")
    ack_lost = got.name == "ready"
    _require(got.name == "ack" or ack_lost and peer.link.can_reopen,
             f"enter_loader was answered {got.name}, not ack before the reboot")
    boot = got if ack_lost else wait_boot_ready(peer, BOOT_TIMEOUT_S)
    _require(boot is not None, f"no ready within {BOOT_TIMEOUT_S:g} s of enter_loader")
    _require((boot.seq, boot.fields["cmd_seq"]) == (0, 0),
             f"the loader's boot ready carries message counter {boot.seq} and cmd_seq {boot.fields['cmd_seq']}, not 0 and 0")
    _require(_reset_cause(boot) == RESET_CAUSE_SOFT, f"the loader's boot ready says reset_cause {_reset_cause(boot)}, not soft")
    limit_s = _loader_ready_ok(boot, "after enter_loader", before)
    reply, _ = peer.request("hello", {}, "ready", limit_s)
    _loader_ready_ok(reply, "to hello in the loader", before)
    seq = peer.send("loader_exit", {})
    got = peer.wait_for(limit_s, lambda m: m.fields.get("cmd_seq") == seq)
    _require(got is not None and got.name == "ack", f"loader_exit was answered {got.name if got else 'nothing'}, not ack")
    app = wait_boot_ready(peer, BOOT_TIMEOUT_S, ANY_RESET_CAUSE)
    _require(app is not None, f"no ready of the application within {BOOT_TIMEOUT_S:g} s of loader_exit")
    _ready_ok(app, "after loader_exit")
    return f"enter_loader acked, loader ready within {BOOT_TIMEOUT_S:g} s, hello answered, loader_exit starts the application"


def check_c12(peer: Peer) -> str:
    """Frame delimiter (§2.2): every frame the co-processor sends starts with a 0x00 of its own, the boot `ready`
    after a reset and the loader's after `enter_loader` and `loader_exit` included. The runner watches the frames of the
    flows of C1 and, where the application has a loader that serves the link, of L1, and reports a frame that had no
    delimiter in front of it. It judges the leading delimiter of a frame that follows a message by the second 0x00
    between them: the first is that message's own."""
    peer.drain()
    before = (peer.frames_read, len(peer.undelimited))
    check_c1(peer)
    flows = "boot, hello"
    try:
        check_l1(peer)
        flows += ", loader entry and exit"
    except Skip:
        pass  # no loader on this link: the frames of its boot cannot be watched
    peer.request("get_stats", {"reset_after_read": False}, "stats")
    frames = peer.frames_read - before[0]
    missing = peer.undelimited[before[1]:]
    if missing:
        name, seq = missing[0]
        raise CheckFailed(f"{len(missing)} of {frames} frames came without a 0x00 in front of them, the first a {name} "
                          f"(seq {seq}): a sender puts the delimiter before every frame (§2.2)")
    return f"{frames} frames ({flows}), each with its own 0x00 in front"


LOADER_NOT_SERVED = "the loader does not serve this link; run it over a link the loader serves"
LOADER_LINK_CHECKS = ("C11", "C12", "L1")  # link checks that can leave the co-processor in its loader when they fail
RECOVERY_APP = b"bridle conformance runner: recovery image"  # what a simulated loader is given when it holds no application


def _leaves_the_loader(scenario: dict) -> bool:
    """A scenario that enters the loader (it needs device cap `loader_entry`) and so may end there when it fails."""
    return "loader_entry" in scenario.get("requires_device_caps", [])


def back_to_the_application(peer: Peer, simulated: bool) -> str | None:
    """After a loader check or scenario that failed: bring the co-processor back from its loader to its application, so
    that the checks and scenarios after it start from one, as §11 says a run does. A loader with a valid application is
    left with `loader_exit`; one without is given a recovery image when it is simulated (`simulated`), and on a board it
    cannot be: the port's application has to be flashed again. Returns None when the application runs, otherwise why not."""
    wait_s = bridle.LOADER_MAX_REPLY_MS[1] / 1000  # the loader's own limit is not known before its `ready`
    peer.drain()
    ready, _ = peer.request("hello", {}, "ready", wait_s)
    if ready is None:
        return "the co-processor does not answer `hello`"
    if ready.fields["proto_major"] != bridle.LOADER_PROTO_MAJOR:
        return None
    info = _info(ready)
    wait_s = info.get("max_reply_ms", bridle.LOADER_MAX_REPLY_MS[1]) / 1000
    if info.get("app_valid") != 1:
        if not simulated:
            return "the co-processor stays in its loader with no valid application: flash its application again"
        header, body = bridle.read_image(bridle.build_image(RECOVERY_APP, info.get("board", ""), "recovery"))
        for msg, fields in [("fw_begin", header), *(("fw_data", chunk) for chunk in bridle.fw_data_chunks(body))]:
            if peer.request(msg, fields, "ack", wait_s)[0] is None:
                return f"the loader did not ack the {msg} of the recovery image"
        seq = peer.send("fw_end", {})
    else:
        seq = peer.send("loader_exit", {})
    got = peer.wait_for(wait_s, lambda m: m.fields.get("cmd_seq") == seq)
    if got is None or got.name != "ack":
        return f"the loader did not ack the start of the application (got {got.name if got else 'nothing'})"
    if wait_boot_ready(peer, BOOT_TIMEOUT_S, ANY_RESET_CAUSE) is None:
        return f"no ready of the application within {BOOT_TIMEOUT_S:g} s of leaving the loader"
    return None


def _recovered(result: Result, peer: Peer, simulated: bool) -> Result:
    """`result` of a loader check or scenario; when it did not pass, the co-processor is first brought back to its
    application (back_to_the_application()), and a failure to do so is added to the result's detail."""
    if result.status == "PASS":
        return result
    stuck = back_to_the_application(peer, simulated)
    if stuck is None:
        return result
    return Result(result.name, result.status, f"{result.detail}; afterwards {stuck}", result.covers)


def check_c6(_peer: Peer | None) -> str:
    """Codec: the runner's own codec reproduces every vector (implementations check theirs in their
    own unit tests, against the generated vector header)."""
    errors = bridle.vector_errors(_vectors())
    _require(not errors, "; ".join(errors[:3]))
    return f"{len(_vectors())} vectors"


# === Checks that need the air (SPECIFICATION.md §11, §11.1) ===

CH20, CH25, CH15 = bridle.CH20, bridle.CH25, bridle.CH15
OTHER_SFD = 0xA7  # the standard 802.15.4 SFD, which a radio set to 0x56 must ignore
SETTLE_US = 20_000  # how long a check lets the co-processor and the air run before it looks
DRAIN_QUIET_US = 20_000
DRAIN_MAX_US = 2_000_000
FLOOD_MIN_FRAMES = 64  # C4 and C8 send at least this many frames, and four queues' worth
FLOOD_SPACING_US = 1_000
FLOOD_LATE_COMMANDS = 8  # C4 and C8 send this many commands behind the flood: more replies than any reserve holds (SPECIFICATION.md §6)
DEFAULT_QUEUE_DEPTH = 16  # `event_queue_depth` when `ready` does not say (SPECIFICATION.md §4)
MAX_STROBE_JITTER_US = 50  # Q4: the largest `strobe_jitter_us` a radio may advertise (in its radio descriptor)
START_LATENCY_US = 1_000  # SPECIFICATION.md §5
THEN_RX_TURNAROUND_US = profile_entry(IEEE_154)["-then-rx-turnaround-us"]  # Q5: the reply's start after the main frame's end
SCAN_TRIALS = 30  # Q7
RANDOM_PHASE_SEED = 0x5EED  # the seed of every check that places its frames at random phase (Q7, F7, C3, the forced retune of Q10 and F10)
CCA_MARGIN_DB = 12  # Q8: how far above the threshold the carrier is (the check asks for at least 10)
CCA_FREQ_HZ = 2_440_000_000  # channel 18, not among the scan's frequencies
F868_CH2 = bridle.F868_CH2  # the io 868 MHz command channel, where the gfsk_raw checks work
F5_SYNC_TIMEOUT_US = 20_000  # F5: short, so the check does not wait for a long one
F5_PREAMBLE_BYTES = 40  # F5: 8.3 ms at 38.4 kb/s: over before the timeout, so one abort follows
F7_PREAMBLE_BYTES = 1024  # F7 and F4's wake-up: the long preamble of SPECIFICATION.md §5
F7_SYNC_TIMEOUT_US = 250_000  # F7: a 1024-byte preamble lasts 213 ms; a shorter timeout restarts the receiver inside it and may miss the sync word, which is not what the check is about
F8_THRESHOLD_DBM = -90  # F8: the 868 MHz threshold of an io-homecontrol host (`lbt_rssi_threshold_dbm`)


@dataclass
class Bench:
    """What a check that needs the air has: the co-processor's link, the reference radio, a second
    link when there is one, and whether the co-processor is a release build."""
    peer: Peer
    air: air.AirDriver
    peer2: Peer | None = None
    release_build: bool = False
    hook: CarrierHook | None = None  # an external transmitter that holds a carrier (`--ref-cmd`)
    watcher: WatchHook | None = None  # an external receiver of the co-processor's transmissions (`--watch-cmd`)

    def end_carrier(self) -> None:
        """Stop the carrier of the external transmitter, if one is on."""
        if self.hook is not None:
            self.hook.stop()

    @property
    def link_settle_us(self) -> float:
        """What a check lets pass after the air event it waits for: SETTLE_US, the time a frame needs to get from the
        reference radio's command to the air, and the links' latency (the frame's `rx_frame` is still on its way to the PC)."""
        return SETTLE_US + self.air.min_lead_us + self.air.latency_slack_us

    def settle(self, us: float | None = None, peer: Peer | None = None) -> list[Message]:
        """Let `us` pass on the air (by default SETTLE_US, and the time a frame needs to get from the
        reference radio's command to the air, and the links' latency) and return what `peer` (default: the first link) received
        meanwhile; the other link's messages wait in its inbox."""
        self.air.sleep_us(self.link_settle_us if us is None else us)
        for link in (self.peer, self.peer2):
            if link is not None:
                link.poll()
        return (peer or self.peer).take()

    def drain(self) -> list[Message]:
        """Let the co-processor finish writing what it queued: run until its link is quiet."""
        events, waited = [], 0
        while waited < DRAIN_MAX_US:
            got = self.settle(DRAIN_QUIET_US)
            waited += DRAIN_QUIET_US
            events += got
            if not got:
                break
        return events


@dataclass
class Radio154:
    """The 802.15.4 radio a check works on, and what its `ready` said about the device."""
    index: int
    descriptor: dict
    ready: Message

    @property
    def caps(self) -> dict:
        return self.descriptor["caps"]

    def info(self, iid: str, default=None):
        return next((i["value"] for i in self.ready.fields["info"] if i["id"] == iid), default)

    @property
    def queue_depth(self) -> int:
        return self.info("event_queue_depth", DEFAULT_QUEUE_DEPTH)


def _vector(name: str) -> dict:
    return next(v for v in _vectors() if v["name"] == name)["fields"]


# How long a radio gets to be listening after the `ack` of an `rx_on` or `rx_scan`: the largest `-rx-on-latency-us` of a
# profile (SPECIFICATION.md §4) plus the link margin. The ack comes when the command passed its checks; a frame that starts
# before the receiver has ramped up is not heard.
LINK_MARGIN_S = 0.02  # what a real link and a reference radio add to the profile's own bound
LISTEN_SETTLE_S = max(e["-rx-on-latency-us"] for e in bridle._enum_entries("phy_profile").values()) / 1e6 + LINK_MARGIN_S


def _start_receiving(peer: Peer, index: int, freq_hz: int) -> None:
    """`rx_on` on `freq_hz`, which every co-processor answers `ack` (or refuses with an error), and a moment for the
    receiver to be on."""
    ack, errors = peer.request("rx_on", {"radio": index, "freq_hz": freq_hz, "force": False}, "ack")
    _require(ack is not None and not errors,
             f"rx_on refused: {errors[0].fields if errors else 'no ack'}")
    peer.pause(LISTEN_SETTLE_S)


def _set_event_mask(peer: Peer, event_mask: tuple[str, ...]) -> None:
    """Through `peer`: enable exactly the `event_mask` bits (device scope)."""
    mask = {"radio": bridle.DEVICE_SCOPE, "params": [{"id": "event_mask", "value": {bit: True for bit in event_mask}}]}
    ack, errors = peer.request("set_params", mask, "params_ack")
    _require(ack is not None and not errors, f"event_mask {event_mask} refused")


def _configure_154(bench: Bench, peer: Peer, radio: Radio154, event_mask: tuple[str, ...]) -> None:
    """Through `peer`: set the 802.15.4 radio up as an io-homecontrol host does (vector `set_params_io2g4`),
    enable the `event_mask` bits, and start receiving on channel 20."""
    params = _vector("set_params_io2g4")["params"]
    ack, errors = peer.request("set_params", {"radio": radio.index, "params": params}, "params_ack")
    _require(ack is not None and not errors, f"radio {radio.index} refuses the 802.15.4 setup of its vector")
    _set_event_mask(peer, event_mask)
    _start_receiving(peer, radio.index, CH20)


def _boot_154(bench: Bench, event_mask: tuple[str, ...] = ()) -> Radio154:
    """Reboot the co-processor through the first link, configure its 802.15.4 radio and start receiving."""
    peer = bench.peer
    peer.drain()
    peer.send("soft_reset", {})
    boot = wait_boot_ready(peer, BOOT_TIMEOUT_S)
    radios = _ready_ok(boot, "after soft_reset")
    descriptor = next((r for r in radios if r["profiles"].get("ieee802154_oqpsk_250k")), None)
    if descriptor is None:
        raise Skip("no radio offers ieee802154_oqpsk_250k")
    radio = Radio154(descriptor["radio"], descriptor, boot)
    _configure_154(bench, peer, radio, event_mask)
    bench.air.sync(peer, radio.index, CH20)  # its clock restarted with the reset
    return radio


def _rx_of(events: list[Message], freq_hz: int | None = None) -> list[Message]:
    return [e for e in events if e.name == "rx_frame" and (freq_hz is None or e.fields["freq_hz"] == freq_hz)]


def _payload(psdu: bytes) -> str:
    """The `rx_frame` payload of a good frame carrying `psdu`: the PSDU and its FCS, in hex."""
    return air.with_fcs(psdu).hex()


EXAMPLE_PSDU = bytes.fromhex(bridle.EXAMPLE_PSDU)


def check_q1(bench: Bench) -> str:
    """Custom SFD: frames with SFD 0x56 are received, frames with 0xA7 are not even reported."""
    _boot_154(bench, ("rx_start",))
    heard = {}
    for sfd in (air.IO_SFD, OTHER_SFD):
        bench.air.send(CH20, EXAMPLE_PSDU, sfd=sfd)
        heard[sfd] = [e for e in bench.settle() if e.name in ("rx_frame", "rx_start")]
    rx = _rx_of(heard[air.IO_SFD])
    _require(len(rx) == 1 and rx[0].fields["payload"] == _payload(EXAMPLE_PSDU) and rx[0].fields["fcs"] == "ok",
             f"the frame with SFD 0x56 was not received once and intact: {[e.fields for e in heard[air.IO_SFD]]}")
    _require(not heard[OTHER_SFD], f"a frame with SFD 0xA7 was reported: {[e.name for e in heard[OTHER_SFD]]}")
    return "SFD 0x56 received, SFD 0xA7 not reported"


def check_q2(bench: Bench) -> str:
    """FCS: a corrupted FCS never yields fcs `ok`; with `rx_fcs_bad` enabled it arrives as fcs `bad` (every 802.15.4 radio
    reports `rx_frame.bad`, the profile's `-events`)."""
    _boot_154(bench, ("rx_fcs_bad",))
    bench.air.send(CH20, EXAMPLE_PSDU)
    good = _rx_of(bench.settle())
    _require(len(good) == 1 and good[0].fields["fcs"] == "ok", "a frame with a good FCS is not received with fcs ok")
    bench.air.send(CH20, EXAMPLE_PSDU, fcs_bad=True)
    bad = _rx_of(bench.settle())
    _require(all(e.fields["fcs"] != "ok" for e in bad), "a frame with a corrupted FCS was reported with fcs ok")
    if "rx_frame.bad" not in profile_entry(IEEE_154)["-events"]:
        return "a corrupted FCS is never reported ok (the profile reports no rx_frame.bad, so none is expected)"
    _require(len(bad) == 1 and bad[0].fields["fcs"] == "bad",
             f"with rx_fcs_bad enabled the corrupted frame must arrive as fcs bad, got {[e.fields['fcs'] for e in bad]}")
    return "a corrupted FCS is reported bad, never ok"


def _transmit(bench: Bench, radio: Radio154, **fields) -> tuple[Message, float]:
    """Send a `tx` on channel 20 and wait for its `tx_done`; returns it and the time the command went out."""
    sent_at = bench.air.now_us()
    done, errors = bench.peer.request("tx", {"radio": radio.index, "freq_hz": CH20, "then_rx": False, **fields},
                                      "tx_done", BOOT_TIMEOUT_S * 2)
    _require(done is not None, f"tx got no tx_done ({[e.fields for e in errors]})")
    return done, sent_at


def check_q3(bench: Bench) -> str:
    """TX: the reference receiver sees exactly the payload, a correct FCS and the PHR."""
    radio = _boot_154(bench)
    since = bench.air.now_us()
    _transmit(bench, radio, payload=EXAMPLE_PSDU.hex())
    frames = bench.air.transmissions(since)
    _require(len(frames) == 1, f"{len(frames)} frames on the air, expected 1")
    frame = frames[0]
    _require(frame.freq_hz == CH20 and frame.sfd == air.IO_SFD, f"sent on {frame.freq_hz} Hz with SFD {frame.sfd:#x}")
    _require(frame.payload == EXAMPLE_PSDU, f"payload {frame.payload.hex()}, not {EXAMPLE_PSDU.hex()}")
    _require(frame.fcs_ok, "the FCS is wrong")
    _require(frame.phr == len(EXAMPLE_PSDU) + air.FCS_BYTES, f"PHR announces {frame.phr} bytes")
    return f"{len(EXAMPLE_PSDU)}-byte payload, FCS and PHR as expected"


def check_q4(bench: Bench) -> str:
    """Strobe: vector `tx_io2g4_wake_strobe` goes out as its 510 frames on the schedule of §5, no drift."""
    radio = _boot_154(bench)
    _require(radio.caps.get("strobe"), "the radio does not offer cap strobe")
    jitter = radio.descriptor["strobe_jitter_us"]
    _require(0 < jitter <= MAX_STROBE_JITTER_US,
             f"strobe_jitter_us is {jitter}, not between 1 and {MAX_STROBE_JITTER_US}")
    min_gap = radio.descriptor["strobe_min_gap_us"]
    tx = {**_vector("tx_io2g4_wake_strobe"), "radio": radio.index}
    strobe = tx["strobe"]
    vector_gap = air.strobe_gap_us(strobe)
    _require(min_gap <= vector_gap,
             f"strobe_min_gap_us is {min_gap}, more than the {vector_gap:g} µs gap of vector tx_io2g4_wake_strobe")
    since = bench.air.now_us()
    done, _ = _transmit(bench, radio, **{k: v for k, v in tx.items() if k not in ("radio", "freq_hz")})
    frames = bench.air.transmissions(since)
    count, period_us = strobe["count"], strobe["period_ns"] / 1000
    _require(len(frames) == count + 1, f"{len(frames)} frames on the air, expected {count} strobe frames and the main")
    slots, main = frames[:count], frames[count]
    template_len = len(strobe["frame_template"]) // 2
    offset, width = strobe["counter_offset"], strobe["counter_width"]
    for k, frame in enumerate(slots):
        _require(len(frame.payload) == template_len, f"strobe frame {k} is {len(frame.payload)} bytes long")
        counter = int.from_bytes(frame.payload[offset:offset + width], "big")
        _require(counter == count - 1 - k, f"strobe frame {k} counts {counter}, not {count - 1 - k}")
        if k:
            step = frame.start_us - slots[k - 1].start_us
            _require(abs(step - period_us) <= jitter, f"frames {k - 1} and {k} start {step:.1f} µs apart, "
                                                      f"not {period_us:.1f} ± {jitter}")
    drift = slots[-1].start_us - (slots[0].start_us + (count - 1) * period_us)
    _require(abs(drift) <= jitter, f"frame {count - 1} starts {drift:.1f} µs from its nominal time (drift)")
    gap = main.start_us - slots[-1].start_us
    _require(abs(gap - strobe["main_gap_ns"] / 1000) <= jitter,
             f"the main frame starts {gap:.1f} µs after the last strobe frame, not {strobe['main_gap_ns'] / 1000}")
    _require(main.payload.hex() == tx["payload"], "the main frame carries another payload")
    _require((done.fields["strobe_sent"], done.fields["strobe_late"]) == (count, 0),
             f"tx_done reports {done.fields['strobe_sent']} sent and {done.fields['strobe_late']} late")
    least = _q4_least_gap(bench, radio, jitter, min_gap) if min_gap else ""
    return f"{count} frames every {period_us:.1f} µs, drift {drift:.1f} µs, main frame after {gap:.1f} µs{least}"


def _q4_least_gap(bench: Bench, radio: Radio154, jitter: int, min_gap_us: int) -> str:
    """A short train whose strobe frames follow each other at the radio's `strobe_min_gap_us` goes out on its
    schedule: every slot within `strobe_jitter_us` of its nominal start, none late (SPECIFICATION.md §5)."""
    strobe = strobe_with_gap(min_gap_us)
    count, period_us = strobe["count"], strobe["period_ns"] / 1000
    since = bench.air.now_us()
    done, _ = _transmit(bench, radio, strobe=strobe, payload=EXAMPLE_PSDU.hex())
    frames = bench.air.transmissions(since)
    _require(len(frames) == count + 1, f"at the least gap: {len(frames)} frames on the air, expected {count} and the main")
    for k in range(1, count):
        step = frames[k].start_us - frames[k - 1].start_us
        _require(abs(step - period_us) <= jitter, f"at the least gap ({min_gap_us} µs): frames {k - 1} and {k} start "
                                                  f"{step:.1f} µs apart, not {period_us:.1f} ± {jitter}")
    _require(done.fields["strobe_late"] == 0, f"at the least gap ({min_gap_us} µs): tx_done reports "
                                              f"{done.fields['strobe_late']} late")
    return f"; {count} frames at the least gap of {min_gap_us} µs on time"


def check_q5(bench: Bench) -> str:
    """Turnaround: with then_rx, a reply sent 300 µs after the main frame ends is received. The reply
    is placed before the transmission it answers, which the transmission's `t_main_start_us` makes
    possible: a reference radio behind a link cannot react to a `tx_done` in 300 µs."""
    radio = _boot_154(bench)
    start = bench.air.soonest_us() + SETTLE_US
    end = air.frame_times(start, len(EXAMPLE_PSDU))[2]
    reply = bytes.fromhex("01696f0a00aaaaaa55555500ffff")
    bench.air.send(CH20, reply, at_us=end + THEN_RX_TURNAROUND_US)
    done, _ = _transmit(bench, radio, then_rx=True, payload=EXAMPLE_PSDU.hex(),
                        t_main_start_us=bench.air.to_device_us(start))
    off = bench.air.to_air_us(done.fields["t_main_end_us"]) - end
    _require(abs(off) <= MAX_STROBE_JITTER_US, f"the main frame ended {off:.0f} µs from where `t_main_start_us` put it")
    got = _rx_of(bench.settle())
    _require([e.fields["payload"] for e in got] == [_payload(reply)],
             f"the reply {THEN_RX_TURNAROUND_US} µs after the main frame was not received: {[e.fields for e in got]}")
    return f"a reply {THEN_RX_TURNAROUND_US} µs after the main frame's end received"


def check_c2(bench: Bench) -> str:
    """Ordering: at 200 frames/s of background traffic, no rx follows the tx_done of a transmission it
    preceded, and none is reported during the co-processor's own transmission (the session linter's
    `ordering` rule over this run)."""
    radio = _boot_154(bench)
    mark = len(bench.peer.recording)
    frames, sends, spacing_us = 60, 8, 5_000
    base = bench.air.soonest_us() + 1_000
    bench.air.send_series(CH20, [bytes([0x01, 0x69, 0x6F, frames - 1 - i]) for i in range(frames)],
                          spacing_us=spacing_us, at_us=base)
    for k in range(sends):
        # Alternately just after a background frame ended (its rx must precede this tx_done), and
        # just before the next one starts (which arrives during the transmission and must not be reported).
        bench.air.sleep_us(base + k * 35_000 + (1_000 if k % 2 == 0 else 4_500) - bench.air.now_us())
        bench.peer.send("tx", {"radio": radio.index, "freq_hz": CH20, "then_rx": True, "payload": EXAMPLE_PSDU.hex()})
    events = bench.settle(max(base + frames * spacing_us - bench.air.now_us(), 0) + SETTLE_US)  # the air ends quiet
    done = [e for e in events if e.name == "tx_done"]
    received = _rx_of(events)
    _require(len(done) == sends, f"{len(done)} tx_done for {sends} transmissions")
    _require(len(received) >= frames // 3, f"only {len(received)} of {frames} background frames received")
    violations = [v for v in session.check({"messages": bench.peer.recording[mark:]}) if v.rule == "ordering"]
    _require(not violations, "; ".join(str(v) for v in violations[:3]))
    return f"{sends} transmissions among {len(received)} received frames, no ordering violation"


def _flood(bench: Bench, radio: Radio154) -> tuple[int, list[Message], int, list[int]]:
    """Stop the host draining, send a hello and a get_stats, put more frames on the air than the queue holds, send
    `FLOOD_LATE_COMMANDS` more get_stats behind them, and resume: (frames sent, everything received, hello's seq, the
    seqs of the get_stats). The late commands find the queue full of events and more replies waiting than a
    co-processor reserves, so each reply needs a slot the events must give up (SPECIFICATION.md §6)."""
    frames = min(max(FLOOD_MIN_FRAMES, 4 * radio.queue_depth), 255)  # one counter byte per frame
    bench.peer.link.hold(True)
    hello = bench.peer.send("hello", {})
    stats = [bench.peer.send("get_stats", {"reset_after_read": False})]
    base = bench.air.soonest_us() + 1_000
    bench.air.send_series(CH20, [bytes([0x01, 0x69, 0x6F, frames - 1 - i]) for i in range(frames)],
                          spacing_us=FLOOD_SPACING_US, at_us=base)
    bench.air.sleep_us(base + frames * FLOOD_SPACING_US + SETTLE_US - bench.air.now_us())
    stats += [bench.peer.send("get_stats", {"reset_after_read": False}) for _ in range(FLOOD_LATE_COMMANDS)]
    bench.peer.link.hold(False)
    return frames, bench.drain(), hello, stats


def _replies_once(events: list[Message], hello: int, stats: list[int]) -> None:
    """Every command sent while the host did not read has exactly one reply."""
    for name, seq in (("ready", hello), *(("stats", seq) for seq in stats)):
        got = [e for e in events if e.name == name and e.fields.get("cmd_seq") == seq]
        _require(len(got) == 1, f"{len(got)} {name} answered the command sent while the host did not read, not 1")


def check_c4(bench: Bench) -> str:
    """Overflow: with the host not draining, rx_overflow is reported afterwards and every frame is
    either delivered or counted; replies are never lost."""
    radio = _boot_154(bench)
    frames, events, hello, stats = _flood(bench, radio)
    _replies_once(events, hello, stats)
    delivered = len(_rx_of(events))
    dropped = sum(e.fields["dropped"] for e in events if e.name == "rx_overflow")
    _require(dropped > 0, f"no rx_overflow after {frames} frames with the host not reading")
    _require(delivered + dropped == frames, f"{delivered} rx_frame and {dropped} counted as dropped, not {frames} frames")
    reported, _ = bench.peer.request("get_stats", {"reset_after_read": False}, "stats")
    _require(reported is not None and reported.fields["rx_overflow"] == dropped,
             f"stats.rx_overflow is {reported.fields['rx_overflow'] if reported else None}, not {dropped}")
    return f"{frames} frames: {delivered} delivered, {dropped} counted; {1 + len(stats)} replies arrived"


def check_q7(bench: Bench) -> str:
    """Scan: vector `rx_scan_io2g4_idle` against an 8-frame train and its main frame on each listed
    frequency in turn, at random phase: every main frame is received, no strobe frame after the first
    received one is missed, and scanning resumes after the hold."""
    radio = _boot_154(bench)
    _require(radio.caps.get("rx_scan"), "the radio does not offer cap rx_scan")
    scan = {**_vector("rx_scan_io2g4_idle"), "radio": radio.index}
    strobe = _vector("tx_io2g4_short_wake_strobe")["strobe"]
    freqs, dwell_us, hold_us = scan["freqs_hz"], scan["dwell_us"], scan["hold_us"]
    period_us, gap_us, count = strobe["period_ns"] / 1000, strobe["main_gap_ns"] / 1000, strobe["count"]
    seq = bench.peer.send("rx_scan", scan)
    _require(not [e for e in bench.settle(1_000) if e.name == "error" and e.fields["cmd_seq"] == seq], "rx_scan refused")
    rng = random.Random(RANDOM_PHASE_SEED)
    for trial in range(SCAN_TRIALS):
        freq = freqs[trial % len(freqs)]
        start = bench.air.soonest_us() + rng.uniform(0, dwell_us * len(freqs)) + 100
        train = [bytes([0, (count - 1 - k) >> 8, (count - 1 - k) & 0xFF]) for k in range(count)] + [EXAMPLE_PSDU]
        main_end = bench.air.send_series(freq, train, spacing_us=period_us, at_us=start, main_gap_us=gap_us)[-1][2]
        got = _rx_of(bench.settle(main_end - bench.air.now_us() + bench.link_settle_us), freq)
        counters = [int.from_bytes(bytes.fromhex(e.fields["payload"])[1:3], "big") for e in got[:-1]]
        _require(got and got[-1].fields["payload"] == _payload(EXAMPLE_PSDU),
                 f"trial {trial} on {freq} Hz: the main frame was not received (heard {len(got)} frames)")
        _require(not counters or counters == list(range(counters[0], -1, -1)),
                 f"trial {trial}: strobe frames received {counters}, a frame after the first was missed")
        bench.air.sleep_us(hold_us + (len(freqs) + 1) * dwell_us)  # the scan resumes by the next trial
    return f"{SCAN_TRIALS} trains at random phase on {len(freqs)} frequencies, every main frame received"


def check_q9(bench: Bench) -> str:
    """Short frames: with `rx_min_psdu` 6 (vector `set_params_io2g4_min_psdu`) and every event enabled, a reference
    radio's strobe of 510 frames of 5 bytes (vector `tx_io2g4_wake_strobe`'s schedule) and its main frame give the host the
    main frame's `rx_start` and `rx_frame` and nothing else; `stats.rx_short` counts the strobe, `rx_ok` the main frame. A
    frame of exactly 6 bytes is reported, a value over 127 is `out_of_range`, and a `gfsk_raw` radio answers `unsupported`."""
    radio = _boot_154(bench, ("rx_start", "rx_fcs_bad", "rx_abort"))
    peer = bench.peer
    vector = _vector("set_params_io2g4_min_psdu")
    ack, errors = peer.request("set_params", {"radio": radio.index, "params": vector["params"]}, "params_ack")
    _require(ack is not None and not errors, "set_params with rx_min_psdu refused")
    applied = {p["id"]: p["value"] for p in ack.fields["applied"]}
    _require(applied.get("rx_min_psdu") == 6, f"params_ack echoes rx_min_psdu {applied.get('rx_min_psdu')}, not 6")
    _start_receiving(peer, radio.index, CH20)
    strobe = _vector("tx_io2g4_wake_strobe")["strobe"]
    count, period_us, gap_us = strobe["count"], strobe["period_ns"] / 1000, strobe["main_gap_ns"] / 1000

    def counters() -> dict:
        stats, _ = peer.request("get_stats", {"reset_after_read": False}, "stats")
        _require(stats is not None and "rx_short" in stats.fields, "no stats with rx_short")
        return stats.fields

    before = counters()
    bench.settle()
    train = [bytes([0, (count - 1 - k) >> 8, (count - 1 - k) & 0xFF]) for k in range(count)] + [EXAMPLE_PSDU]
    start = bench.air.soonest_us() + 100
    end = bench.air.send_series(CH20, train, spacing_us=period_us, at_us=start, main_gap_us=gap_us)[-1][2]
    bench.air.sleep_us(end - bench.air.now_us() + SETTLE_US)
    events = bench.settle()
    kept = [e for e in events if e.name in ("rx_start", "rx_frame", "rx_abort")]
    _require([e.name for e in kept] == ["rx_start", "rx_frame"] and kept[1].fields["payload"] == _payload(EXAMPLE_PSDU),
             f"a strobe of {count} frames under rx_min_psdu 6 gave the host {[e.name for e in kept][:6]}, "
             "not the main frame's rx_start and rx_frame alone")
    after = counters()
    short, ok = after["rx_short"] - before["rx_short"], after["rx_ok"] - before["rx_ok"]
    _require(count * 98 // 100 <= short <= count, f"stats.rx_short rose by {short} for a strobe of {count} frames")
    _require(ok == 1, f"stats.rx_ok rose by {ok}, not by the main frame alone")
    _require(after["rx_fcs_bad"] == before["rx_fcs_bad"] and after["rx_abort"] == before["rx_abort"],
             "dropped frames were counted in rx_fcs_bad or rx_abort")
    edge = bytes.fromhex("00000001")  # 4 bytes + FCS = 6: not below the threshold
    bench.air.send(CH20, edge)
    got = bench.settle()
    _require([e.name for e in got if e.name in ("rx_start", "rx_frame", "rx_abort")] == ["rx_start", "rx_frame"],
             "a frame of exactly rx_min_psdu bytes was not reported")
    bad = [{"id": "rx_min_psdu", "value": 128}]
    reply, errors = peer.request("set_params", {"radio": radio.index, "params": bad}, "params_ack")
    _require(reply is None and [e.fields["code"] for e in errors] == ["out_of_range"]
             and errors[0].fields["detail"] == bridle.PARAM_ID["rx_min_psdu"],
             "rx_min_psdu 128 was not refused with out_of_range naming the param")
    note = ""
    gfsk = next((r for r in _ready_ok(radio.ready, "of the boot") if r["profiles"].get("gfsk_raw")), None)
    if gfsk is not None:
        reply, errors = peer.request("set_params", {"radio": gfsk["radio"], "params": [
            {"id": "rx_min_psdu", "value": 6}]}, "params_ack")
        _require(reply is None and [e.fields["code"] for e in errors] == ["unsupported"],
                 "rx_min_psdu on a gfsk_raw radio was not refused with unsupported")
        note = ", unsupported on the gfsk_raw radio"
    return f"{short} of {count} strobe frames counted in rx_short, only the main frame reported{note}"


# === Signal readings: get_rssi (Q10, F10) ===

RSSI_LONG_LISTEN_US = 500_000  # how long the receiver listens before the reading "on a channel listened on for a long time"
RSSI_READINGS = 5  # readings per case (odd): the upper edge is judged on their median, so 3 foreign-loud readings are needed to fail it
# Space between two readings of a case. A foreign 2.4 GHz or 868 MHz signal comes in bursts, and one burst must reach
# one reading only: this is longer than the longest burst of IEEE 802.11 (a PPDU lasts at most 5.484 ms
# (aPPDUMaxTime) on OFDM PHYs; a 2346-octet MPDU at 1 Mb/s DSSS about 19 ms).
RSSI_SPACING_US = 40_000
RSSI_REPLY_ALLOWANCE_US = 20_000  # what a reply may take, a slow one included, before a later reading would miss the carrier
RSSI_QUIET_READINGS = 20  # readings per frequency of the quiet-air record (kept short: 20 x 10 ms)
RSSI_QUIET_SPACING_US = 10_000


def _rssi_carrier_us(air_driver: air.AirDriver) -> int:
    """How long a carrier stays on for one case: the first reading and its settling, then the other readings, each
    after the spacing and the longest reply a port and the link may add. Every reading of the case falls inside it."""
    return SETTLE_US + (RSSI_READINGS - 1) * (RSSI_SPACING_US + RSSI_REPLY_ALLOWANCE_US + int(air_driver.latency_slack_us))


# The lower-edge rule (SPECIFICATION.md §11, Q10 and F10) in one number: how many of a case's readings, the first excepted, may
# fall below the window's lower edge. The reference carrier is a strobe of frames with a gap of about 60 µs between two,
# so a reading that lands in a gap reads quiet however fresh it is (ADR 0009): one of five may.
RSSI_LATER_READINGS_BELOW_ALLOWED = 1


# The forced retune case of Q10 and F10 (SPECIFICATION.md §11): how often it is taken when the forced `rx_on` found no reception
# in progress to abort. The reference radio's carrier is a strobe of 32-byte frames: 1280 µs of airtime (SHR 160 µs, PHR,
# PSDU and FCS) in a 1340 µs period. A reception is in progress from the SFD's end to the last bit, 1120 µs of each
# period, so a command at a random instant finds none in 220 / 1340 = 16.4 % of attempts, and a correct port fails 5 such
# attempts in a row in 0.164^5 = 1.2e-4 of runs (ADR 0009). Only such an attempt is taken again; any other fault fails
# the case at once.
FORCED_RETUNE_ATTEMPTS = 5
NOTHING_IN_PROGRESS = "no reception in progress to abort"  # forced_retune_fault()'s verdict on an unjudged attempt


def forced_retune_fault(events: list[Message], radio: int, freq_hz: int, ack_seq: int | None = None) -> str | None:
    """The verdict on one forced `rx_on` from `freq_hz` to another frequency, from the events of `radio` on `freq_hz`
    around it (from before it until after its reply), in the order they arrived: None when the reception it cut was
    reported as `rx_abort(forced_retune)`, NOTHING_IN_PROGRESS when no reception was in progress (the last reception
    ended with an `rx_frame` or with `rx_abort(no_sync_after_preamble)`, or with another `rx_abort` that the radio queued
    before the `ack` of the `rx_on`, whose `cmd_seq` is `ack_seq`: the ack comes before any effect of the command, §3.1,
    so that reception ended before the retune; or none began), and otherwise the port's fault: a reception that began
    with `rx_start` and was cut without `rx_abort(forced_retune)`, or one reported with another reason."""
    ack_at = next((i for i, e in enumerate(events) if e.name == "ack" and e.fields.get("cmd_seq") == ack_seq), None)
    on_freq = [(i, e) for i, e in enumerate(events) if e.name in ("rx_start", "rx_frame", "rx_abort")
               and e.fields["radio"] == radio and e.fields["freq_hz"] == freq_hz]
    if any(e.name == "rx_abort" and e.fields["reason"] == "forced_retune" for _, e in on_freq):
        return None
    at, last = on_freq[-1] if on_freq else (None, None)
    if last is None or last.name == "rx_frame" or (last.name == "rx_abort" and (
            last.fields["reason"] == "no_sync_after_preamble" or (ack_at is not None and at < ack_at))):
        return NOTHING_IN_PROGRESS
    if last.name == "rx_start":
        return (f"the reception that began with rx_start({last.fields['stage']}) on {freq_hz} Hz ended with no "
                f"rx_abort(forced_retune)")
    return f"the reception on {freq_hz} Hz was reported as rx_abort({last.fields['reason']}), not forced_retune"


def lower_edge_fault(levels: list[int], lower_dbm: int) -> str | None:
    """The lower-edge half of the reading rule (SPECIFICATION.md §11), or None when it holds: the first reading, taken right
    after the event under test, is at or above the window's lower edge, and so are all later ones but
    `RSSI_LATER_READINGS_BELOW_ALLOWED`. The first shows the reading is fresh; a port whose later readings go stale
    has more than one below, while a gap in the carrier costs one."""
    below = [number for number, level in enumerate(levels, 1) if level < lower_dbm]
    if below[:1] == [1]:
        return f"reading 1, {levels[0]} dBm, is below the lower edge {lower_dbm} dBm: not a fresh reading of the channel ({levels})"
    if len(below) > RSSI_LATER_READINGS_BELOW_ALLOWED:
        return (f"readings {', '.join(map(str, below))} of {len(levels)} are below the lower edge {lower_dbm} dBm, at most "
                f"{RSSI_LATER_READINGS_BELOW_ALLOWED} later one may be: not a fresh reading of the channel ({levels})")
    return None


def signal_reading_fault(levels: list[int], lower_dbm: int, upper_dbm: int) -> str | None:
    """The rule for a series of `get_rssi` levels taken one after the other against a carrier (SPECIFICATION.md §11, Q10 and
    F10), or None when it holds. The lower edge: `lower_edge_fault()`. The median of all levels (an odd number) must
    be at or below the upper edge: a foreign signal that lifts a few readings cannot fail a correct port, one that
    returns nonsense does."""
    if len(levels) % 2 == 0:
        raise ValueError("the median needs an odd number of readings")
    fault = lower_edge_fault(levels, lower_dbm)
    if fault is not None:
        return fault
    median = sorted(levels)[len(levels) // 2]
    if median > upper_dbm:
        return f"the median of {len(levels)} readings, {median} dBm, is above the upper edge {upper_dbm} dBm ({levels})"
    return None


def quiet_reading_fault(levels: list[int], threshold_dbm: int) -> str | None:
    """The rule for a series of `get_rssi` levels taken on a quiet channel (SPECIFICATION.md §11, Q10 and F10), or None when
    it holds: the median of the levels (an odd number) is below the threshold, so a foreign signal that lifts a
    reading or two cannot fail a correct port, while a port that reads loud on a quiet channel does."""
    if len(levels) % 2 == 0:
        raise ValueError("the median needs an odd number of readings")
    median = sorted(levels)[len(levels) // 2]
    if median >= threshold_dbm:
        return f"a quiet channel reads {median} dBm (median of {len(levels)} readings, {levels}), not below the threshold {threshold_dbm} dBm"
    return None


def _attempts_clause(what: str, failed: list[str], allowed: int) -> str:
    """One clause of a result's detail per case of Q8, F8, Q10 and F10, in the form `case <what>: <n> attempt(s)`, followed by
    ` (attempt 1: <why>; attempt 2: <why>)` for each attempt that failed before the last. `failed` holds the faults of
    the attempts that failed; when all `allowed` did, the last one is the case's verdict and is reported by it."""
    taken = min(len(failed) + 1, allowed)
    reasons = "; ".join(f"attempt {number}: {why}" for number, why in enumerate(failed[:taken - 1], 1))
    return f"case {what}: {taken} attempt{'s' if taken != 1 else ''}" + (f" ({reasons})" if reasons else "")


class _Attempts:
    """The attempts of one case that a carrier's gaps may make retry (SPECIFICATION.md §11): Q8, F8, Q10 and F10 each give a
    case `allowed` tries (the driver's `carrier_attempts`) and report how many it took and why each earlier one failed.
    A retry is not a failure of the port, so the report is part of the result, passing or failing."""

    def __init__(self, what: str, allowed: int):
        self.what, self.allowed = what, allowed
        self.failed: list[str] = []  # why each attempt that failed gave up

    def run(self, attempt) -> None:
        """Call `attempt()` until it returns None (it passed) or `allowed` calls returned why they failed. A CheckFailed
        it raises ends the case, and says which attempts failed before it."""
        for _ in range(self.allowed):
            try:
                why = attempt()
            except CheckFailed as exc:
                earlier = f"; {_attempts_clause(self.what, self.failed, len(self.failed) + 1)}" if self.failed else ""
                raise CheckFailed(f"{self.what}: {exc}{earlier}") from exc
            if why is None:
                return
            self.failed.append(why)

    def clause(self) -> str:
        return _attempts_clause(self.what, self.failed, self.allowed)

    def require(self, condition: bool, text: str) -> None:
        """_require() for what a case concludes after its attempts: a failure carries the attempts' clause."""
        _require(condition, f"{text}; {self.clause()}")


@dataclass
class _BusyCase:
    """What the last attempt of a clear-channel case (Q8, F8) saw."""
    attempts: _Attempts
    since: float  # when the last attempt began, on the driver's clock
    carrier_end: float  # when its carrier ends
    done: Message | None  # the `tx_done` that answered it: a port that transmitted into the carrier
    errors: list[Message]


def _busy_case(bench: Bench, what: str, start_carrier, request_tx) -> _BusyCase:
    """A case of Q8 and F8: with a carrier above the threshold on the air, the `tx` is refused with
    error(channel_busy). A carrier's gaps may let it out (a `tx_done`): the case retries `carrier_attempts` times and
    says for each transmission what the driver's carrier_position() can tell about it.
    `start_carrier()` starts the carrier and returns its end; `request_tx()` sends the `tx` and returns
    (`tx_done` or None, errors)."""
    attempts = _Attempts(what, bench.air.carrier_attempts)
    case = _BusyCase(attempts, 0.0, 0.0, None, [])

    def attempt() -> str | None:
        case.since = bench.air.now_us()
        case.carrier_end = start_carrier()
        case.done, case.errors = request_tx()
        if case.done is None:
            return None
        bench.air.sleep_us(case.carrier_end - bench.air.now_us())  # it went out: let the carrier end, try again
        return "the port transmitted " + bench.air.carrier_position(case.done.fields["t_main_start_us"], case.since,
                                                                    case.carrier_end)

    attempts.run(attempt)
    got = [e.fields for e in case.errors] or (f"a tx_done: {attempts.failed[-1]}" if case.done is not None else "nothing")
    attempts.require(case.done is None and [e.fields["code"] for e in case.errors] == ["channel_busy"],
                     f"{what}: expected error(channel_busy), got {got}")
    return case


def _quiet_air_record(bench: Bench, radio: Radio154 | RadioGfsk, freqs: list[int], lower_dbm: int, upper_dbm: int,
                      listen_on) -> str:
    """With the carrier off, the readings of each frequency the check uses that are at or above the lower edge and at
    or above the upper-edge comparison level: what foreign signals do to the check's window on this bench. Recorded
    in the result and never judged."""
    parts = []
    for freq in freqs:
        listen_on(freq)
        levels = []
        for _ in range(RSSI_QUIET_READINGS):
            levels.append(_get_rssi(bench, radio)[0])
            bench.air.sleep_us(RSSI_QUIET_SPACING_US)
        parts.append(f"{freq / 1e6:g} MHz {sum(v >= lower_dbm for v in levels)} at or above {lower_dbm} dBm, "
                     f"{sum(v >= upper_dbm for v in levels)} at or above {upper_dbm} dBm")
    return f"quiet air, {RSSI_QUIET_READINGS} readings each: " + "; ".join(parts)


def _get_rssi(bench: Bench, radio: Radio154, prelude=None, seen: list[Message] | None = None) -> tuple[int, float]:
    """Send `get_rssi` (right after what `prelude` sends, without waiting for it): the level in the reply, and
    the µs from the command to the reply as the host sees them (the bound of SPECIFICATION.md §4 adds the link's own transit).
    Every message that arrives before the reply is appended to `seen` when it is given."""
    peer = bench.peer
    if prelude is not None:
        prelude()
    seq = peer.send("get_rssi", {"radio": radio.index})
    sent_at = peer.last_command_at

    def answers(msg: Message) -> bool:
        if seen is not None:
            seen.append(msg)
        return msg.fields.get("cmd_seq") == seq

    reply = peer.wait_for(ANSWER_TIMEOUT_S, answers)
    _require(reply is not None, "get_rssi got no reply")
    _require(reply.name == "rssi", f"get_rssi on a receiving radio was answered {reply.name}, {reply.fields}")
    return reply.fields["rssi_dbm"], (reply.at - sent_at) * 1e6


def _rssi_readings(bench: Bench, radio: Radio154, profile: str, freq: int, other: int, threshold_dbm: int, *,
                   carrier, transmit) -> str:
    """Conformance of `get_rssi` (SPECIFICATION.md §3.1) on one radio: with the reference radio holding a carrier on the
    frequency, the readings taken right after a retune, right after a send and on a channel listened on for a long time
    must hold signal_reading_fault()'s rule, a quiet channel quiet_reading_fault()'s, and each reply must come within the profile's bound. The carrier is on when the command arrives,
    so a level taken before the command (a cache, or "no reading yet") shows as quiet or as a level that is no level.

    `carrier(freq, duration_us)` starts a carrier and returns when it ends; `transmit(freq)` sends a frame with
    `then_rx` and waits for its `tx_done`."""
    carrier_dbm = threshold_dbm + CCA_MARGIN_DB
    plausible = carrier_dbm + bench.air.power_overshoot_db + 10  # the radio's power step may exceed the request
    bound_us = bridle.rssi_reply_bound_us(profile_entry(profile))
    carrier_us = _rssi_carrier_us(bench.air)
    quiet = []
    for number in range(RSSI_READINGS):
        if number:
            bench.air.sleep_us(RSSI_SPACING_US)
        quiet.append(_get_rssi(bench, radio)[0])
    fault = quiet_reading_fault(quiet, threshold_dbm)
    _require(fault is None, fault)

    def listen_on(freq_hz: int) -> None:
        # Forced, so a reception left over from the previous case (a carrier without a sync word keeps a `gfsk_raw`
        # radio in a frame until its sync timeout) leaves no retune waiting: a reading behind one is `radio_busy` (§3.1).
        ack, errors = bench.peer.request("rx_on", {"radio": radio.index, "freq_hz": freq_hz, "force": True}, "ack")
        _require(ack is not None and not errors, f"rx_on refused: {errors[0].fields if errors else 'no ack'}")
        bench.peer.pause(LISTEN_SETTLE_S)

    def take_readings(first: tuple[int, float], end: float) -> list[tuple[int, float]]:
        """The first reading and the others of the case, each after the spacing and inside the carrier."""
        readings = [first]
        for _ in range(RSSI_READINGS - 1):
            bench.air.sleep_us(RSSI_SPACING_US)
            if bench.air.now_us() >= end:
                raise AirLimit("the carrier ended before the last reading of the case: the link is too slow for the spacing")
            readings.append(_get_rssi(bench, radio))
        return readings

    def after_retune() -> list[tuple[int, float]]:
        listen_on(freq)
        end = carrier(other, carrier_us)  # on the new frequency, which the radio is not on yet
        readings = take_readings(_get_rssi(bench, radio, lambda: bench.peer.send(
            "rx_on", {"radio": radio.index, "freq_hz": other, "force": False})), end)
        bench.air.sleep_us(end - bench.air.now_us())
        bench.end_carrier()
        return readings

    def after_send() -> list[tuple[int, float]]:
        listen_on(freq)
        if bench.air.lockstep:
            # The carrier starts after the send, so a level held over from before the send reads quiet.
            transmit(freq)
            end = carrier(freq, carrier_us)
        else:
            # A reference radio cannot start a carrier right after a `tx_done` it does not see, so the carrier is on
            # throughout: the reading right after the send still shows a level that means "no reading".
            end = carrier(freq, carrier_us)
            transmit(freq)
        readings = take_readings(_get_rssi(bench, radio), end)
        bench.air.sleep_us(end - bench.air.now_us())
        bench.end_carrier()
        return readings

    def after_long_listen() -> list[tuple[int, float]]:
        listen_on(freq)
        bench.air.sleep_us(RSSI_LONG_LISTEN_US)
        end = carrier(freq, carrier_us)
        readings = take_readings(_get_rssi(bench, radio), end)
        bench.air.sleep_us(end - bench.air.now_us())
        bench.end_carrier()
        return readings

    def during_scan() -> list[tuple[int, float]]:
        # A scan over the one frequency: the reading is of the frequency the scan is on, which a scan over several
        # could not tell the host (SPECIFICATION.md §3.1), and it must still be a reading of the carrier. The scan starts
        # from the other, quiet frequency and before the carrier, so it waits for no frame (an `rx_scan` that
        # arrives during one starts after it, §3.1): neither a frame left over from the previous case on `freq` nor
        # the carrier, which an external transmitter has on the air before the command, holds it back.
        listen_on(other)
        ack, errors = bench.peer.request(
            "rx_scan", {"radio": radio.index, "dwell_us": 1000, "hold_us": 0, "freqs_hz": [freq]}, "ack")
        _require(ack is not None and not errors, f"rx_scan refused: {errors[0].fields if errors else 'no ack'}")
        bench.peer.pause(LISTEN_SETTLE_S)
        end = carrier(freq, carrier_us)
        readings = take_readings(_get_rssi(bench, radio), end)
        bench.air.sleep_us(end - bench.air.now_us())
        bench.end_carrier()
        return readings

    def forced_retune_in_reception() -> str | None:
        """One attempt: a carrier holds the radio in "receiving" on `freq` (a frame in progress, or on `gfsk_raw` a
        preamble that waits for its sync word), a forced `rx_on` to `other` follows, and the radio reports the
        reception as `rx_abort(forced_retune)` and answers the `get_rssi` that follows. None when it did."""
        listen_on(freq)
        end = carrier(freq, carrier_us)
        heard = bench.settle()  # the carrier is on, the radio reports having heard it
        if not any(e.name == "rx_start" and e.fields["radio"] == radio.index and e.fields["freq_hz"] == freq
                   for e in heard):
            if bench.air.carrier_is_receivable or profile != IEEE_154:
                raise CheckFailed(f"the radio listening on {freq} Hz did not report the carrier with `rx_start`")
            # An external 802.15.4 carrier may be unmodulated or a preamble only, which has no SFD: no reception starts.
            unjudged.append("no rx_start on the external carrier, so no reception was in progress")
            bench.air.sleep_us(end - bench.air.now_us())
            bench.end_carrier()
            return None
        # A random delay of up to one strobe period, so that the instant of the command is independent of the carrier's
        # phase from one attempt to the next (ADR 0009).
        bench.air.sleep_us(delays.uniform(0, RefRadioAirDriver.carrier_period_us()))
        seen, sent = list(heard), []
        forced_replies_us.append(_get_rssi(bench, radio, lambda: sent.append(bench.peer.send(
            "rx_on", {"radio": radio.index, "freq_hz": other, "force": True})), seen)[1])
        seen += bench.settle()
        bench.air.sleep_us(end - bench.air.now_us())
        bench.end_carrier()
        fault = forced_retune_fault(seen, radio.index, freq, sent[0])
        if fault is None or fault == NOTHING_IN_PROGRESS:
            return fault  # judged and held, or not judged and taken again
        raise CheckFailed(f"{fault} (SPECIFICATION.md §3.1)")  # a fault of the port fails the case at once, never retried

    # The forced case runs first, with the events its verdict needs on (`rx_start`, every `rx_frame`, a bad one included,
    # and `rx_abort`), and off again after it, as after the boot, so that the other cases see no event traffic. A case
    # that fails leaves them on: the next check boots the co-processor, which clears them. A gap-free carrier (a
    # simulator's, a continuous preamble) holds a reception for every attempt; the reference radio's strobe does not
    # (FORCED_RETUNE_ATTEMPTS).
    _set_event_mask(bench.peer, ("rx_start", "rx_fcs_bad", "rx_abort"))
    delays = random.Random(RANDOM_PHASE_SEED)  # the delay before each forced rx_on, as Q7 places its trains
    forced_replies_us: list[float] = []  # of every attempt of the forced case, as for the others
    unjudged: list[str] = []  # why the forced case was not judged, when it was not
    forced = _Attempts("a forced rx_on during a reception", FORCED_RETUNE_ATTEMPTS)
    forced.run(forced_retune_in_reception)
    _set_event_mask(bench.peer, ())
    forced.require(len(forced.failed) < forced.allowed,
                   f"a forced rx_on during a reception: none of {forced.allowed} attempts found a reception in progress "
                   f"to abort (SPECIFICATION.md §3.1)")
    if bound_us is not None:
        for reply_us in forced_replies_us:
            _require(reply_us <= bound_us + bench.air.latency_slack_us,
                     f"get_rssi after a forced rx_on was answered after {reply_us:.0f} µs; the {profile} bound is "
                     f"{bound_us} µs, {bound_us + bench.air.latency_slack_us:.0f} µs with the link's latency; {forced.clause()}")

    cases = [("right after a retune", after_retune), ("right after a send", after_send),
             ("on a channel listened on for a long time", after_long_listen)]
    if radio.caps.get("rx_scan"):
        cases.append(("during an rx_scan", during_scan))
    quiet_record = _quiet_air_record(bench, radio, [freq, other], threshold_dbm, plausible, listen_on)
    slowest = max(forced_replies_us, default=0.0)
    attempts_made = [forced.clause()]
    for what, case in cases:
        # A carrier's gaps can put the first reading, or too many, below the lower edge: a driver says how often to try.
        # A retry is not a failure; the result says how many attempts each case took and why each earlier one failed.
        attempts = _Attempts(what, bench.air.carrier_attempts)
        replies_us: list[float] = []  # of every attempt: the reply bound holds for each reply, a retried one included
        readings: list[tuple[int, float]] = []

        def attempt() -> str | None:
            nonlocal readings
            readings = case()
            replies_us.extend(reply_us for _, reply_us in readings)
            return lower_edge_fault([level for level, _ in readings], threshold_dbm)

        attempts.run(attempt)
        attempts_made.append(attempts.clause())
        levels = [level for level, _ in readings]
        fault = signal_reading_fault(levels, threshold_dbm, plausible)
        _require(fault is None, f"get_rssi {what}, with a {carrier_dbm} dBm carrier on the frequency: {fault}; "
                                f"{'; '.join(attempts_made)}; {quiet_record}")
        if bound_us is not None:
            allowed = bound_us + bench.air.latency_slack_us
            for reply_us in replies_us:
                _require(reply_us <= allowed, f"get_rssi {what} was answered after {reply_us:.0f} µs; the {profile} bound "
                                              f"is {bound_us} µs, {allowed:.0f} µs with the link's latency; "
                                              f"{'; '.join(attempts_made)}; {quiet_record}")
        slowest = max(slowest, *replies_us)
    judged = (f"within the {bound_us} µs bound" if bound_us is not None else
              "the reply bound is still pending, so it was not judged")
    scan = "" if radio.caps.get("rx_scan") else " (the radio has no cap rx_scan: the scan case did not run)"
    # Every attempt of the forced case before the one that held found no reception in progress (any other fault fails at
    # once), so its attempts clause counts them for a series of runs to compare with the share ADR 0009 derives.
    forced_said = (f"a forced rx_on during a reception was not judged ({unjudged[0]})" if unjudged else
                   "a forced rx_on during a reception was reported as rx_abort(forced_retune)")
    detail = (f"{forced_said}; the carrier read at {carrier_dbm} dBm in {len(cases)} cases of {RSSI_READINGS} readings{scan}; slowest "
              f"reply {slowest:.0f} µs, {judged}; {'; '.join(attempts_made)}; {quiet_record}")
    if unjudged:
        # What was not judged is not passed (ADR 0012): the check is skipped, and says which parts were observed and held.
        raise Skip(f"{detail}; the other cases were observed and held")
    return detail


def check_q10(bench: Bench) -> str:
    """Signal reading: `get_rssi` is a fresh reading (SPECIFICATION.md §3.1), taken after the command arrives, with the
    receiver listening, on an 802.15.4 radio."""
    radio = _boot_154(bench)
    threshold = _vector("tx_cca")["cca_threshold_dbm"]

    def carrier(freq_hz: int, duration_us: float) -> float:
        return bench.air.carrier(freq_hz, threshold + CCA_MARGIN_DB, duration_us + bench.air.latency_slack_us)

    def transmit(freq_hz: int) -> None:
        _require(bench.peer.request("tx", {"radio": radio.index, "freq_hz": freq_hz, "then_rx": True,
                                           "payload": EXAMPLE_PSDU.hex()}, "tx_done")[0] is not None,
                 "tx got no tx_done")

    return _rssi_readings(bench, radio, IEEE_154, CH20, CH15, threshold, carrier=carrier, transmit=transmit)


def _link_in_use(bench: Bench, host: Peer, other: Peer, radio: Radio154) -> None:
    """`host` speaks first, so it is the host link: `other` gets error(link_in_use) and no events."""
    _configure_154(bench, host, radio, ("rx_start",))
    got, errors = other.request("hello", {}, "ready")
    _require(got is None, "a command on the other link was answered as on the host link")
    _require([e.fields["code"] for e in errors] == ["link_in_use"],
             f"a command on the other link was answered {[e.fields for e in errors] or 'with nothing'}, not error(link_in_use)")
    bench.air.send(CH20, EXAMPLE_PSDU)
    bench.settle(peer=host)
    _require(not other.take(), "events arrived on the link that is not the host link")


CLAIM_EXPIRY_S = 60  # SPECIFICATION.md §2.1: a host link expires after 60 s without a valid command
RELEASE_SETTLE_US = 50_000  # what a close may still take to stop a transmission, plus the links' latency
FIRST_HALF_S = CLAIM_EXPIRY_S // 2  # silence after which a `hello` on the other link must still be refused


def _expect_link_in_use(peer: Peer, msg: str, what: str) -> None:
    """`msg` on `peer` is answered error(link_in_use) and nothing else."""
    reply, errors = peer.request(msg, {} if msg == "hello" else {"reset_after_read": False},
                                 "ready" if msg == "hello" else "stats")
    _require(reply is None and [e.fields["code"] for e in errors] == ["link_in_use"],
             f"{what}: answered {[e.fields for e in errors] or 'with its reply'}, not error(link_in_use)")


def _take_over(bench: Bench, taker: Peer, old: Peer | None, radio: Radio154) -> None:
    """`taker` says `hello` to a released or expired claim: the `ready` reports `reset_cause` link_takeover with event
    counter 0, the radio is unconfigured, and `old` (unless its port is closed) gets link_in_use."""
    bench.drain()
    taker.take()
    seq = taker.send("hello", {})
    got = taker.wait_for(ANSWER_TIMEOUT_S, lambda m: m.name == "ready" and m.fields["cmd_seq"] == seq)
    _require(got is not None, "`hello` on a released or expired claim was not answered with a `ready`")
    _require(_reset_cause(got) == "link_takeover",
             f"the `ready` of a takeover says reset_cause {_reset_cause(got)}, not link_takeover")
    _require(got.seq == 0, f"the `ready` of a takeover carries message counter {got.seq}, not 0")
    ack, errors = taker.request("rx_on", {"radio": radio.index, "freq_hz": CH20, "force": False}, "ack")
    _require(ack is None and [e.fields["code"] for e in errors] == ["not_configured"],
             "after a takeover the radio is still configured: `rx_on` before `set_params` was "
             f"{'acked' if ack else [e.fields for e in errors]}, not error(not_configured)")
    if old is not None:
        _expect_link_in_use(old, "get_stats", "the previous host link after a takeover")


def _soft_reset_and_wait_for_boot(bench: Bench, resetter: Peer, speaker: Peer) -> None:
    """`resetter` sends `soft_reset`, and nothing more is sent until the co-processor has booted (SPECIFICATION.md §2.2):
    the boot `ready` on a UART, and on USB the `ready` of the reopened port with its `hello` answered, both of which
    wait_boot_ready() waits for on `speaker`, the link that speaks next. What arrived meanwhile is then discarded."""
    resetter.send("soft_reset", {})
    _require(wait_boot_ready(speaker, BOOT_TIMEOUT_S) is not None, "the co-processor did not boot after `soft_reset`")
    bench.drain()
    for peer in (bench.peer, bench.peer2):
        peer.take()


def _reset_then_speak(bench: Bench, resetter: Peer, speaker: Peer) -> None:
    """`resetter` (the current host link) resets the co-processor, and `speaker` speaks first, so it is the host link."""
    _soft_reset_and_wait_for_boot(bench, resetter, speaker)
    reply, _ = speaker.request("hello", {}, "ready", BOOT_TIMEOUT_S)
    _require(reply is not None, "the link that speaks first after a reset is not accepted")


def _usb_close_releases(bench: Bench, usb: Peer, uart: Peer, host: Peer, radio: Radio154) -> None:
    """The host on `usb` closes its port: a transmission in progress stops at once, the claim is released, only a
    `hello` takes it, and the port reopened afterwards is an ordinary other link. `host` is the host link before;
    `uart` is the host link after."""
    _reset_then_speak(bench, host, usb)
    _configure_154(bench, usb, radio, ())
    strobe = radio.caps.get("strobe")
    if strobe:  # a transmission that lasts, so that its stopping can be seen on the air
        tx = _vector("tx_io2g4_wake_strobe")
        since = bench.air.now_us()
        usb.send("tx", {"radio": radio.index, "freq_hz": CH20, "then_rx": False,
                        **{k: v for k, v in tx.items() if k not in ("radio", "freq_hz")}})
        bench.air.sleep_us(100_000)
    usb.link.close_port()
    bench.air.sleep_us(RELEASE_SETTLE_US)
    if strobe:
        sent = len(bench.air.transmissions(since))
        _require(sent < tx["strobe"]["count"] + 1, "the strobe was over before the port was closed: nothing was shown")
        bench.air.sleep_us(300_000)
        _require(len(bench.air.transmissions(since)) == sent,
                 "the co-processor went on transmitting after the host closed the USB port")
    _expect_link_in_use(uart, "get_stats", "after the USB port closed, a command other than `hello`")
    _take_over(bench, uart, None, radio)
    usb.link.open_port()  # a PC tool opens the port again: an ordinary other link now
    usb.drain()
    _expect_link_in_use(usb, "get_stats", "the reopened USB port")


def _expiry_takeover(bench: Bench, host: Peer, other: Peer, radio: Radio154) -> None:
    """`host` falls silent: for 60 s nothing on `other` takes the claim, and it keeps working; after 60 more `hello`
    on `other` takes it."""
    _reset_then_speak(bench, host, host)
    _configure_154(bench, host, radio, ())
    bench.air.sleep_us(FIRST_HALF_S * 1e6)
    _expect_link_in_use(other, "hello", f"`hello` after {FIRST_HALF_S} s of silence, before the claim expired")
    bench.air.sleep_us((CLAIM_EXPIRY_S - FIRST_HALF_S + 1) * 1e6)
    _expect_link_in_use(other, "get_stats", f"a command other than `hello` after {CLAIM_EXPIRY_S} s of silence")
    still, _ = host.request("get_stats", {"reset_after_read": False}, "stats")
    _require(still is not None, f"a host link silent for more than {CLAIM_EXPIRY_S} s stopped working although "
                                "no other link had said `hello`")
    bench.air.sleep_us((CLAIM_EXPIRY_S + 1) * 1e6)
    _take_over(bench, other, host, radio)


def check_c7(bench: Bench) -> str:
    """USB CDC-ACM binding and host link: the first link with a valid command is the host link until the next
    reset; a command on the other is answered error(link_in_use) and no events go there, both ways round. Closing the
    USB port releases the claim and stops the radios; a host link silent for 60 s keeps working until another link
    says `hello`, which takes it over (radios unconfigured, reset_cause link_takeover, counter 0)."""
    if bench.peer2 is None:
        raise Skip("needs the co-processor's second link (the simulator's second link)")
    first, second = bench.peer, bench.peer2
    radio = _boot_154(bench)  # `first` spoke first
    if not radio.ready.fields["caps"].get("usb_cdc"):
        raise Skip("the device does not offer cap usb_cdc")
    _link_in_use(bench, first, second, radio)
    _soft_reset_and_wait_for_boot(bench, first, second)  # the reset releases the binding
    _link_in_use(bench, second, first, radio)
    # Leave the binding as later checks expect it: the first link speaks first. A USB port that reset is gone for
    # seconds and may be deaf when it returns, which wait_boot_ready() copes with.
    _soft_reset_and_wait_for_boot(bench, second, first)
    reply, _ = first.request("hello", {}, "ready", BOOT_TIMEOUT_S)
    _require(reply is not None, "the first link is not accepted after the binding was released")
    note = "the first link with a command is the host link, whichever link that is"
    usb = second if second.link.can_close_port else first if first.link.can_close_port else None
    if usb is None:
        return note
    uart = first if usb is second else second
    _usb_close_releases(bench, usb, uart, first, radio)  # `first` is the host link now; `uart` is after this
    _expiry_takeover(bench, uart, usb, radio)  # `usb` is the host link after this
    _reset_then_speak(bench, usb, first)  # leave the binding as later checks expect it: the first link speaks first
    return f"{note}; a closed USB port releases it, {CLAIM_EXPIRY_S} s of silence lets a `hello` on the other link take it"


def check_q8(bench: Bench) -> str:
    """Clear-channel check: a carrier above the threshold gives error(channel_busy) with a plausible
    level; a quiet channel lets the frame out inside the start-latency bound; the check measures freq_hz
    even while rx_scan has the radio elsewhere. That the port sent nothing while the carrier was on is
    judged only in lockstep: a reference radio cannot receive while it sends the carrier, so there the
    result line names that part as not observed (ADR 0012)."""
    radio = _boot_154(bench)
    _require(radio.caps.get("cca"), "the radio does not offer cap cca")
    threshold = _vector("tx_cca")["cca_threshold_dbm"]
    fields = {"cca_threshold_dbm": threshold, "payload": EXAMPLE_PSDU.hex()}
    carrier_dbm = threshold + CCA_MARGIN_DB

    def attempt_busy(freq_hz: int, what: str) -> str:
        """The case's attempts clause. A reference radio's train has gaps (its transmitter ramps up between frames), so
        a channel check that happens to sample one finds the channel clear: a driver says how often to try."""
        case = _busy_case(
            bench, what,
            lambda: bench.air.carrier(freq_hz, carrier_dbm, SETTLE_US + bench.air.latency_slack_us),  # on when the command arrives
            lambda: bench.peer.request("tx", {"radio": radio.index, "freq_hz": freq_hz, "then_rx": False, **fields},
                                       "tx_done"))
        level = case.errors[0].fields["detail"] - (1 << 16 if case.errors[0].fields["detail"] >= 1 << 15 else 0)
        plausible = carrier_dbm + bench.air.power_overshoot_db + 10  # the radio's power step may exceed the request
        case.attempts.require(threshold <= level <= plausible,
                              f"{what}: channel_busy reports {level} dBm for a {carrier_dbm} dBm carrier "
                              f"({bench.air.power_overshoot_db} dB over it)")
        bench.air.sleep_us(case.carrier_end - bench.air.now_us())  # the carrier ends
        bench.settle()  # and what the co-processor sent meanwhile has reached the PC
        case.attempts.require(not bench.air.transmissions(case.since),
                              f"{what}: the co-processor transmitted on a busy channel")
        return case.attempts.clause()

    attempts_made = [attempt_busy(CH20, "carrier on freq_hz")]
    _, sent_at = _transmit(bench, radio, **fields)
    frames = bench.air.transmissions(sent_at)
    allowed = START_LATENCY_US + bench.air.latency_slack_us  # a real link adds its own latency to what the runner sees
    _require(len(frames) == 1 and frames[0].start_us - sent_at <= allowed,
             f"on a quiet channel the frame did not go out within {allowed:.0f} µs of the tx")
    scan = {"radio": radio.index, "dwell_us": 1000, "hold_us": 0, "freqs_hz": [CH15, CH20, CH25]}
    bench.peer.send("rx_scan", scan)
    bench.settle(3_000)
    attempts_made.append(attempt_busy(CCA_FREQ_HZ, "carrier on freq_hz while rx_scan listens elsewhere"))
    blind = ("" if bench.air.lockstep else
             "; not observed and not judged: that the port sent nothing while the carrier was on (the reference radio "
             "cannot receive while it sends the carrier)")
    return (f"busy at {carrier_dbm} dBm refused, quiet channel sent, busy refused during a scan; "
            f"{'; '.join(attempts_made)}{blind}")


def check_c8(bench: Bench) -> str:
    """Debug text: with log enabled and the host not draining, logs are dropped before any rx (as
    many rx arrive as with log disabled), stats.log_dropped counts them, and every reply still
    arrives; a release build sends only `error` and `warn`."""
    baseline = len(_rx_of(_flood(bench, _boot_154(bench))[1]))  # the same flood with log disabled
    radio = _boot_154(bench, ("log",))
    frames, events, hello, stats = _flood(bench, radio)
    bench.air.send(CH20, EXAMPLE_PSDU)  # one more frame with the host reading: a log that is not dropped
    tail = bench.settle()
    logs = [e for e in events + tail if e.name == "log"]
    reported, _ = bench.peer.request("get_stats", {"reset_after_read": False}, "stats")
    _require(reported is not None, "no stats after the flood")
    dropped = reported.fields["log_dropped"]
    if not logs and dropped == 0:
        raise Skip("the build sent no log events for this traffic")
    _replies_once(events, hello, stats)
    _require(dropped > 0, f"no log was dropped (stats.log_dropped 0) with {frames} frames and the host not reading")
    delivered = len(_rx_of(events))
    lost = sum(e.fields["dropped"] for e in events if e.name == "rx_overflow")
    _require(delivered + lost == frames, f"{delivered} rx_frame and {lost} counted as dropped, not {frames} frames")
    _require(delivered >= baseline,
             f"{delivered} rx_frame delivered with log enabled, {baseline} with it disabled: logs took their places")
    if bench.release_build:
        _require(all(e.fields["level"] in ("error", "warn") for e in logs),
                 f"a release build sent {sorted({e.fields['level'] for e in logs})} logs")
    return f"{dropped} log(s) dropped and counted, {delivered} rx_frame kept, replies intact"


# === gfsk_raw checks (SPECIFICATION.md §11, F2 to F8) ===

@dataclass
class RadioGfsk(Radio154):
    """The `gfsk_raw` radio a check works on, with the modem params of vector `set_params_io868` it was set to."""
    bitrate_bps: int = 0
    sync: bytes = b""
    rx_capture_bytes: int = 0
    sync_timeout_us: int = 0
    freq_hz: int = F868_CH2


def _gfsk_params(sync_timeout_us: int | None = None) -> list[dict]:
    """The params of vector `set_params_io868` (without `tx_power_dbm`, which a check sets as it needs),
    with `sync_timeout_us` replaced when one is given."""
    params = [dict(p) for p in _vector("set_params_io868")["params"] if p["id"] != "tx_power_dbm"]
    for param in params:
        if param["id"] == "sync_timeout_us" and sync_timeout_us is not None:
            param["value"] = sync_timeout_us
    return params


def _boot_gfsk(bench: Bench, event_mask: tuple[str, ...] = (), sync_timeout_us: int | None = None) -> RadioGfsk:
    """Reboot the co-processor through the first link, set its `gfsk_raw` radio up as an io-homecontrol host sets up an
    868 MHz co-processor (vector `set_params_io868`), enable the `event_mask` bits and start receiving on the command
    channel."""
    peer = bench.peer
    peer.drain()
    peer.send("soft_reset", {})
    boot = wait_boot_ready(peer, BOOT_TIMEOUT_S)
    descriptor = next((r for r in _ready_ok(boot, "after soft_reset") if r["profiles"].get("gfsk_raw")), None)
    if descriptor is None:
        raise Skip("no radio offers gfsk_raw")
    params = _gfsk_params(sync_timeout_us)
    values = {p["id"]: p["value"] for p in params}
    radio = RadioGfsk(descriptor["radio"], descriptor, boot, values["bitrate_bps"], bytes.fromhex(values["sync_word"]),
                      values["rx_capture_bytes"], values["sync_timeout_us"])
    ack, errors = peer.request("set_params", {"radio": radio.index, "params": params}, "params_ack")
    _require(ack is not None and not errors, f"radio {radio.index} refuses the gfsk_raw setup of its vector")
    _set_event_mask(peer, event_mask)
    _start_receiving(peer, radio.index, radio.freq_hz)
    if bench.air.sends_gfsk or bench.air.hears_gfsk:
        bench.air.sync(peer, radio.index, radio.freq_hz)  # a reference radio that has no `gfsk_raw` has no clock to tie here
    return radio


def _send_gfsk(bench: Bench, radio: RadioGfsk, payload: bytes, *, preamble_bytes: int = 8, sync: bytes | None = None,
               freq_hz: int | None = None, level_dbm: int | None = None, at_us: float | None = None
               ) -> tuple[float, float, float]:
    """A frame from the reference radio at the radio's bit rate with its sync word (`sync` empty: a preamble
    only). Returns its (start, sync word end, last bit) on the driver's clock."""
    return bench.air.send_gfsk(freq_hz or radio.freq_hz, preamble_bytes=preamble_bytes,
                               sync=radio.sync if sync is None else sync, payload=payload, bitrate_bps=radio.bitrate_bps,
                               at_us=at_us, level_dbm=level_dbm)


def _gfsk_carrier(bench: Bench, radio: RadioGfsk, freq_hz: int, duration_us: float, level_dbm: int) -> float:
    """A `gfsk_raw` carrier (a preamble with no sync word) on `freq_hz` for about `duration_us`, from the reference
    radio; when it cannot send `gfsk_raw`, from the external transmitter (`--ref-cmd`), whose level the operator sets.
    Returns when the carrier ends on the driver's clock; with the external transmitter it stays on until
    `bench.end_carrier()`. Neither: the check is skipped."""
    carrier_bytes = max(int((duration_us + bench.air.latency_slack_us) * radio.bitrate_bps
                            / (air.GFSK_BITS_PER_BYTE * 1e6)) + 1, 1)
    if bench.air.sends_gfsk:
        return _send_gfsk(bench, radio, b"", preamble_bytes=carrier_bytes, sync=b"", freq_hz=freq_hz,
                          level_dbm=level_dbm)[2]
    if bench.hook is None:
        raise AirLimit("a gfsk_raw carrier needs a reference radio that sends gfsk_raw (--sim) or an external "
                       "transmitter (--ref-cmd)")
    bench.hook.start(freq_hz)
    return bench.air.now_us() + duration_us + bench.air.latency_slack_us


def _need_gfsk_air(bench: Bench, *, sends: bool = False, hears: bool = False) -> None:
    """Skip the check, with the true reason, when it needs the reference radio to send `gfsk_raw` frames (`sends`) or
    to receive them (`hears`) and the bench's has no such radio."""
    missing = [what for what, needed, has in (("sends", sends, bench.air.sends_gfsk), ("receives", hears, bench.air.hears_gfsk))
               if needed and not has]
    if missing:
        raise AirLimit(f"no reference radio that {' or '.join(missing)} gfsk_raw on this bench")


def _gfsk_capture_us(radio: RadioGfsk) -> float:
    """How long after its sync word a frame is delivered: the radio captures `rx_capture_bytes` bytes."""
    return radio.rx_capture_bytes * air.GFSK_BITS_PER_BYTE * 1e6 / radio.bitrate_bps


def _wait_for_frame(bench: Bench, radio: RadioGfsk, last_bit_us: float) -> list[Message]:
    """Let a frame that ends at `last_bit_us` be captured and reach the PC; what the first link received."""
    bench.air.sleep_us(last_bit_us - bench.air.now_us() + _gfsk_capture_us(radio) + bench.link_settle_us)
    bench.peer.poll()
    return bench.peer.take()


def check_f2(bench: Bench) -> str:
    """TX: the reference receiver sees the configured sync word followed by exactly the payload, at the
    configured bit rate (a receiver cannot tell the deviation, which F1's echo covers)."""
    _need_gfsk_air(bench, hears=True)
    radio = _boot_gfsk(bench)
    payload = bytes.fromhex(bridle.EXAMPLE_GFSK_PAYLOAD)
    since = bench.air.now_us()
    _transmit(bench, radio, freq_hz=radio.freq_hz, payload=payload.hex())
    frames = bench.air.gfsk_transmissions(since)
    _require(len(frames) == 1, f"{len(frames)} gfsk_raw frames on the air, expected 1")
    frame = frames[0]
    _require(frame.freq_hz == radio.freq_hz, f"sent on {frame.freq_hz} Hz, not {radio.freq_hz}")
    _require(frame.sync == radio.sync, f"sync word {frame.sync.hex()}, not {radio.sync.hex()}")
    _require(frame.payload == payload, f"payload {frame.payload.hex()}, not {payload.hex()}")
    _require(frame.bitrate_bps == radio.bitrate_bps, f"sent at {frame.bitrate_bps} b/s, not {radio.bitrate_bps}")
    return f"sync word {radio.sync.hex()} and {len(payload)} payload bytes at {frame.bitrate_bps} b/s"


def check_f3(bench: Bench) -> str:
    """Preamble: `tx` with an explicit `preamble_bytes` 8 and 1024 (no param sets a default), and with 0 (the
    profile's standard 8 bytes), is sent with a preamble within ±1 byte of what the radio was asked for."""
    _need_gfsk_air(bench, hears=True)
    radio = _boot_gfsk(bench)
    standard = profile_entry(GFSK)["-preamble"]["standard_bytes"]
    longest = radio.descriptor["max_preamble_bytes"]
    _require(longest >= standard, f"max_preamble_bytes {longest} is below the standard preamble of {standard} bytes")
    long = min(F7_PREAMBLE_BYTES, longest)
    measured = []
    for asked, wanted in ((8, 8), (long, long), (0, standard)):
        since = bench.air.now_us()
        _transmit(bench, radio, freq_hz=radio.freq_hz, preamble_bytes=asked, payload=bridle.EXAMPLE_GFSK_PAYLOAD)
        frames = bench.air.gfsk_transmissions(since)
        _require(len(frames) == 1, f"preamble_bytes {asked}: {len(frames)} frames on the air, expected 1")
        _require(frames[0].preamble_within(wanted),
                 f"preamble_bytes {asked}: the preamble measures {frames[0].measured_preamble_bytes:.1f} bytes, not "
                 f"{wanted} ± {air.GFSK_PREAMBLE_TOLERANCE_BYTES}")
        measured.append(f"{frames[0].measured_preamble_bytes:.1f}")
    return f"preambles of 8, {long} and the standard one (0) measure {', '.join(measured)} bytes"


def check_f4(bench: Bench) -> str:
    """RX: a frame sent by the reference radio arrives as `rx_frame` with exactly `rx_capture_bytes` bytes after the sync word and
    FCS state `not_checked`, whatever its length: one that is shorter is followed by what else was on the air."""
    _need_gfsk_air(bench, sends=True)
    radio = _boot_gfsk(bench)
    full = bytes(range(0xA0, 0xA0 + radio.rx_capture_bytes))
    for what, payload in (("a frame of rx_capture_bytes bytes", full), ("a shorter frame", full[:12])):
        bench.peer.take()
        last_bit = _send_gfsk(bench, radio, payload, at_us=bench.air.soonest_us() + 100)[2]
        got = _rx_of(_wait_for_frame(bench, radio, last_bit), radio.freq_hz)
        _require(len(got) == 1, f"{what}: {len(got)} rx_frame events, expected 1")
        rx, received = got[0], bytes.fromhex(got[0].fields["payload"])
        _require(rx.fields["radio"] == radio.index, f"{what}: rx_frame from radio {rx.fields['radio']}")
        _require(rx.fields["fcs"] == "not_checked", f"{what}: fcs {rx.fields['fcs']}, not not_checked")
        _require(len(received) == radio.rx_capture_bytes, f"{what}: rx_frame carries {len(received)} bytes, not rx_capture_bytes {radio.rx_capture_bytes}")
        _require(received[:len(payload)] == payload, f"{what}: the rx_frame does not start with the frame's bytes")
    return f"rx_frame of exactly {radio.rx_capture_bytes} bytes with fcs not_checked, for a frame of {radio.rx_capture_bytes} and of 12 bytes"


def check_f5(bench: Bench) -> str:
    """Preamble event and timeout: a preamble with no sync word gives `rx_start(stage preamble)`, then
    `rx_abort(no_sync_after_preamble)` no sooner than `sync_timeout_us` after it, and nothing else."""
    _need_gfsk_air(bench, sends=True)
    if "rx_start.preamble" not in profile_entry(GFSK)["-events"]:
        raise Skip("the profile reports no preamble")
    radio = _boot_gfsk(bench, ("rx_start", "rx_abort"), F5_SYNC_TIMEOUT_US)
    last_bit = _send_gfsk(bench, radio, b"", preamble_bytes=F5_PREAMBLE_BYTES, sync=b"",
                          at_us=bench.air.soonest_us() + 100)[2]
    bench.air.sleep_us(last_bit - bench.air.now_us() + F5_SYNC_TIMEOUT_US + SETTLE_US + bench.air.latency_slack_us)
    bench.peer.poll()
    events = [e for e in bench.peer.take() if e.name in ("rx_start", "rx_abort", "rx_frame")]
    _require([e.name for e in events] == ["rx_start", "rx_abort"],
             f"expected rx_start then rx_abort, got {[e.name for e in events]}")
    start, abort = events
    _require(start.fields["stage"] == "preamble", f"rx_start has stage {start.fields['stage']}, not preamble")
    _require(abort.fields["reason"] == "no_sync_after_preamble", f"rx_abort reason {abort.fields['reason']}")
    waited = (abort.fields["t_us"] - start.fields["t_us"]) % air.U32
    _require(waited >= radio.sync_timeout_us - air.TIMESTAMP_RESOLUTION_US,
             f"rx_abort {waited} µs after the preamble, before sync_timeout_us {radio.sync_timeout_us}")
    return f"preamble reported, abort {waited} µs later (sync_timeout_us {radio.sync_timeout_us})"


def check_f7(bench: Bench) -> str:
    """Scan: vector `rx_scan_io868_idle` against a frame with a 1024-byte preamble on each listed frequency in
    turn, at random phase: every frame is received."""
    _need_gfsk_air(bench, sends=True)
    radio = _boot_gfsk(bench, sync_timeout_us=F7_SYNC_TIMEOUT_US)
    _require(radio.caps.get("rx_scan"), "the radio does not offer cap rx_scan")
    scan = {**_vector("rx_scan_io868_idle"), "radio": radio.index}
    freqs, dwell_us, hold_us = scan["freqs_hz"], scan["dwell_us"], scan["hold_us"]
    seq = bench.peer.send("rx_scan", scan)
    _require(not [e for e in bench.settle(1_000) if e.name == "error" and e.fields["cmd_seq"] == seq], "rx_scan refused")
    rng = random.Random(RANDOM_PHASE_SEED)
    payload = bytes(range(0xA0, 0xA0 + radio.rx_capture_bytes))
    for trial in range(SCAN_TRIALS * len(freqs)):
        freq = freqs[trial % len(freqs)]
        start = bench.air.soonest_us() + rng.uniform(0, dwell_us * len(freqs)) + 100
        last_bit = _send_gfsk(bench, radio, payload, preamble_bytes=F7_PREAMBLE_BYTES, freq_hz=freq, at_us=start)[2]
        got = _rx_of(_wait_for_frame(bench, radio, last_bit), freq)
        _require(len(got) == 1 and got[0].fields["payload"] == payload.hex(),
                 f"trial {trial} on {freq} Hz: the frame was not received (heard {len(got)} frames)")
        bench.air.sleep_us(hold_us + (len(freqs) + 1) * dwell_us)  # the scan resumes by the next trial
    return (f"{SCAN_TRIALS * len(freqs)} frames with a {F7_PREAMBLE_BYTES}-byte preamble at random phase on "
            f"{len(freqs)} frequencies, every one received")


def check_f8(bench: Bench) -> str:
    """Clear-channel check: as Q8, with a `gfsk_raw` carrier (a preamble with no sync word) from the reference
    radio or the external transmitter. At or above the threshold `error(channel_busy)` with a plausible level and
    nothing on the air; on a quiet channel the frame is sent. The start latency is recorded, not judged (SPECIFICATION.md §5
    and its scenario `gfsk_cca_busy_and_clear` bound it for a simulator; a chip's own value is a measurement). A
    reference radio that receives `gfsk_raw` watches the air; without one, the external watcher (`--watch-cmd`)
    does, and judges the counts of SPECIFICATION.md §11 (no transmission while busy, exactly one on the quiet channel, by
    count and not decoded): not observed is never a pass."""
    radio = _boot_gfsk(bench)
    _require(radio.caps.get("cca"), "the radio does not offer cap cca")
    watcher = None if bench.air.hears_gfsk else bench.watcher
    if not bench.air.hears_gfsk and watcher is None:
        raise AirLimit("no reference radio that receives gfsk_raw and no external watcher (--watch-cmd) on this bench")
    carrier_dbm = F8_THRESHOLD_DBM + CCA_MARGIN_DB
    fields = {"cca_threshold_dbm": F8_THRESHOLD_DBM, "payload": bridle.EXAMPLE_GFSK_PAYLOAD}
    if watcher is not None:
        watcher.start(radio.freq_hz)  # listening before the carrier, so a frame the port sends into it is seen
    case = _busy_case(
        bench, "carrier on freq_hz", lambda: _gfsk_carrier(bench, radio, radio.freq_hz, SETTLE_US, carrier_dbm),
        lambda: bench.peer.request("tx", {"radio": radio.index, "freq_hz": radio.freq_hz, "then_rx": False, **fields},
                                   "tx_done"))
    level = case.errors[0].fields["detail"] - (1 << 16 if case.errors[0].fields["detail"] >= 1 << 15 else 0)
    plausible = carrier_dbm + bench.air.power_overshoot_db + 10
    case.attempts.require(F8_THRESHOLD_DBM <= level <= plausible,
                          f"channel_busy reports {level} dBm for a {carrier_dbm} dBm carrier "
                          f"({bench.air.power_overshoot_db} dB over it)")
    bench.air.sleep_us(case.carrier_end - bench.air.now_us())
    bench.end_carrier()
    bench.settle()
    if watcher is None:
        case.attempts.require(not bench.air.gfsk_transmissions(case.since), "the co-processor transmitted on a busy channel")
        _, sent_at = _transmit(bench, radio, freq_hz=radio.freq_hz, then_rx=False, **fields)
        frames = bench.air.gfsk_transmissions(sent_at)
        _require(len(frames) == 1, f"on a quiet channel {len(frames)} frames went out, expected 1")
        latency = frames[0].start_us - sent_at
        return (f"busy at {carrier_dbm} dBm refused ({level} dBm reported), quiet channel sent after {latency:.0f} µs; "
                f"{case.attempts.clause()}")
    # The retries of the busy case are transmissions the runner knows of (a `tx_done` each): the watcher may have seen
    # those and nothing more.
    seen = watcher.stop()
    explained = len(case.attempts.failed)
    case.attempts.require(len(seen) <= explained,
                          f"the co-processor transmitted on a busy channel: the watcher saw {len(seen)} transmissions, "
                          f"{explained} of them explained by retries")
    watcher.start(radio.freq_hz)
    _transmit(bench, radio, freq_hz=radio.freq_hz, then_rx=False, **fields)
    bench.settle()
    seen = watcher.stop()
    _require(len(seen) == 1,
             f"on a quiet channel the port reported tx_done and the watcher saw {len(seen)} transmissions, expected 1")
    return (f"busy at {carrier_dbm} dBm refused ({level} dBm reported), the watcher saw no transmission of the port while "
            f"it was busy; quiet channel sent, the watcher saw 1 (at {seen[0].level_dbm:g} dBm); "
            f"the start latency on the air is not measured; {case.attempts.clause()}")


def check_f9(bench: Bench) -> str:
    """Turnaround: with `then_rx`, a reply that starts the profile's turnaround bound after the main frame's end
    (as the co-processor reports it in `tx_done`) is received. The reply is placed from the observed `tx_done`, so a
    prompt radio is held to the bound and not to the latest end the start latency allows; a `gfsk_raw` radio has no
    `at_time` to place it ahead of time, which is why the check needs a lockstep simulator."""
    if not getattr(bench.air, "lockstep", False):
        raise Skip("the reply is placed from the observed tx_done, which needs a lockstep simulator; a real board's "
                   "turnaround is measured on the bench")
    radio = _boot_gfsk(bench)
    turnaround = profile_entry(GFSK)["-then-rx-turnaround-us"]
    payload = bytes.fromhex(bridle.EXAMPLE_GFSK_PAYLOAD)
    done, _ = _transmit(bench, radio, freq_hz=radio.freq_hz, then_rx=True, payload=payload.hex())
    end = bench.air.to_air_us(done.fields["t_main_end_us"])
    bench.peer.take()
    _send_gfsk(bench, radio, payload, preamble_bytes=profile_entry(GFSK)["-preamble"]["standard_bytes"],
               at_us=end + turnaround)
    got = _rx_of(bench.settle(), radio.freq_hz)
    _require([e.fields["payload"][:len(payload) * 2] for e in got] == [payload.hex()],
             f"the reply {turnaround} µs after the main frame's end was not received: {[e.fields for e in got]}")
    return f"a reply {turnaround} µs after the main frame's end received"



def check_f10(bench: Bench) -> str:
    """Signal reading: as Q10, with a `gfsk_raw` carrier (a preamble with no sync word) from the reference radio, or from
    the external transmitter (`--ref-cmd`) when the reference radio is 802.15.4 only."""
    radio = _boot_gfsk(bench)

    def carrier(freq_hz: int, duration_us: float) -> float:
        return _gfsk_carrier(bench, radio, freq_hz, duration_us, F8_THRESHOLD_DBM + CCA_MARGIN_DB)

    def transmit(freq_hz: int) -> None:
        done = bench.peer.request("tx", {"radio": radio.index, "freq_hz": freq_hz, "then_rx": True,
                                         "payload": bridle.EXAMPLE_GFSK_PAYLOAD}, "tx_done")[0]
        _require(done is not None, "tx got no tx_done")

    return _rssi_readings(bench, radio, GFSK, radio.freq_hz, bridle.F868_CH3, F8_THRESHOLD_DBM, carrier=carrier,
                          transmit=transmit)


LINK_CHECKS = {"C1": check_c1, "C3": check_c3, "C5": check_c5, "C9": check_c9, "C11": check_c11, "C12": check_c12, "F1": check_f1,
               "L1": check_l1}
AIR_CHECKS = {"Q1": check_q1, "Q2": check_q2, "Q3": check_q3, "Q4": check_q4, "Q5": check_q5, "C2": check_c2,
              "C4": check_c4, "Q7": check_q7, "C7": check_c7, "Q8": check_q8, "C8": check_c8, "Q9": check_q9,
              "Q10": check_q10, "F2": check_f2, "F3": check_f3, "F4": check_f4, "F5": check_f5, "F7": check_f7,
              "F8": check_f8, "F9": check_f9, "F10": check_f10}
OFFLINE_CHECKS = {"C6": check_c6}
# Checks whose pass criterion is the scenarios that cover them (`covers` in scenarios.yaml): the
# check passes when they all do. Q6 is the retune and command-timing scenarios (F6 is the gfsk_raw retune one);
# C10 is the single-radio-activity scenario, skipped on a co-processor with fewer than two radios.
SCENARIO_CHECKS = {"Q6", "C10", "F6", "L2", "L3", "L4"}
# A check in none of these tables fails the runner's own tests, so a new check in conformance.yaml
# cannot go unnoticed.


def listed_checks() -> list[str]:
    """Every check id of conformance.yaml, in table order."""
    return [check["id"] for check in bridle.conformance_checks()]


def _vectors() -> list[dict]:
    return yaml.safe_load(data_path("vectors.yaml").read_text())["vectors"]


# === Scenario player (SPECIFICATION.md §12) ===

def scenario_skip_reason(scenario: dict, air_driver: air.AirDriver | None) -> str | None:
    """Why this runner cannot play a scenario, or None. A scenario with air frames or expected
    transmissions needs a reference radio that can place them to the µs, which only a lockstep
    simulator does."""
    if any("air" in st or "expect_air" in st for st in scenario["steps"]) and not (air_driver and air_driver.lockstep):
        return "needs a reference radio on the air that places frames to the µs (--sim)"
    if scenario.get("replaces_application") and not (air_driver and air_driver.lockstep):
        return "replaces the application with a test image that is not a program: needs a simulated co-processor (--sim)"
    return None


def _apply_setup(peer: Peer, scenario: dict) -> None:
    """The scenario's setup commands, each answered as the spec requires."""
    replies = bridle.command_replies()
    for command in scenario["setup"]:
        wanted = sorted(replies[command["msg_type"]] - {"error"})
        got, errors = peer.request(command["msg_type"], command["fields"], wanted[0] if wanted else None)
        _require(not errors and (got is not None or not wanted), f"setup {command['msg_type']} not accepted")
        if command["msg_type"] in ("rx_on", "rx_scan"):
            peer.pause(LISTEN_SETTLE_S)


# After one of these the host sends nothing until the boot `ready` (spec §2.2, §3.3): the co-processor reboots, or starts the
# application (`fw_end` with a matching hash, `loader_exit`).
RESET_COMMANDS = ("soft_reset", "enter_bootloader", "enter_loader", "loader_exit", "fw_end")
PORT_GONE = "the port re-enumerated at the reset, past the scenario's deadlines (C1 covers the boot)"


def _resets(step: dict) -> bool:
    """A scenario step that reboots the co-processor: the reset line (sent as `soft_reset` here) or a host reset command."""
    return "reset" in step or step.get("host", {}).get("msg_type") in RESET_COMMANDS


def _leave_booted(peer: Peer, port_lost: bool, ended: CheckFailed | Skip | None = None) -> None:
    """After a scenario that reset the co-processor, however it ended: wait until it is booted and answering, so the
    next scenario or check does not send its first command into a reboot (spec §2.2). Where the port went away at the
    reset, that is the boot `ready` of the reopened port followed by a `hello` that is answered (wait_boot_ready());
    otherwise a `hello` is answered. Only a link that can reopen its port needs it: a process or a simulator boots at
    once, and the scenario's own `ready` expectation has seen it. A failure to recover names how the scenario `ended`
    as well, so its own evidence is kept."""
    if not peer.link.can_reopen:
        return
    if port_lost:
        booted = wait_boot_ready(peer, BOOT_TIMEOUT_S) is not None
        reason = f"no ready within {BOOT_TIMEOUT_S:g} s after the scenario's reset: the co-processor did not boot"
    else:
        booted = _link_answers(peer)
        reason = "the co-processor does not answer `hello` after the scenario's reset"
    if ended is not None:
        reason += f" (the scenario had {'been skipped' if isinstance(ended, Skip) else 'failed'}: {ended})"
    _require(booted, reason)


def play(peer: Peer, scenario: dict, slack_s: float) -> str:
    """Apply the setup, then send each host step at its time and match every emitted event against
    the expectations in order: fields as a subset, by the deadline plus `slack_s`, not before
    `not_before_us`, `count` times. Any unlisted event fails the scenario. A scenario that resets the
    co-processor cannot meet its deadlines on a port that went away at the reset (a USB co-processor
    re-enumerates for seconds): it stops sending at once and is skipped then, and C1 covers the boot on such a link.
    Whatever the outcome, a scenario that reset the co-processor leaves it booted and answering (_leave_booted())."""
    losses = peer.link.port_losses
    resets = any(_resets(st) for st in scenario["steps"])
    try:
        outcome = _play(peer, scenario, slack_s)
    except CheckFailed as failed:
        ended: CheckFailed | Skip = Skip(PORT_GONE) if resets and peer.link.port_losses != losses else failed
    except Skip as skipped:
        ended = skipped
    else:
        if resets:
            _leave_booted(peer, peer.link.port_losses != losses)
        return outcome
    if resets:
        _leave_booted(peer, peer.link.port_losses != losses, ended)
    raise ended


def _play(peer: Peer, scenario: dict, slack_s: float) -> str:
    _apply_setup(peer, scenario)
    peer.drain()
    losses = peer.link.port_losses
    start = peer.clock()
    received: list[Message] = []
    # A reset stand-in takes a seq that no host step of the scenario uses and no earlier stand-in took, so its `ack`
    # can be told from the scenario's own, which is an event to match.
    taken = {st["host"]["seq"] for st in scenario["steps"] if "host" in st}
    sent_resets: set[int] = set()
    reset_sent = False
    steps = sorted((st for st in scenario["steps"] if "reset" in st or "host" in st), key=lambda st: st["t_us"])
    expects = [st for st in scenario["steps"] if "expect" in st]
    end = max((st.get("t_us", 0) for st in scenario["steps"]), default=0) / 1e6 + slack_s

    def stop_if_port_gone() -> None:
        # The co-processor is rebooting and its port is gone: whatever the later steps send now would reach it
        # before its boot `ready` and be lost, or reboot it again (spec §2.2).
        if reset_sent and peer.link.port_losses != losses:
            raise Skip(PORT_GONE)

    while peer.clock() - start < end:
        now = peer.clock() - start
        while steps and steps[0]["t_us"] / 1e6 <= now:
            st = steps.pop(0)
            if reset_sent:
                peer.poll()  # a port gone at the reset shows on a read; a write would reopen it and send the step
                stop_if_port_gone()
            if "reset" in st:
                seq = peer.take_seq(taken)  # a stand-in for the reset line, so its ack is not an event
                taken.add(seq)
                sent_resets.add(peer.send("soft_reset", {}, seq))
            else:
                peer.send(st["host"]["msg_type"], st["host"]["fields"], st["host"]["seq"])
            reset_sent = reset_sent or _resets(st)
            stop_if_port_gone()
        wait = min([steps[0]["t_us"] / 1e6 - now] if steps else [end - now])
        if (msg := peer.receive(max(wait, 0))) is not None:
            if not (msg.name == "ack" and msg.fields["cmd_seq"] in sent_resets):
                received.append(msg)
        stop_if_port_gone()
    return _match(expects, received, start, slack_s)


def play_lockstep(peer: Peer, air_driver: air.AirDriver, scenario: dict) -> str:
    """Play a scenario on a simulated co-processor whose time moves only here: reboot, apply the
    setup, then at each step's time send the host command, pulse reset or put the air frame on the
    air, and match the events and the co-processor's transmissions against the expectations with no
    slack."""
    peer.send("soft_reset", {})
    _require(wait_boot_ready(peer, BOOT_TIMEOUT_S) is not None, "no ready after the reboot")
    _apply_setup(peer, scenario)
    peer.take()
    start = air_driver.now_us()
    stimuli = sorted((st for st in scenario["steps"] if "reset" in st or "host" in st or "air" in st),
                     key=lambda st: st["t_us"])
    for st in stimuli:
        air_driver.sleep_us(start + st["t_us"] - air_driver.now_us())
        peer.poll()
        if "reset" in st:
            air_driver.pulse_reset()
        elif "host" in st:
            peer.send(st["host"]["msg_type"], st["host"]["fields"], st["host"]["seq"])
        else:
            _put_on_air(air_driver, scenario, st, start)
    end = max((st.get("t_us", 0) for st in scenario["steps"]), default=0)
    air_driver.sleep_us(start + end - air_driver.now_us())
    received = peer.take()
    detail = _match([st for st in scenario["steps"] if "expect" in st], received, start / 1e6, 0.0)
    expected_air = [st for st in scenario["steps"] if "expect_air" in st]
    transmitted = air_driver.transmissions(start)
    if any("preamble_bytes" in st["expect_air"] for st in expected_air):
        transmitted += air_driver.gfsk_transmissions(start)
    _match_air(expected_air, transmitted, start)
    return detail + (f", {len(expected_air)} transmission(s)" if expected_air else "")


def _put_on_air(air_driver: air.AirDriver, scenario: dict, step: dict, start_us: float) -> None:
    """The `air` step of a scenario on the simulated air, after checking that the step's own `sync_us` and
    `end_us` are what the profile's timing makes of the frame (SPECIFICATION.md §12)."""
    frame, t = step["air"], step["t_us"]
    if "psdu_hex" in frame:
        air_driver.send(frame["freq_hz"], bytes.fromhex(frame["psdu_hex"]), at_us=start_us + t,
                        fcs_bad=frame.get("fcs") == "bad")
        _require(air.frame_times(t, len(frame["psdu_hex"]) // 2)[1:] == (frame["sync_us"], frame["end_us"]),
                 f"the air frame at {t} µs is timed {frame['sync_us']}/{frame['end_us']}, not as 802.15.4 times it")
        return
    bitrate = next(p["value"] for m in scenario["setup"] if m["msg_type"] == "set_params"
                   for p in m["fields"]["params"] if p["id"] == "bitrate_bps")
    sync, payload = bytes.fromhex(frame.get("sync_hex", "")), bytes.fromhex(frame.get("payload_hex", ""))
    _, sync_us, end_us = air_driver.send_gfsk(frame["freq_hz"], preamble_bytes=frame["preamble_bytes"], sync=sync,
                                              payload=payload, bitrate_bps=bitrate, at_us=start_us + t)
    timed = (sync_us - start_us, end_us - start_us)  # on the scenario's clock, which starts at `start_us`
    _require(abs(timed[1] - frame["end_us"]) <= 1 and ("sync_us" not in frame or abs(timed[0] - frame["sync_us"]) <= 1),
             f"the air frame at {t} µs is timed {frame.get('sync_us')}/{frame['end_us']}, not as gfsk_raw at "
             f"{bitrate} b/s times it ({timed[0]:.0f}/{timed[1]:.0f})")


def _match(expects: list[dict], received: list[Message], start: float, slack_s: float) -> str:
    pending = list(received)
    for i, st in enumerate(expects):
        expect = st["expect"]
        count = expect.get("count", {"min": 1, "max": 1})
        matched = 0
        while pending and matched < count["max"]:
            msg = pending[0]
            if msg.name != expect["msg_type"] or bridle.field_mismatches(expect["fields"], msg.fields):
                break
            at_us = round((msg.at - start) * 1e6, 3)
            _require(at_us <= st["t_us"] + slack_s * 1e6,
                     f"step {i}: {msg.name} at {at_us:.0f} µs, after its deadline {st['t_us']} µs")
            not_before = st.get("not_before_us", 0)
            _require(at_us >= not_before - slack_s * 1e6, f"step {i}: {msg.name} at {at_us:.0f} µs, before {not_before} µs")
            if "seq" in expect:
                _require(msg.seq == expect["seq"], f"step {i}: {msg.name} carries seq {msg.seq}, not {expect['seq']}")
            pending.pop(0)
            matched += 1
        if matched < count["min"]:
            got = f"{pending[0].name} {pending[0].fields}" if pending else "nothing"
            raise CheckFailed(f"step {i}: expected {expect['msg_type']} {expect['fields']}, got {got}")
    _require(not pending, f"unexpected {pending[0].name} {pending[0].fields}" if pending else "")
    return f"{len(received)} event(s) as expected"


def _air_matches(frame, expect: dict) -> bool:
    """Whether a transmitted frame (802.15.4 or gfsk_raw) is what an `expect_air` lists: on its frequency,
    an 802.15.4 frame with the listed PSDU and a correct FCS, a gfsk_raw frame with the listed sync word and
    payload and a preamble within ±1 byte of `preamble_bytes` (F3)."""
    if frame.freq_hz != expect["freq_hz"]:
        return False
    if isinstance(frame, air.GfskAirFrame):
        return ("preamble_bytes" in expect and frame.preamble_within(expect["preamble_bytes"])
                and frame.sync.hex() == expect.get("sync_hex", frame.sync.hex())
                and frame.payload.hex() == expect.get("payload_hex", frame.payload.hex()))
    return (frame.fcs_ok and "preamble_bytes" not in expect
            and ("psdu_hex" not in expect or frame.payload.hex() == expect["psdu_hex"]))


def _match_air(steps: list[dict], frames: list, start_us: float) -> None:
    """Every `expect_air` step against the co-processor's transmissions (`air.AirFrame` and
    `air.GfskAirFrame`, see _air_matches()) that starts by the step's `t_us`, or within `tolerance_us` of
    another step's actual start plus `offset_ns` (`at`). Frames no step lists are not checked."""
    used: set[int] = set()
    actual: dict[str, float] = {}

    def take(step: dict, chosen) -> None:
        expect = step["expect_air"]
        for i, frame in enumerate(frames):
            if i not in used and _air_matches(frame, expect) and chosen(frame):
                used.add(i)
                if "id" in step:
                    actual[step["id"]] = frame.start_us
                return
        raise CheckFailed(f"no transmission matches {expect} ({step.get('t_us', step.get('at'))})")

    for step in sorted((st for st in steps if "t_us" in st), key=lambda st: st["t_us"]):
        take(step, lambda f, t=step["t_us"]: f.start_us - start_us <= t)
    for step in (st for st in steps if "t_us" not in st):
        ref = actual.get(step["at"]["step"])
        _require(ref is not None, f"expect_air is relative to step {step['at']['step']!r}, which matched no frame")
        nominal = ref + step["at"]["offset_ns"] / 1000
        take(step, lambda f, n=nominal, tol=step["tolerance_us"]: abs(f.start_us - n) <= tol)


# === Runner ===

@dataclass
class Result:
    name: str
    status: str  # PASS | FAIL | SKIP
    detail: str
    covers: list[str] = field(default_factory=list)  # the checks a scenario covers (scenarios.yaml)

    def __str__(self) -> str:
        return f"{self.name:<48} {self.status}  {self.detail}"


def _run(name: str, fn, *args) -> Result:
    try:
        return Result(name, "PASS", fn(*args))
    except CheckFailed as exc:
        return Result(name, "FAIL", str(exc))
    except Skip as exc:
        return Result(name, "SKIP", str(exc))
    except air.SimError as exc:
        return Result(name, "FAIL", f"the simulator: {exc}")


@dataclass
class Offer:
    """What the co-processor's `ready` says it offers: the profiles of each radio by radio index, and
    its device capabilities (nothing, when it does not answer)."""
    radios: dict[int, set[str]] = field(default_factory=dict)
    caps: dict = field(default_factory=dict)
    loader: bool = False  # the `ready` is a loader's (SPECIFICATION.md §3.3)
    board: str | None = None  # the `board` its `ready` states: what a scenario's `{board}` stands for
    loader_link: int | None = None  # the `loader_link` its `ready` states: 1 when its loader serves this link

    @property
    def loader_served(self) -> bool:
        """The application has a loader and it serves this link. A `ready` with cap `loader_entry` and no `loader_link`
        counts as not served, so that nothing is sent that could strand the board."""
        return bool(self.caps.get("loader_entry")) and self.loader_link == 1

    @property
    def profiles(self) -> set[str]:
        return set().union(*self.radios.values())


def _offer(peer: Peer) -> Offer:
    hello, _ = peer.request("hello", {}, "ready", BOOT_TIMEOUT_S)
    if hello is None:
        return Offer()
    return Offer({item["value"]["radio"]: set(item["value"]["profiles"])
                  for item in hello.fields["info"] if item["id"] == "radio"}, hello.fields.get("caps", {}),
                 hello.fields["proto_major"] == bridle.LOADER_PROTO_MAJOR, _info(hello).get("board"),
                 _info(hello).get("loader_link"))


def _requirement_skip(scenario: dict, offer: Offer) -> str | None:
    """Why a scenario that needs a profile, or two radios, cannot run on this co-processor, or None."""
    if offer.loader:
        return "the co-processor is a loader: a scenario starts from an application (SPECIFICATION.md §11)"
    for cap in scenario.get("requires_device_caps", []):
        if not offer.caps.get(cap):
            return f"the device lacks cap {cap}"
    if _leaves_the_loader(scenario) and not offer.loader_served:
        return LOADER_NOT_SERVED
    if offer.board is None and BOARD_PLACEHOLDER in json.dumps(scenario.get("steps", [])):
        return "the co-processor's `ready` names no board, which the scenario's image has to name"
    if scenario["profile"] not in offer.profiles | {"any"}:
        return f"no radio offers {scenario['profile']}"
    for index, profile in enumerate(scenario.get("requires_profiles", [])):
        if profile not in offer.radios.get(index, set()):
            return f"radio {index} does not offer {profile}"
    if scenario.get("requires_profiles") and offer.caps.get("concurrent_radios"):
        return "the device has cap concurrent_radios: a command to one radio does not idle the other"
    return None


BOARD_PLACEHOLDER = "{board}"  # in a scenario's host fields: the board name the co-processor's own `ready` states


def _with_board(value, board: str | None):
    """`value` with every string that is BOARD_PLACEHOLDER replaced by `board`."""
    if value == BOARD_PLACEHOLDER and board is not None:
        return board
    if isinstance(value, dict):
        return {k: _with_board(v, board) for k, v in value.items()}
    if isinstance(value, list):
        return [_with_board(v, board) for v in value]
    return value


def _scenario_results(peer: Peer | None, air_driver: air.AirDriver | None, offer: Offer,
                      scenarios: list[str] | None, slack_s: float) -> list[Result]:
    results = []
    for scenario in yaml.safe_load(data_path("scenarios.yaml").read_text())["scenarios"]:
        name = f"scenario {scenario['name']}"
        if scenarios is not None and scenario["name"] not in scenarios:
            continue
        reason = scenario_skip_reason(scenario, air_driver)
        if reason is None and peer is None:
            reason = "needs a co-processor (--port, --exec or --sim)"
        elif reason is None:
            reason = _requirement_skip(scenario, offer)
        if reason:
            result = Result(name, "SKIP", reason)
        else:
            playable = {**scenario, "steps": _with_board(scenario["steps"], offer.board)}
            simulated = air_driver is not None and air_driver.lockstep
            if simulated:
                result = _run(name, play_lockstep, peer, air_driver, playable)
            else:
                result = _run(name, play, peer, playable, slack_s)
            if _leaves_the_loader(scenario):
                result = _recovered(result, peer, simulated)
        result.covers = scenario["covers"]
        results.append(result)
    return results


def _from_scenarios(check: str, scenario_results: list[Result]) -> Result:
    """A check whose criterion is the scenarios covering it: PASS when all pass, else the first
    non-pass result decides."""
    covering = [r for r in scenario_results if check in r.covers]
    if not covering:
        return Result(check, "SKIP", "the scenarios that cover it were not selected")
    for status in ("FAIL", "SKIP"):
        first = next((r for r in covering if r.status == status), None)
        if first is not None:
            return Result(check, status, f"{first.name}: {first.detail}")
    return Result(check, "PASS", "; ".join(r.name for r in covering))


def run(peer: Peer | None, checks: list[str] | None = None, scenarios: list[str] | None = None,
        slack_s: float = DEFAULT_SLACK_MS / 1000, air_driver: air.AirDriver | None = None,
        peer2: Peer | None = None, release_build: bool = False, hook: CarrierHook | None = None,
        watcher: WatchHook | None = None) -> list[Result]:
    """Every selected check and scenario, in the order they ran: the scenarios first, then the checks in the table's
    order, those whose criterion is the scenarios (SCENARIO_CHECKS) at their place, summing up the scenario lines above.
    `peer` None runs only what needs no co-processor, and `air_driver` None only what needs no air."""
    offer = _offer(peer) if peer is not None else Offer()
    scenario_results = _scenario_results(peer, air_driver, offer, scenarios, slack_s)
    bench = Bench(peer, air_driver, peer2, release_build, hook, watcher) if peer is not None and air_driver is not None else None
    results = []  # the checks, after the scenarios that ran first
    for check in listed_checks():
        if checks is not None and check not in checks:
            continue
        if check in OFFLINE_CHECKS:
            results.append(_run(check, OFFLINE_CHECKS[check], peer))
        elif offer.loader and check not in SCENARIO_CHECKS:
            results.append(Result(check, "SKIP", "the co-processor is a loader: the checks start from an application (§11)"))
        elif check in SCENARIO_CHECKS:
            results.append(_from_scenarios(check, scenario_results))
        elif check in LINK_CHECKS and peer is not None:
            result = _run(check, LINK_CHECKS[check], peer)
            if check in LOADER_LINK_CHECKS:
                result = _recovered(result, peer, air_driver is not None and air_driver.lockstep)
            results.append(result)
        elif check in AIR_CHECKS and bench is not None:
            result = _run(check, AIR_CHECKS[check], bench)
            # A check that ended early may have left the external carrier on or the watcher listening; neither may reach
            # the next check.
            for ended in (bench.hook.stop if bench.hook is not None else None,
                          bench.watcher.abandon if bench.watcher is not None else None):
                try:
                    if ended is not None:
                        ended()
                except Skip as exc:
                    result = Result(check, result.status, f"{result.detail}; {exc}")
            results.append(result)
        else:
            results.append(Result(check, "SKIP", "needs a co-processor (--port, --exec or --sim)" if peer is None
                                  else "needs a reference radio on the air (--sim or --ref-port)"))
    return scenario_results + results


# === Expected results (--expect) ===

def expected_differences(results: list[Result], expected_text: str) -> list[str]:
    """How `results` differ from an expected-results file: one line per check or scenario, `NAME
    STATUS` and, for a SKIP, the first words of its reason. A name may not go missing, appear
    unlisted, or change status, so a check that quietly turns into a SKIP breaks the build."""
    wanted = {}
    for line in expected_text.splitlines():
        if line.strip() and not line.startswith("#"):
            parts = re.match(r"^(?P<name>.+?) (?P<status>PASS|SKIP|FAIL)(?: (?P<reason>.*))?$", line.strip())
            wanted[parts["name"]] = (parts["status"], parts["reason"] or "")
    got = {r.name: r for r in results}
    out = [f"{name}: expected but not run" for name in wanted if name not in got]
    for name, result in got.items():
        if name not in wanted:
            out.append(f"{name}: {result.status} {result.detail[:60]!r} is not in the expected results")
            continue
        status, reason = wanted[name]
        if result.status != status:
            out.append(f"{name}: expected {status}, got {result.status} ({result.detail})")
        elif status == "SKIP" and not result.detail.startswith(reason):
            out.append(f"{name}: SKIP for {result.detail!r}, expected a reason starting {reason!r}")
    return out


def main(argv: list[str]) -> int:
    global BOOT_TIMEOUT_S
    parser = argparse.ArgumentParser(prog="bridle-conformance", description=__doc__.split("\n\n")[0])
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--port", help="serial port of the co-processor")
    target.add_argument("--exec", nargs=argparse.REMAINDER, dest="exec_argv", help="co-processor command line")
    target.add_argument("--sim", nargs=argparse.REMAINDER, dest="sim_argv",
                        help="simulated co-processor command line, run in lockstep")
    target.add_argument("--offline", action="store_true", help="only the checks that need no co-processor")
    parser.add_argument("--baud", type=int, default=1_000_000)
    parser.add_argument("--boot-timeout-s", type=float, default=BOOT_TIMEOUT_S,
                        help="how long a check waits for `ready` after a reset (check C1 allows 2 s; a USB co-processor "
                             "also has to re-enumerate, which takes longer, so pass about 15 over USB)")
    parser.add_argument("--ref-port", help="serial port of the reference radio, a second co-processor (with --port); "
                                           "it needs the development build for check Q2")
    parser.add_argument("--port2", help="serial port of the co-processor's second link (with --port): check C7")
    parser.add_argument("--usb-port", choices=("port", "port2"), default="port",
                        help="with --port2: which of the two is the co-processor's USB port (the other is its UART "
                             "behind an adapter); check C7 closes it")
    parser.add_argument("--path-loss-db", type=int, default=RefRadioAirDriver.DEFAULT_PATH_LOSS_DB,
                        help="with --ref-port: the loss between the two radios in dB")
    parser.add_argument("--frame-level-dbm", type=int, default=None,
                        help="with --ref-port: the level frames are sent at when a check names none "
                             "(default: as strong as the reference radio can make them)")
    parser.add_argument("--ref-cmd", type=shlex.split, metavar="COMMAND",
                        help="an external transmitter that holds a carrier, with --port (alone, or besides --ref-port, "
                             "which then keeps the 802.15.4 frames): the runner calls COMMAND FREQ_HZ start, which "
                             "returns once the carrier is on the air, and COMMAND FREQ_HZ stop; SPECIFICATION.md section 11")
    parser.add_argument("--watch-cmd", type=shlex.split, metavar="COMMAND",
                        help="an external watcher of the co-processor's transmissions, with --port: the runner calls "
                             "COMMAND FREQ_HZ start, which returns once it listens, and COMMAND FREQ_HZ stop, which "
                             "prints one JSON object per transmission it saw and a last line with their count; it "
                             "stands in for a reference radio that receives gfsk_raw in check F8; SPECIFICATION.md section 11")
    parser.add_argument("--checks", type=lambda s: s.split(","))
    parser.add_argument("--scenarios", type=lambda s: s.split(","))
    parser.add_argument("--slack-ms", type=float, default=None,
                        help=f"default {DEFAULT_SLACK_MS}, 0 with --sim")
    parser.add_argument("--expect", type=Path, help="expected results: fail on any difference")
    parser.add_argument("--release-build", action="store_true")
    args = parser.parse_args(argv[1:])
    BOOT_TIMEOUT_S = args.boot_timeout_s  # the checks read it when they run
    if (args.ref_port or args.port2 or args.ref_cmd or args.watch_cmd) and not args.port:
        parser.error("--ref-port, --port2, --ref-cmd and --watch-cmd go with --port")
    hook = CarrierHook(args.ref_cmd) if args.ref_cmd else None
    watcher = WatchHook(args.watch_cmd) if args.watch_cmd else None

    session_ = air_driver = peer2 = ref_link = None
    if args.sim_argv:
        session_ = air.SimSession(args.sim_argv)
        air_driver = air.SimAirDriver(session_)
        link, peer2 = SimLink(session_, 0), Peer(SimLink(session_, 1))
    else:
        link = (SerialLink(args.port, args.baud, usb=args.usb_port == "port") if args.port else ProcessLink(args.exec_argv) if args.exec_argv
                else None)
        if args.ref_port:
            ref_link = SerialLink(args.ref_port, args.baud)
            air_driver = RefRadioAirDriver(Peer(ref_link), path_loss_db=args.path_loss_db, frame_level_dbm=args.frame_level_dbm)
            try:
                air_driver.configure()
            except Skip as unusable:
                print(f"bridle-conformance: the reference radio on {args.ref_port} cannot be used: {unusable}",
                      file=sys.stderr)
                link.close()
                ref_link.close()
                return 2
            link = PumpedLink(link, air_driver)
        elif hook is not None:
            air_driver = ExternalAirDriver(hook)
        if args.port2:
            peer2 = Peer(SerialLink(args.port2, args.baud, usb=args.usb_port == "port2"))
    slack_ms = args.slack_ms if args.slack_ms is not None else (0.0 if args.sim_argv else DEFAULT_SLACK_MS)
    try:
        results = run(Peer(link) if link else None, args.checks, args.scenarios, slack_ms / 1000, air_driver,
                      peer2, args.release_build, hook, watcher)
    finally:
        for ended in (hook.stop if hook is not None else None, watcher.abandon if watcher is not None else None):
            try:
                if ended is not None:
                    ended()
            except Skip as exc:  # the results stand; the operator has a carrier to switch off
                print(f"bridle-conformance: {exc}", file=sys.stderr)
        if session_:
            session_.close()
        elif link:
            link.close()
        if ref_link:
            ref_link.close()
    for result in results:
        print(result)
    failed = sum(r.status == "FAIL" for r in results)
    print(f"{len(results)} results: {sum(r.status == 'PASS' for r in results)} pass, {failed} fail, "
          f"{sum(r.status == 'SKIP' for r in results)} skip")
    differences = expected_differences(results, args.expect.read_text()) if args.expect else []
    for line in differences:
        print(f"differs from {args.expect}: {line}", file=sys.stderr)
    return 1 if failed or differences else 0


def cli() -> int:
    """Console-script entry point."""
    return main(sys.argv)


if __name__ == "__main__":
    sys.exit(cli())
