#!/usr/bin/env python3
"""A scripted stand-in for a co-processor, speaking Bridle on stdin/stdout, for conformance.py's tests.

It exists to prove the runner's link layer, its checks and its report, not to model a
co-processor: it answers each command at once with the reply the spec names, built from the
vectors' reference values, checks commands in the order of spec §2.2, and has no radio behaviour
beyond remembering whether its radio is configured and receiving. Its one radio is the `gfsk_raw` radio
of vector `ready_dual_band`, renumbered 0, so every scenario that needs 802.15.4 is skipped.

    python -m bridle.testing.stub_coproc [--bug NAME]
    python -m bridle.testing.stub_coproc --control-fd-in N --control-fd-out M [--link2-fd-in K] [--bug NAME]

The second form is a small simulated co-processor in lockstep (SPECIFICATION.md §11.1), for the runner's
air-side checks and its `--sim` mode: an 802.15.4 radio 0 and a `gfsk_raw` radio 1 on a simulated air,
the control channel of the specification, two links with host-link selection, and an event queue that fills
while the host does not read. It models only what the checks look at, and is not a simulator of a real chip.

`--loader-links {both,uart,usb,none}` (lockstep form) says over which links its loader is served, link 0 being UART-like and
link 1 USB-like: each `ready` states `loader_link` for its own link, and `enter_loader` on another link is refused
`unsupported`. The runner of `--sim` is on link 0.

A `--bug` breaks one rule, so the tests can show the runner reports it:

- `no-link-err`: invalid frames are not counted in `stats.link_err` (check C3)
- `set-params-partial`: a `set_params` with an unknown TLV applies the others and answers both an error and
  a `params_ack`, not one error alone (check C5)
- `no-ack-for-idle`: `idle` is not answered (check C9)
- `late-stats`: `stats` arrives 300 ms late (scenario `liveness_stats_reply`)
- `extra-log`: every reply is followed by an unrequested `log` (every scenario)
- `lax-errors`: a command with a bad body is dropped instead of answered `malformed` (check C9)
- `ignore-magic`: `enter_bootloader` reboots whatever its magic (check C9)
- `app-takes-update-messages`: the application answers the update messages `ack`, not `unknown_type` (check C11)
- `no-leading-delimiter`: a frame is sent without the 0x00 in front of it (check C12)

The lockstep form has one bug per air-side check, and one per rule of the loader it holds (SPECIFICATION.md §3.3):

- `enter-loader-ignores-magic` (C11): `enter_loader` reboots into the loader whatever its magic
- `enter-loader-unserved-link` (C11, with `--loader-links` that leave out the host's link): `enter_loader` is acked and reboots
  into the loader although the loader does not serve the link
- `loader-keeps-app-valid` (scenarios `a_bad_hash_leaves_no_application`, `an_interrupted_update_is_started_again`): `fw_begin`
  does not make the stored application invalid
- `loader-hash-unchecked` (scenario `a_bad_hash_leaves_no_application`): `fw_end` acks data whose SHA-256 is not the header's
- `loader-repeat-refused` (scenario `a_repeated_chunk_is_acked_again`): a chunk sent twice is refused `out_of_order`
- `loader-board-unchecked` (scenario `a_wrong_board_is_refused`): `fw_begin` takes an image for another board
- `loader-gap-accepted` (scenario `a_chunk_out_of_order_is_refused`): a chunk that skips ahead is written and acked
- `loader-answers-application-commands` (scenario `a_loader_answers_only_the_update_messages`): a loader answers `get_stats`
- `loader-restart-ignored` (scenario `a_chunk_out_of_order_is_refused`): a second `fw_begin` does not start the update over
- `loader-reply-limit-unstated` (L1): the loader's `ready` has no `max_reply_ms`
- `loader-reply-limit-over-cap` (L1): the loader's `max_reply_ms` is past the largest the specification allows
- `loader-ready-hides-app` (L1): the loader's `ready` names no application although a valid one is stored

- `sfd-ignored` (Q1): a frame is received whatever its SFD
- `crc-always-ok` (Q2): a corrupted FCS is reported as crc `ok`
- `tx-bad-fcs` (Q3): transmitted frames carry a wrong FCS
- `strobe-drift` (Q4): every strobe period comes out 1 µs long (a timer reloaded one tick late), so the train drifts
- `slow-turnaround` (Q5): the receiver is ready 600 µs after a main frame, not 40
- `retune-cuts-frame` (Q6): an `rx_on` on another frequency without `force` retunes at once, in the middle of a frame
- `ack-after-retune` (Q6): the `ack` of a deferred retune comes only when the retune is applied, after the frame
- `retune-keeps-first` (Q6): a newer `rx_on` does not replace a waiting retune
- `cancel-ignored` (Q6): an `rx_on` to the current frequency does not cancel a waiting retune
- `tx-defers-ack` (Q6): an `rx_on`, `idle` or `rx_scan` during a transmission is acked only when it ends
- `idle-aborts-frame` (scenario `idle_drops_a_frame_in_progress`): `idle` during a frame reports `rx_abort`
- `idle-delivers-frame` (scenario `idle_drops_a_frame_in_progress`): the frame an `idle` interrupted is still delivered at its end
- `tx-drops-commands` (Q6): an `rx_on`, `idle` or `rx_scan` during a transmission is acked but never applied
- `strobe-gap-ignored` (C9): a `tx` whose strobe leaves a gap below `strobe_min_gap_us` is accepted
- `tx-ignores-idle` (Q6): an `idle` during a transmission is acked and not applied, so the radio receives after it as
  its `then_rx` asks; the other commands behind a transmission are applied
- `slow-listen` (Q6): `rx_on` starts the 802.15.4 receiver 1.2 ms after the command, not 40 µs
- `gfsk-slow-listen` (F6): `rx_on` starts the `gfsk_raw` receiver 5 ms after the command, not 0.1
- `late-rx` (C2): every `rx_frame` is written 2 ms after its frame ended
- `overflow-silent` (C4): dropped frames are not counted
- `scan-no-hold` (Q7): the scan hops on after a frame instead of holding
- `both-links` (C7): both links are accepted as host link
- `no-release-on-close` (C7): closing the USB port neither releases the claim nor idles the radios
- `takeover-by-any` (C7): after 60 s of silence any command on the other link takes the claim, not only `hello`
- `takeover-keeps-radios` (C7): a takeover leaves the radios configured and receiving
- `no-expiry` (C7): the claim never expires
- `cca-ignored` (Q8): the clear-channel check never finds the channel busy
- `cca-miss-once` (not a bug; Q8, F8): the first clear-channel check of a boot finds the channel clear, as if it sampled
  a gap of the carrier, and the frame goes out; the check after it is right
- `logs-first` (C8): logs keep their queue slots and `rx_frame` events are dropped instead
- `replies-take-no-slot` (C4): events keep QUEUE_DEPTH entries whatever waits and replies have only a fixed reserve besides, so a reply that waits unread beyond it is lost (the old accounting)
- `param-during-tx` (C9): a radio param is applied while the radio transmits, not answered `radio_busy`
- `late-strobe-accepted` (C9): an `at_time` strobe whose first frame lies before the command is sent
- `gfsk-sync-wrong` (F2): transmitted frames carry a sync word with its last byte flipped
- `gfsk-short-preamble` (F3): a transmitted preamble is four bytes short of what was asked
- `gfsk-rx-len` (F4): an `rx_frame` carries the frame's own bytes, not exactly `rx_capture_bytes`
- `gfsk-no-timeout` (F5): a preamble without a sync word never gives `rx_abort`
- `gfsk-retune-cuts-frame` (F6): an `rx_on` on another frequency without `force` retunes at once, in the middle of a preamble
- `gfsk-slow-turnaround` (F9): the receiver is ready 4 ms after a main frame, not 0.5
- `gfsk-scan-hops-in-preamble` (F7): the scan hops on while a preamble is arriving
- `gfsk-cca-ignored` (F8): the clear-channel check never finds the channel busy
- `gfsk-sends-twice` (F8): a `gfsk_raw` frame goes out twice, the second copy 400 µs after the first one's end, and the `tx` gets one `tx_done`
- `gfsk-sends-nothing` (F8): a `gfsk_raw` `tx` is answered `tx_done` and nothing goes on the air
- `min-psdu-ignored` (scenarios `short_frames_below_rx_min_psdu_are_dropped`, `short_frame_with_bad_fcs_is_dropped`, Q9): `rx_min_psdu` is accepted but every frame is reported
- `min-psdu-inclusive` (the same): a frame whose length equals `rx_min_psdu` is dropped too
- `short-no-hold` (the same): a dropped frame does not restart the scan hold
- `short-not-counted` (the same, Q9): a dropped frame is not counted in `stats.rx_short`
- `rssi-cached` (Q10, F10): `get_rssi` answers with the level of 5 ms ago, a cache, not a reading taken after the command
- `rssi-no-reading` (Q10, F10): `get_rssi` answers −127, as if no reading existed, until the receiver has listened for 1 ms
- `rssi-not-held` (Q10, F10): `get_rssi` answers at once, with the quiet level, while the receiver is still starting
- `rssi-slow` (Q10, F10, with a stated reply bound): `get_rssi` is answered 8 ms late
- `scan-cuts-frame` (scenarios `get_rssi_behind_a_waiting_scan_is_busy`, `gfsk_get_rssi_behind_a_waiting_scan_is_busy`): an `rx_scan` that arrives while a frame is arriving starts at once and cuts the frame, instead of waiting for it
- `reading-immediate`, `reading-213us` (not bugs; scenarios `get_rssi_during_the_shortest_scan_dwell`, `gfsk_get_rssi_during_the_shortest_scan_dwell`): a conforming stand-in whose reading during a scan takes 0 or 213 µs instead of 500 µs
- `rssi-scan-early` (scenarios `get_rssi_during_the_shortest_scan_dwell`, `gfsk_get_rssi_during_the_shortest_scan_dwell`): during a scan `get_rssi` answers at once with the quiet level, before a reading was taken
- `rssi-scan-silent` (the same scenario): a `get_rssi` during a scan whose dwell is shorter than a reading is never answered
- `scan-dwell-not-extended` (scenarios `get_rssi_during_the_shortest_scan_dwell`, `gfsk_get_rssi_during_the_shortest_scan_dwell`): the hop that falls due during a reading restarts the receiver and the reading is lost
- `scan-restarts-same-frequency` (scenarios `scan_on_one_frequency_keeps_a_frame_in_progress`, `gfsk_scan_on_one_frequency_keeps_a_frame_in_progress`): a scan hop to the frequency the radio is on restarts the receiver and drops the frame in progress
- `rssi-held-behind-retune` (scenarios `get_rssi_behind_a_waiting_retune_is_busy`, `gfsk_get_rssi_behind_a_waiting_retune_is_busy`): `get_rssi` behind a retune that waits for a frame is held until the retune applies, not refused `radio_busy`
- `rssi-stays-busy` (the same scenarios): once `get_rssi` was answered `radio_busy` behind a waiting retune, it is answered
  `radio_busy` after the retune has applied too
- `rssi-blind` (Q10, F10): `get_rssi` never sees a carrier, it always answers the quiet level
- `rssi-loud` (Q10, F10): `get_rssi` answers a constant loud level, far above the carrier, whenever there is a carrier on the air (a quiet channel still reads quiet, so the check gets as far as the carrier's window)
- `rssi-foreign-first`, `rssi-foreign-later` (not bugs; Q10, F10): a conforming port whose first, or whose second,
  reading of a carrier after each receiver start is lifted by a foreign signal 25 dB above the carrier; the check must pass
- `rssi-stale-later` (Q10, F10): the first reading of a carrier after each receiver start is right, the later ones
  return the quiet level from before the carrier
- `rssi-dip-later`, `rssi-dip-two-later` (Q10, F10; the first is not a bug): a port whose third, or whose second and
  fourth, reading of a carrier after each receiver start falls in a gap of the carrier and reads the quiet level; one
  gap among the later readings passes, two fail
- `rssi-dip-first-once` (not a bug; Q10, F10): the first reading of the first carrier after a boot falls in a gap;
  the first attempt of that case fails, the retry passes
- `rssi-loud-quiet` (Q10, F10): `get_rssi` reads a loud level on a quiet channel, every time
- `rssi-foreign-quiet` (not a bug; Q10, F10): a conforming port whose first reading of a quiet channel after each
  receiver start is lifted by a foreign signal to a loud level; the check must pass
- `forced-same-frequency-restarts` (Q6, F6; scenarios `forced_rx_on_to_the_current_frequency_*` and their `gfsk_` forms): an
  `rx_on` with `force` to the frequency the radio is already on is taken for a retune: the frame or preamble in progress is
  reported as `rx_abort(forced_retune)` and the receiver restarts
- `forced-cancel-ignored` (Q6, F6; scenarios `forced_rx_on_to_the_current_frequency_cancels_a_waiting_retune` and its `gfsk_`
  form): an `rx_on` with `force` to the current frequency does not cancel the retune that waits
- `forced-keeps-waiting-retune` (Q6, F6; scenarios `forced_rx_on_replaces_a_waiting_retune` and its `gfsk_` form): an `rx_on`
  with `force` to another frequency leaves the retune that waited behind the frame waiting, to be applied after the next frame
- `force-ignored` (Q6, Q10, F10): an `rx_on` with `force` waits for the frame or preamble in progress, as one without it
- `forced-retune-silent` (Q6, Q10, F10): an `rx_on` with `force` retunes at once but the reception it cuts is not reported
  as `rx_abort`
- `forced-abort-wrong-freq`, `forced-abort-wrong-reason` (Q6, Q10, F10): an `rx_on` with `force` reports the reception
  it cuts as `rx_abort(forced_retune)` on the new frequency, or as `rx_abort(tx_started)`
- `forced-gap-once` (not a bug; Q10, F10): a conforming port whose first forced retune of each boot finds no reception in
  progress: on 802.15.4 the frame ended (its `rx_frame`) just before the command, on `gfsk_raw` the preamble's sync timeout
  ran out (its `rx_abort(no_sync_after_preamble)`); the check takes the case again and reports it
- `rssi-held-over-send` (Q10, F10): after a `tx`, `get_rssi` answers with the level from before it until the next
  retune, a cache the send did not refresh
- `waiting-outlives-idle` (scenario `a_later_command_replaces_one_that_waits`): an `idle` does not replace a retune that
  waits for a frame, so `get_rssi` stays `radio_busy` after a later `rx_on` and the old retune is applied at the next frame end
- `refused-tx-idles` (C9): a `tx` refused as too long idles the radio that was receiving
- `refused-scan-idles` (scenario `rx_scan_refused_keeps_receive_state`): a refused `rx_scan` leaves the radio idle
- `refused-drops-waiting` (scenario `a_refused_command_leaves_a_waiting_one_waiting`): a refused `rx_scan` drops a
  retune that waits for a frame, and a `tx` refused `radio_busy` drops an `rx_on` that waits for the transmission
- `both-radios-active` (C10): a command to one radio does not idle the other
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import os
import select
import time

from .. import air as air_module
from .. import bridle

RADIO = {**bridle.RADIO_868, "radio": 0}
READY = {**next(v for v in bridle.POSITIVE if v[0] == "ready_dual_band")[4],
         "info": [{"id": "fw_version", "value": "stub"}, {"id": "radio", "value": RADIO},
                  {"id": "reset_cause", "value": "soft"}]}
CAP_BIT = bridle.RADIO_CAPS_BITS.index


def missing_cap(radio: dict, msg: str, f: dict) -> int | None:
    """The bit of the capability `msg` needs and `radio` lacks (the `unsupported` detail), or None."""
    needs = [("rx_scan", msg == "rx_scan"), ("strobe", "strobe" in f), ("at_time", "t_main_start_us" in f),
             ("cca", "cca_threshold_dbm" in f)]
    return next((CAP_BIT(cap) for cap, wanted in needs if wanted and not radio["caps"].get(cap)), None)


class Stub:
    def __init__(self, bug: str | None):
        self.bug = bug
        self.seq = 0
        self.link_err = 0
        self.configured = False
        self.receiving = False

    def emit(self, msg: str, fields: dict) -> None:
        wire = bridle.frame(bridle.MSG_TYPE[msg], self.seq, bridle.encode_body(msg, fields))[1]
        os.write(1, wire if self.bug == "no-leading-delimiter" else bridle.link_bytes(wire))
        self.seq = (self.seq + 1) % 256
        if self.bug == "extra-log" and msg != "log":
            self.emit("log", {"level": "info", "text": "stub"})

    def boot(self) -> None:
        self.seq, self.link_err = 0, 0
        self.configured = self.receiving = False
        self.emit("ready", {**READY, "cmd_seq": 0})

    def error(self, seq: int, code: str, detail: int = 0) -> None:
        self.emit("error", {"cmd_seq": seq, "code": code, "detail": detail})

    def command(self, msg: str, seq: int, f: dict) -> None:
        """One command, checked in the order of spec §2.2 (type and layout are checked by serve())."""
        radio = f.get("radio")
        cap = missing_cap(RADIO, msg, f)
        if msg == "enter_loader":
            self.error(seq, "unsupported", bridle.DEVICE_CAPS_BITS.index("loader_entry"))  # the stub holds no loader
        elif msg in ("fw_begin", "fw_data", "fw_end", "loader_exit"):  # bug `app-takes-update-messages`
            self.emit("ack", {"cmd_seq": seq})
        elif radio is not None and radio not in (0, bridle.DEVICE_SCOPE):
            self.error(seq, "no_such_radio", radio)
        elif cap is not None:
            self.error(seq, "unsupported", cap)
        elif msg in ("rx_on", "rx_scan", "tx", "get_rssi") and not self.configured:
            self.error(seq, "not_configured")
        elif msg == "tx" and len(f["payload"]) // 2 > RADIO["max_payload_bytes"]:
            self.error(seq, "payload_too_long")
        elif msg == "rx_scan" and f["dwell_us"] < 200:
            self.error(seq, "out_of_range", bridle.field_index("rx_scan", "dwell_us"))
        elif msg == "get_rssi" and not self.receiving:
            self.error(seq, "not_receiving")
        elif msg == "hello":
            self.emit("ready", {**READY, "cmd_seq": seq})
        elif msg in ("soft_reset", "enter_bootloader"):
            self.emit("ack", {"cmd_seq": seq})
            self.boot()  # the stub has no bootloader; a reboot is what a real one would show
        elif msg == "get_stats":
            if self.bug == "late-stats":
                time.sleep(0.3)
            self.emit("stats", {"cmd_seq": seq, **{n: 0 for n in bridle.STATS_FIELDS}, "link_err": self.link_err})
        elif msg == "set_params":
            self.set_params(seq, f)
        elif msg in ("rx_on", "rx_scan"):
            self.receiving = True
            self.emit("ack", {"cmd_seq": seq})
        elif msg == "idle":
            self.receiving = False
            if self.bug != "no-ack-for-idle":
                self.emit("ack", {"cmd_seq": seq})
        elif msg == "tx":
            count = f.get("strobe", {}).get("count", 0)
            self.emit("tx_done", {"cmd_seq": seq, "radio": 0, "t_main_start_us": 0, "t_main_end_us": 0,
                                  "strobe_sent": count, "strobe_late": 0})
        elif msg == "get_rssi":
            self.emit("rssi", {"cmd_seq": seq, "radio": 0, "rssi_dbm": -90})

    def set_params(self, seq: int, f: dict) -> None:
        """All or nothing: the first TLV the stub cannot take refuses the whole set_params."""
        unknown = [p for p in f["params"] if isinstance(p["id"], int)]
        for param in unknown:
            self.emit("error", {"cmd_seq": seq, "code": "unsupported", "detail": param["id"]})
            if self.bug != "set-params-partial":
                return
        applied = []
        for param in f["params"]:
            if param in unknown:
                continue
            value = param["value"]
            if param["id"] == "tx_power_dbm":
                value = max(RADIO["tx_power_min_dbm"], min(RADIO["tx_power_max_dbm"], value))
            self.configured |= param["id"] == "phy_profile"
            applied.append({"id": param["id"], "value": value})
        self.emit("params_ack", {"cmd_seq": seq, "radio": f["radio"], "applied": applied})

    def serve(self) -> None:
        self.boot()
        deframer = bridle.StreamDeframer()
        while chunk := os.read(0, 4096):
            for _, wire in deframer.feed(chunk):
                try:
                    msg_type, seq, body = bridle.parse_message(bridle.cobs_decode(wire))
                except ValueError:
                    self.link_err += self.bug != "no-link-err"
                    continue
                msg = bridle._name(bridle.MSG_TYPE, msg_type)
                takes = self.bug == "app-takes-update-messages" and bridle.is_loader_command(msg_type)
                if not bridle.is_known_command(msg_type) and not takes:
                    self.error(seq, "unknown_type")
                    continue
                if msg == "enter_bootloader" and self.bug == "ignore-magic":
                    self.boot()  # the stub has no bootloader; a reboot is what a real one would show
                    continue
                try:
                    fields = bridle.decode_body(msg, body)
                except ValueError:
                    if self.bug != "lax-errors":
                        self.error(seq, "malformed")
                    continue
                self.command(msg, seq, fields)


# === The lockstep form ===

QUEUE_DEPTH = 24  # the `event_queue_depth` the stub reports: the most events it keeps
REPLY_RESERVE = 2  # bug `replies-take-no-slot`: the slots besides QUEUE_DEPTH that its replies may use

RADIO_154 = {**bridle.RADIO_2G4, "radio": 0}
# Radio 1 is the `gfsk_raw` radio of vector `ready_dual_band`.
RADIO_GFSK = bridle.RADIO_868
RADIO_154 = {**RADIO_154, "strobe_jitter_us": 5}
SIM_BOARD = "stub-sim-board"
SIM_READY = {**next(v for v in bridle.POSITIVE if v[0] == "ready_nrf52840_boot")[4],
             "caps": {"bootloader": False, "usb_cdc": True, "loader_entry": True},
             "info": [{"id": "fw_version", "value": "stub-sim"}, {"id": "board", "value": SIM_BOARD},
                      {"id": "radio", "value": RADIO_154},
                      {"id": "radio", "value": RADIO_GFSK},
                      {"id": "event_queue_depth", "value": QUEUE_DEPTH},
                      {"id": "reset_cause", "value": "pin"}, {"id": "loader_link", "value": 1}]}
LOADER_LINKS = {"both": (0, 1), "uart": (0,), "usb": (1,), "none": ()}  # `--loader-links`: the links its loader serves


def sim_ready(cause: str, cmd_seq: int = 0, loader_link: bool = True) -> dict:
    """The lockstep stub's `ready` after a boot with this `reset_cause`, for a link its loader serves or not
    (`loader_link`, SPECIFICATION.md §4)."""
    info = [item for item in SIM_READY["info"] if item["id"] not in ("reset_cause", "loader_link")]
    return {**SIM_READY, "cmd_seq": cmd_seq,
            "info": [*info, {"id": "reset_cause", "value": cause}, {"id": "loader_link", "value": int(loader_link)}]}


SIM_LOADER_VERSION = "stub-loader"
SIM_REPLY_LIMIT_MS = 1000  # the `max_reply_ms` the simulated loader states
SIM_LOADER_ROOM_BYTES = 1 << 20  # the largest application the simulated loader has room for


def sim_loader_ready(cause: str, cmd_seq: int, app: bool, max_reply_ms: int | None = SIM_REPLY_LIMIT_MS) -> dict:
    """The simulated loader's `ready` (SPECIFICATION.md §3.3): `proto_major` 255, no `mcu` and no `caps`, the loader's own
    info set and the application it holds when it is valid."""
    info = [{"id": "fw_version", "value": SIM_LOADER_VERSION}, {"id": "board", "value": SIM_BOARD},
            {"id": "reset_cause", "value": cause}, {"id": "app_valid", "value": int(app)}]
    if max_reply_ms is not None:
        info.append({"id": "max_reply_ms", "value": max_reply_ms})
    if app:
        info += [{"id": "app_fw_version", "value": "stub-sim"},
                 {"id": "app_proto", "value": {"major": bridle.PROTO_MAJOR, "minor": bridle.PROTO_MINOR}}]
    return {"cmd_seq": cmd_seq, "proto_major": bridle.LOADER_PROTO_MAJOR, "proto_minor": bridle.LOADER_REVISION,
            "info": info}


CLAIM_EXPIRY_US = 60_000_000  # SPECIFICATION.md §2.1: a host link expires after 60 s without a valid command
RAMP_US = 40
QUIET_DBM = -95  # the level of a channel with nothing on it
RSSI_CACHE_AGE_US = 5000  # bug `rssi-cached`: how old the level it answers with is
RSSI_NO_READING_DBM = -127  # bug `rssi-no-reading`: the level of "no reading yet"
RSSI_WARM_UP_US = 1000  # bug `rssi-no-reading`: how long after the receiver starts it has no reading
RSSI_SLOW_US = 8000  # bug `rssi-slow`: how late the reply is
RSSI_LOUD_DBM = -30  # bug `rssi-loud`: the constant level
FOREIGN_LIFT_DB = 25  # variants `rssi-foreign-*`: how far a foreign signal lifts a reading of the carrier
FOREIGN_ORDINAL = {"rssi-foreign-first": 0, "rssi-foreign-later": 1}  # which reading of a carrier it lifts
DIP_ORDINALS = {"rssi-dip-later": {2}, "rssi-dip-two-later": {1, 3}, "rssi-dip-first-once": {0}}  # which readings read quiet
QUIET_FOREIGN_DBM = -30  # variant `rssi-foreign-quiet`: the level a foreign signal gives the lifted quiet reading
READING_US = {"reading-immediate": 0, "reading-213us": 213}  # variants: how long a reading during a scan takes
READING_DEFAULT_US = 500  # more than the shortest dwell, so that the dwell is extended once
LEAD_US = 60  # a tx with no time given starts this long after its command
EVENT_KINDS = ("rx_start", "rx_frame", "rx_abort", "log")  # what the queue may drop, in the sense of spec §6


def reading_us(bug: str | None) -> int:
    """How long a reading during a scan takes on the stand-in; a `reading-*` variant changes it, and still conforms."""
    return READING_US.get(bug, READING_DEFAULT_US)


# The receiver bandwidth grid of a gfsk_raw chip, double-sided Hz, narrowest first.
BANDWIDTHS_HZ = (39_000, 46_900, 58_600, 78_200, 117_300, 156_200, 187_200, 234_300, 312_000, 373_600, 467_000)


def bytes_us(n: int, bitrate_bps: int) -> int:
    """The µs `n` bytes take at `bitrate_bps`, rounded to the nearest, as the spec's scenarios time them."""
    return int(n * 8 * 1_000_000 / bitrate_bps + 0.5)


class GfskUnit:
    """Radio 1 of the lockstep stub: a `gfsk_raw` radio with the behaviour F2 to F8 and the scenarios look at.

    It listens from RX_ON_LATENCY_US after an rx_on, detects a preamble after `preamble_detect_bits` of it (from
    the frame's start or from when it listens, whichever is later), matches the sync word, delivers
    exactly `rx_capture_bytes` bytes after it (the frame's own and then noise), and waits `sync_timeout_us` for a
    sync word after a preamble. A transmission checks the channel, when asked, after the settle and starts
    after the ramp."""

    RX_ON_LATENCY_US = 100
    CCA_SETTLE_US = 600
    RAMP_US = 300
    POST_TX_US = 500
    LEAD_US = 320
    LONGEST_WAIT_US = 1_100_000
    MAX_PAYLOAD_BYTES = 100

    def __init__(self, stub: "SimStub"):
        self.s = stub
        self.reset()

    def reset(self) -> None:
        self.profile_set = False
        self.cfg = {"bitrate": 0, "fdev": 0, "bw": 117_300, "sync": b"", "rx_capture_bytes": 0, "bits": 8, "timeout": 0,
                    "pre": 8}
        self.required: set[str] = set()
        self.mode, self.freq, self.ready_at = "idle", 0, 0
        self.receiving = False
        self.awaiting = self.locked = None
        self.pending_tune = None
        self.pending_scan: dict | None = None  # an rx_scan that waits for the frame in progress (SPECIFICATION.md §2.2)
        self.held_rssi: list[tuple[int, int]] = []  # bug `rssi-held-behind-retune`: (link, seq) waiting for the retune
        self.rssi_stuck = False  # bug `rssi-stays-busy`: get_rssi answered busy once, and so ever after
        self.scan: dict | None = None
        self.token = 0  # bumped whenever what was scheduled must not run any more
        self.tx_busy = False
        self.power = 14

    @property
    def configured(self) -> bool:
        return self.profile_set and self.required == {"bitrate", "fdev", "sync", "rx_capture_bytes"}

    def listening(self) -> bool:
        return self.mode in ("rx", "scan")

    def event(self, msg: str, **fields) -> None:
        self.s.event(msg, {"radio": 1, **fields})

    def now32(self) -> int:
        return self.s.now % (1 << 32)

    # === Params ===

    KNOWN_PARAMS = ("phy_profile", "tx_power_dbm", "bitrate_bps", "fdev_hz", "rx_bw_hz", "pulse_shape", "sync_word",
                    "rx_capture_bytes", "preamble_detect_bits", "sync_timeout_us")

    def set_params(self, link: int, seq: int, f: dict) -> None:
        """All or nothing: every TLV is checked first, in order, and the first bad one refuses the whole command."""
        for i, param in enumerate(f["params"]):
            pid = param["id"]
            if isinstance(pid, int) or pid not in self.KNOWN_PARAMS:
                return self.s.error(link, seq, "unsupported", pid if isinstance(pid, int) else bridle.PARAM_ID[pid])
            if pid == "phy_profile" and i != 0:
                return self.s.error(link, seq, "out_of_range", bridle.PARAM_ID[pid])
            if pid == "rx_bw_hz" and not [hz for hz in BANDWIDTHS_HZ if hz >= param["value"]]:
                return self.s.error(link, seq, "out_of_range", bridle.PARAM_ID[pid])
        if self.tx_busy and self.s.bug != "param-during-tx":
            return self.s.error(link, seq, "radio_busy", 0)
        applied = []
        for param in f["params"]:
            pid, value = param["id"], param["value"]
            if pid == "phy_profile":
                self.reset()
                self.profile_set = True
            elif pid == "tx_power_dbm":
                value = self.power = max(RADIO_GFSK["tx_power_min_dbm"], min(RADIO_GFSK["tx_power_max_dbm"], value))
            elif pid == "bitrate_bps":
                self.cfg["bitrate"] = value
                self.required.add("bitrate")
            elif pid == "fdev_hz":
                self.cfg["fdev"] = value
                self.required.add("fdev")
            elif pid == "rx_bw_hz":
                value = self.cfg["bw"] = [hz for hz in BANDWIDTHS_HZ if hz >= value][0]
            elif pid == "sync_word":
                self.cfg["sync"] = bytes.fromhex(value)
                self.required.add("sync")
            elif pid == "rx_capture_bytes":
                self.cfg["rx_capture_bytes"] = value
                self.required.add("rx_capture_bytes")
            elif pid == "preamble_detect_bits":
                self.cfg["bits"] = value
            elif pid == "sync_timeout_us":
                self.cfg["timeout"] = value
            applied.append({"id": pid, "value": value})
        self.s.reply(link, "params_ack", {"cmd_seq": seq, "radio": 1, "applied": applied})

    # === Commands ===

    def command(self, link: int, msg: str, seq: int, f: dict) -> None:
        cap = missing_cap(RADIO_GFSK, msg, f)
        if cap is not None:
            return self.s.error(link, seq, "unsupported", cap)
        if msg in ("rx_on", "tx", "rx_scan", "get_rssi") and not self.configured:
            return self.s.error(link, seq, "not_configured")
        if msg == "tx" and len(f["payload"]) // 2 > self.MAX_PAYLOAD_BYTES:
            return self.s.error(link, seq, "payload_too_long")
        if msg == "rx_scan" and f["dwell_us"] < 200:
            return self.s.error(link, seq, "out_of_range", bridle.field_index("rx_scan", "dwell_us"))
        if msg == "get_rssi" and self.tx_busy:
            return self.s.error(link, seq, "radio_busy")
        if msg == "get_rssi" and not self.listening():
            return self.s.error(link, seq, "not_receiving")
        if msg == "get_rssi" and (self.pending_tune is not None or self.pending_scan is not None or self.rssi_stuck):
            if self.s.bug == "rssi-held-behind-retune" and self.pending_tune is not None:
                self.held_rssi.append((link, seq))
                return
            self.rssi_stuck = self.s.bug == "rssi-stays-busy"
            return self.s.error(link, seq, "radio_busy")
        if msg == "tx" and self.tx_busy:
            return self.s.error(link, seq, "radio_busy")
        if msg in ("rx_on", "rx_scan", "idle"):
            if not (msg == "idle" and self.s.bug == "no-ack-for-idle"):
                self.s.reply(link, "ack", {"cmd_seq": seq})
        if msg == "rx_on":
            self.s.idle_other(1)
            self.receive_on(f["freq_hz"], f["force"] and self.s.bug != "force-ignored")
        elif msg == "idle":
            self.stop_scan()
            self.go_idle()
        elif msg == "rx_scan":
            self.s.idle_other(1)
            if self.receiving and self.listening() and self.s.bug != "scan-cuts-frame":
                self.pending_scan, self.pending_tune = f, None  # starts when the frame ends, as a retune does
            else:
                self.pending_scan = None
                self.start_scan(f)
        elif msg == "tx":
            self.s.idle_other(1)
            self.transmit(link, seq, f)
        elif msg == "get_rssi":
            self.read_rssi(link, seq)

    def receive_on(self, freq: int, force: bool) -> None:
        """`rx_on`: receive on `freq`; on another frequency that is a retune (SPECIFICATION.md section 3.1); a scan ends."""
        self.stop_scan()
        self.pending_scan = None  # an rx_on ends a scan, a waiting one too
        if self.mode != "rx":
            self.start_rx(freq)
        elif freq == self.freq:
            if force and self.s.bug == "forced-same-frequency-restarts":
                self.tune(freq, force)  # `force` read as a retune, though there is none to make
            elif not (force and self.s.bug == "forced-cancel-ignored"):
                self.pending_tune = None  # an rx_on on the current frequency cancels a waiting retune
        else:
            self.tune(freq, force)

    def go_idle(self) -> None:
        self.token += 1
        self.pending_scan = None  # an idle replaces a command that waits (SPECIFICATION.md §2.2)
        if self.s.bug != "waiting-outlives-idle":
            self.pending_tune = None
        self.mode, self.receiving, self.awaiting, self.locked = "idle", False, None, None

    # === Receive ===

    def start_rx(self, freq: int) -> None:
        self.token += 1
        self.mode, self.freq = "rx", freq
        self.ready_at = self.s.now + (5000 if self.s.bug == "gfsk-slow-listen" else self.RX_ON_LATENCY_US)
        self.receiving, self.awaiting, self.locked = False, None, None
        self.look_around()

    def look_around(self) -> None:
        """Frames already on the air on the tuned frequency may still be caught."""
        for frame in self.s.frames:
            if frame.get("gfsk") and frame["start"] <= self.s.now < frame["end"]:
                self.consider(frame)

    def consider(self, frame: dict) -> None:
        if (frame.get("device") or not self.listening() or frame["freq"] != self.freq or self.receiving
                or frame["bitrate"] != self.cfg["bitrate"]):
            return
        at = max(frame["start"], self.ready_at, self.s.now) + bytes_us(self.cfg["bits"] // 8, self.cfg["bitrate"])
        if at > frame["start"] + bytes_us(frame["preamble"], frame["bitrate"]):
            return
        token, epoch = self.token, self.s.epoch
        self.s.at(at, lambda: epoch == self.s.epoch and token == self.token and self.detect(frame))

    def detect(self, frame: dict) -> None:
        if self.receiving or not self.listening() or frame["freq"] != self.freq:
            return
        self.receiving, self.awaiting = True, frame
        if "rx_start" in self.s.mask:
            self.event("rx_start", t_us=self.now32(), freq_hz=frame["freq"], stage="preamble")
        if self.s.bug != "gfsk-no-timeout":
            token, epoch = self.token, self.s.epoch
            wait = self.cfg["timeout"] or self.LONGEST_WAIT_US
            self.s.at(self.s.now + wait, lambda: epoch == self.s.epoch and token == self.token and self.give_up(frame))

    def give_up(self, frame: dict, restart: bool = True) -> None:
        if self.awaiting is not frame:
            return
        if "rx_abort" in self.s.mask:
            self.event("rx_abort", t_us=self.now32(), freq_hz=self.freq, reason="no_sync_after_preamble")
        self.finish(restart=restart)

    def on_start(self, frame: dict) -> None:
        self.consider(frame)

    def on_sync(self, frame: dict) -> None:
        if self.awaiting is not frame or not frame["sync_word"] or frame["sync_word"] != self.cfg["sync"]:
            return
        self.awaiting, self.locked = None, frame
        if "rx_start" in self.s.mask:
            self.event("rx_start", t_us=frame["sync"] % (1 << 32), freq_hz=frame["freq"], stage="sync")
        token, epoch = self.token, self.s.epoch
        self.s.at(frame["sync"] + bytes_us(self.cfg["rx_capture_bytes"], frame["bitrate"]),
                  lambda: epoch == self.s.epoch and token == self.token and self.captured(frame))

    def captured(self, frame: dict) -> None:
        if self.locked is not frame:
            return
        rx_capture_bytes = self.cfg["rx_capture_bytes"]
        body = frame["payload"] if self.s.bug == "gfsk-rx-len" else (
            frame["payload"] + bytes((0x5A + i * 7) & 0xFF for i in range(rx_capture_bytes)))[:rx_capture_bytes]
        collided = any(o is not frame and o["freq"] == frame["freq"] and o["start"] < self.s.now and
                       o["end"] > frame["start"] for o in self.s.frames)
        if collided:
            body = bytes([body[0] ^ 0xFF]) + body[1:]
        self.s.stats["rx_ok"] += 1
        self.event("rx_frame", t_sync_us=frame["sync"] % (1 << 32), freq_hz=frame["freq"], rssi_dbm=frame["level"], lqi=0,
                   fcs="not_checked", payload=body.hex())
        self.finish(restart=False)

    def finish(self, restart: bool) -> None:
        """A reception is over (it ended or was given up): apply a waiting retune and carry on scanning."""
        self.receiving, self.awaiting, self.locked = False, None, None
        if self.pending_tune is not None:
            freq, self.pending_tune = self.pending_tune, None
            self.retune(freq)
        elif self.pending_scan is not None:
            scan, self.pending_scan = self.pending_scan, None
            self.start_scan(scan)  # the frame was not the scan's: no hold
            return
        elif restart:
            self.retune(self.freq)
        if self.scan is not None:
            self.arm_scan(self.scan["due"])

    def read_rssi(self, link: int, seq: int) -> None:
        """`get_rssi`. During a scan a reading takes `reading_us()`, longer than the shortest dwell: the current dwell is
        extended once, to the moment the reading is taken, and the scan goes on after it (SPECIFICATION.md section 3.1)."""
        if self.scan is None:
            return self.s.answer_rssi(link, seq, 1, self.freq, self.ready_at)
        if self.s.bug == "rssi-scan-silent" and self.scan["dwell"] < reading_us(self.s.bug):
            return  # the reading never finishes inside a dwell that short
        if self.s.bug == "rssi-scan-early":
            return self.s.answer_rssi(link, seq, 1, self.freq, self.ready_at, stale=True)
        taken_at = max(self.s.now, self.ready_at) + reading_us(self.s.bug)
        if taken_at > self.scan["due"]:
            if self.s.bug == "scan-dwell-not-extended":
                return  # the hop that falls due restarts the receiver and the reading is lost
            self.scan["due"] = taken_at
            self.arm_scan(taken_at)
        self.s.answer_rssi(link, seq, 1, self.freq, self.ready_at, settle_us=reading_us(self.s.bug))

    # === Retune and scan ===

    def retune(self, freq: int) -> None:
        self.token += 1
        self.s.rssi_held.pop(1, None)
        self.freq, self.ready_at = freq, self.s.now + self.RX_ON_LATENCY_US
        for link, seq in self.held_rssi:
            self.s.answer_rssi(link, seq, 1, self.freq, self.ready_at)
        self.held_rssi = []
        self.look_around()

    def tune(self, freq: int, force: bool) -> None:
        if not self.listening():
            self.freq = freq
            return
        self.stop_scan()
        if self.awaiting and force and self.s.bug == "forced-gap-once" and not self.s.gap_spent:
            self.s.gap_spent = True
            self.give_up(self.awaiting, restart=False)  # the preamble's sync timeout ran out just before the command
        if self.receiving and not force and self.s.bug != "gfsk-retune-cuts-frame":
            self.pending_tune = freq
            return
        if self.receiving and "rx_abort" in self.s.mask and not (force and self.s.bug == "forced-retune-silent"):
            self.event("rx_abort", t_us=self.now32(), **self.s.abort_fields(self.freq, freq, force))
        self.receiving, self.awaiting, self.locked = False, None, None
        self.mode = "rx"
        if force and self.s.bug != "forced-keeps-waiting-retune":
            self.pending_tune = None  # the forced `rx_on` replaces a waiting retune (SPECIFICATION.md section 2.2)
        self.retune(freq)

    def stop_scan(self) -> None:
        self.scan = None
        self.mode = "rx" if self.mode == "scan" else self.mode

    def start_scan(self, f: dict) -> None:
        self.stop_scan()
        self.mode = "scan"
        self.receiving, self.awaiting, self.locked = False, None, None
        self.scan = {"freqs": f["freqs_hz"], "dwell": f["dwell_us"], "idx": 0, "due": self.s.now + f["dwell_us"],
                     "token": 0}
        self.retune(f["freqs_hz"][0])
        self.arm_scan(self.scan["due"])

    def arm_scan(self, when: int) -> None:
        scan = self.scan
        scan["token"] += 1
        token, epoch = scan["token"], self.s.epoch
        self.s.at(when, lambda: epoch == self.s.epoch and self.scan_tick(scan, token))

    def scan_tick(self, scan: dict, token: int) -> None:
        if self.scan is not scan or scan["token"] != token:
            return
        following = scan["freqs"][(scan["idx"] + 1) % len(scan["freqs"])]
        if following == self.freq and self.s.bug != "scan-restarts-same-frequency":
            # A hop to the frequency the radio is on keeps the receiver running and any frame in progress.
            scan["idx"] = (scan["idx"] + 1) % len(scan["freqs"])
            scan["due"] = self.s.now + scan["dwell"]
            return self.arm_scan(scan["due"])
        if self.receiving and self.s.bug != "gfsk-scan-hops-in-preamble":
            return  # waiting for the frame: its end re-arms
        self.receiving, self.awaiting, self.locked = False, None, None
        scan["idx"] = (scan["idx"] + 1) % len(scan["freqs"])
        self.retune(scan["freqs"][scan["idx"]])
        scan["due"] = self.s.now + scan["dwell"]
        self.arm_scan(scan["due"])

    # === Transmit ===

    def transmit(self, link: int, seq: int, f: dict) -> None:
        self.s.hold_rssi_over_send(1, f["freq_hz"])
        self.pending_scan = self.pending_tune = None  # a tx replaces a command that waits (SPECIFICATION.md §2.2)
        self.stop_scan()
        self.token += 1
        token, epoch = self.token, self.s.epoch
        self.receiving, self.awaiting, self.locked = False, None, None
        self.tx_busy, self.mode = True, "tx"
        self.freq = f["freq_hz"]
        start = self.s.now + self.LEAD_US
        cca = f.get("cca_threshold_dbm")
        if cca is not None and self.s.bug != "gfsk-cca-ignored":
            at = self.s.now + self.CCA_SETTLE_US
            start = max(start, at + self.RAMP_US)

            def check():
                if token != self.token or epoch != self.s.epoch:
                    return
                level = self.s.energy(f["freq_hz"], self.s.now)
                if level >= cca and self.s.bug == "cca-miss-once" and not self.s.cca_missed:
                    self.s.cca_missed = True  # this check sampled a gap of the carrier: the frame goes out
                elif level >= cca:
                    self.token += 1
                    self.tx_busy = False
                    self.mode = "idle"
                    if f.get("then_rx"):
                        self.start_rx(f["freq_hz"])
                    self.s.error(link, seq, "channel_busy", level & 0xFFFF)
            self.s.at(at, check)
        self.s.at(start, lambda: token == self.token and epoch == self.s.epoch and self.send(link, seq, f, start))

    def send(self, link: int, seq: int, f: dict, start: int) -> None:
        pre = f.get("preamble_bytes") or self.cfg["pre"]
        if self.s.bug == "gfsk-short-preamble":
            pre -= 4
        sync = bytearray(self.cfg["sync"])
        if self.s.bug == "gfsk-sync-wrong":
            sync[-1] ^= 0xFF
        payload, rate = bytes.fromhex(f["payload"]), self.cfg["bitrate"]
        frame = {"gfsk": True, "freq": f["freq_hz"], "start": start,
                 "sync": start + bytes_us(pre + len(sync), rate),
                 "end": start + bytes_us(pre + len(sync) + len(payload), rate), "level": self.power - 40,
                 "bitrate": rate, "preamble": pre, "sync_word": bytes(sync), "payload": payload, "device": True}
        if self.s.bug != "gfsk-sends-nothing":
            self.s.device_frames.append(frame)
            self.s.add_frame(frame)
        if self.s.bug == "gfsk-sends-twice":
            again = {**frame, "start": frame["end"] + 400}
            again["sync"] = again["start"] + (frame["sync"] - frame["start"])
            again["end"] = again["start"] + (frame["end"] - frame["start"])
            self.s.device_frames.append(again)
            self.s.add_frame(again)
        token, epoch, end = self.token, self.s.epoch, frame["end"]

        def done():
            if token != self.token or epoch != self.s.epoch:
                return
            self.tx_busy = False
            self.s.stats["tx_ok"] += 1
            if f.get("then_rx"):
                self.start_rx(f["freq_hz"])
                self.ready_at = self.s.now + (4000 if self.s.bug == "gfsk-slow-turnaround" else self.POST_TX_US)
            else:
                self.mode = "idle"
            self.s.reply(link, "tx_done", {"cmd_seq": seq, "radio": 1, "t_main_start_us": start % (1 << 32),
                                           "t_main_end_us": end % (1 << 32), "strobe_sent": 0, "strobe_late": 0})
        self.s.at(end, done)


class SimStub:
    """A lockstep co-processor with an 802.15.4 radio 0 and a `gfsk_raw` radio 1 (GfskUnit), driven over the
    control channel."""

    def __init__(self, bug: str | None, control_in: int, control_out: int, link2_in: int | None,
                 loader_links: tuple[int, ...] = LOADER_LINKS["both"]):
        self.bug = bug
        self.loader_links = loader_links  # the links its loader serves: link 0 is UART-like, link 1 USB-like
        self.control_in = os.fdopen(control_in, "r", encoding="ascii", newline="\n")
        self.control_out = control_out
        self.link_fds = [0, link2_in]
        self.now = 0
        self.heap: list = []
        self.order = 0
        self.out: list[tuple[int, int, bytes, int]] = []   # (link, time, decoded, leading delimiters) written since the last reply
        self.frames: list[dict] = []                  # everything on the air
        self.air_cuts: dict[int, int] = {}            # per frequency, when a peer ended its carrier (`air_cut`)
        self.device_frames: list[dict] = []           # what this co-processor transmitted
        self.deframers = [bridle.StreamDeframer(), bridle.StreamDeframer()]
        self.g = GfskUnit(self)
        self.app_valid = True        # the flash holds a valid application; survives every reboot
        self.enter_loader = False    # `enter_loader` was acked: the next boot is the loader's
        self.boot("pin")

    # === Engine ===

    def at(self, t: int, fn) -> None:
        self.order += 1
        heapq.heappush(self.heap, (max(t, self.now), self.order, fn))

    def run(self, until: int, stop: bool = False) -> None:
        while self.heap and self.heap[0][0] <= until and not (stop and self.out):
            t, _, fn = heapq.heappop(self.heap)
            self.now = max(self.now, t)
            fn()
        if not (stop and self.out):
            self.now = max(self.now, until)

    # === Boot and output ===

    def boot(self, cause: str) -> None:
        self.seq = [0, 0]
        self.host: int | None = None
        self.cause = cause           # the `reset_cause` every `ready` reports: link_takeover after a takeover
        self.released = False        # the claim was released by a USB close: only a `hello` takes it
        self.last_command = 0        # when the host link last sent a valid command (µs)
        self.dtr = [True, True]      # link 1 is USB-like; link 0 has no DTR (SPECIFICATION.md §11.1)
        self.held = [False, False]
        self.stats = {"rx_ok": 0, "rx_fcs_bad": 0, "rx_overflow": 0, "tx_ok": 0, "link_err": 0, "log_dropped": 0,
                      "rx_short": 0}
        self.loader = self.enter_loader or not self.app_valid  # SPECIFICATION.md §3.3: a loader starts by itself without an application
        self.enter_loader = False
        self.update: dict | None = None  # the update begun: {"header", "body", "last"}
        self.reset_protocol_state()
        for link in (0, 1):
            self.write(link, "ready", self.ready_fields(cause, link=link))

    def ready_fields(self, cause: str, cmd_seq: int = 0, link: int = 0) -> dict:
        """The `ready` of what runs now, as sent on `link`: the application, or the loader."""
        if self.loader:
            limit = {"loader-reply-limit-unstated": None,
                     "loader-reply-limit-over-cap": bridle.LOADER_MAX_REPLY_MS[1] + 1}.get(self.bug, SIM_REPLY_LIMIT_MS)
            return sim_loader_ready(cause, cmd_seq, self.app_valid and self.bug != "loader-ready-hides-app", limit)
        return sim_ready(cause, cmd_seq, link in self.loader_links)

    def reset_protocol_state(self) -> None:
        """What a boot, a takeover and a USB close share (SPECIFICATION.md §2.1): a transmission stopped without `tx_done`,
        every radio idle and unconfigured, the event queue emptied and `event_mask` back at its boot value. Stats,
        the host link and the counters are the caller's."""
        self.epoch = getattr(self, "epoch", 0) + 1  # cancels what the previous life scheduled, a transmission included
        self.queue: list[dict] = []
        self.overflow = 0
        self.sfd = self.profile_set = None
        self.min_psdu = 0  # param `rx_min_psdu`
        self.mask: set[str] = set()
        self.mode, self.freq, self.ready_at = "idle", 0, 0
        self.locked = self.pending_tune = None
        self.pending_scan: dict | None = None  # an rx_scan that waits for the frame in progress (SPECIFICATION.md §2.2)
        self.held_rssi: list[tuple[int, int]] = []  # bug `rssi-held-behind-retune`
        self.rssi_stuck = False  # bug `rssi-stays-busy`: get_rssi answered busy once, and so ever after
        self.rssi_held: dict[int, int] = {}  # bug `rssi-held-over-send`: per radio, the level from before its last tx
        self.quiet_reads: dict[tuple[int, int], int] = {}  # variant `rssi-foreign-quiet`: quiet readings per receiver start
        self.dip_spent = False  # variant `rssi-dip-first-once`: the one dip of this boot has happened
        self.gap_spent = False  # variant `forced-gap-once`: the one gap of this boot has happened
        self.cca_missed = False  # variant `cca-miss-once`: the one missed clear-channel check of this boot has happened
        self.carrier_reads: dict[tuple[int, int], int] = {}  # variants `rssi-foreign-*`: readings of a carrier per receiver start
        self.pending_ack: tuple[int, int] | None = None  # bug `ack-after-retune`: the ack waits for the retune
        self.after_tx: tuple[str, dict] | None = None  # an rx_on, idle or rx_scan that arrived during a transmission
        self.tx_acks: list[tuple[int, int]] = []  # bug `tx-defers-ack`: acks that wait for the transmission to end
        self.scan: dict | None = None
        self.tx_token = 0
        self.tx_busy = False
        self.power = 8
        self.g.reset()

    def take_over(self, link: int, seq: int) -> None:
        """`hello` on `link` takes a released or expired claim: the protocol state restarts without a reboot and
        the `ready` that answers carries message counter 0 and `reset_cause` link_takeover."""
        if self.bug != "takeover-keeps-radios":
            self.reset_protocol_state()
        self.host, self.released, self.cause, self.last_command = link, False, "link_takeover", self.now
        self.seq[link] = 0
        self.reply(link, "ready", self.ready_fields(self.cause, seq, link))

    def close_link(self, link: int) -> None:
        """The host closes the port of `link` (DTR low): only link 1 has a DTR. The claim of a closed host link is
        released and the radios go idle at once."""
        if link != 1:
            raise ValueError("link 0 is UART-like and has no DTR")
        self.dtr[1] = False
        if self.host == 1 and self.bug != "no-release-on-close":
            self.reset_protocol_state()
            self.host, self.released = None, True

    def open_link(self, link: int) -> None:
        """The host opens the port of `link` again (DTR high); with no host link chosen yet it gets the boot `ready`."""
        if link != 1:
            raise ValueError("link 0 is UART-like and has no DTR")
        self.dtr[1] = True
        if self.host is None and not self.released:
            self.write(1, "ready", self.ready_fields(self.cause, link=1))

    def write(self, link: int, msg: str, fields: dict) -> None:
        if not self.dtr[link]:
            return  # nobody has the port open
        decoded, _ = bridle.frame(bridle.MSG_TYPE[msg], self.seq[link], bridle.encode_body(msg, fields))
        self.seq[link] = (self.seq[link] + 1) % 256
        self.out.append((link, self.now, decoded, 0 if self.bug == "no-leading-delimiter" else 1))

    def reply(self, link: int, msg: str, fields: dict) -> None:
        """A reply: never dropped; queued while the host does not read."""
        self.deliver(link, {"kind": "reply", "msg": msg, "fields": fields})

    def event(self, msg: str, fields: dict) -> None:
        """An event, to the host link only, subject to the queue's drop rules (spec §6)."""
        if self.host is None:
            return
        if msg == "rx_frame" and self.bug == "late-rx":
            self.at(self.now + 2000, lambda epoch=self.epoch: epoch == self.epoch and self.deliver(
                self.host, {"kind": "rx_frame", "msg": msg, "fields": fields}))
            return
        self.deliver(self.host, {"kind": msg if msg in EVENT_KINDS else "event", "msg": msg, "fields": fields})

    def deliver(self, link: int, entry: dict) -> None:
        if not self.held[link]:
            self.write(link, entry["msg"], entry["fields"])
            return
        if entry["kind"] == "reply":
            self.queue.append({**entry, "link": link})
            if self.bug == "replies-take-no-slot":
                # The old accounting: events keep QUEUE_DEPTH entries whatever waits, and the reserve is all a reply has.
                if len(self.queue) > QUEUE_DEPTH + REPLY_RESERVE:
                    self.queue.pop()  # the reply that finds no slot is lost
                return
            while self.events() > self.event_limit():  # an owed reply has a slot: an event gives up its slot
                self.drop_event(self.victim())
            return
        if entry["kind"] in EVENT_KINDS and self.events() >= self.event_limit():
            logs = [e for e in self.queue if e["kind"] == "log"]
            if entry["kind"] == "log" or self.bug == "logs-first" or not logs:
                self.drop_event(entry)
                return
            self.drop_event(logs[0])
        self.queue.append({**entry, "link": link})

    def events(self) -> int:
        return sum(e["kind"] in EVENT_KINDS for e in self.queue)

    def event_limit(self) -> int:
        """The events kept now: QUEUE_DEPTH less one for each reply that waits unread (spec §3.2)."""
        if self.bug == "replies-take-no-slot":
            return QUEUE_DEPTH
        return QUEUE_DEPTH - sum(e["kind"] == "reply" for e in self.queue)

    def victim(self) -> dict:
        """The event the queue gives up for a reply: a log first, else the newest."""
        events = [e for e in self.queue if e["kind"] in EVENT_KINDS]
        return next((e for e in events if e["kind"] == "log"), events[-1])

    def drop_event(self, entry: dict) -> None:
        """Count and drop `entry` (queued or not): a log in `log_dropped`, a received frame in `rx_overflow`."""
        if entry in self.queue:
            self.queue.remove(entry)
        if entry["kind"] == "log":
            self.stats["log_dropped"] += 1
        elif self.bug != "overflow-silent":
            self.overflow += 1
            self.stats["rx_overflow"] += 1

    def hold(self, link: int, on: bool) -> None:
        self.held[link] = on
        if not on:
            for entry in self.queue:
                self.write(entry["link"], entry["msg"], entry["fields"])
            self.queue = []
            if self.overflow:
                self.write(link, "rx_overflow", {"dropped": self.overflow})
                self.overflow = 0

    # === Links and commands ===

    def read_links(self) -> None:
        for link, fd in enumerate(self.link_fds):
            if fd is None or not select.select([fd], [], [], 0)[0]:
                continue
            for _, wire in self.deframers[link].feed(os.read(fd, 65536)):
                self.on_frame(link, wire)

    def on_frame(self, link: int, wire: bytes) -> None:
        try:
            msg_type, seq, body = bridle.parse_message(bridle.cobs_decode(wire))
        except ValueError:
            self.stats["link_err"] += 1
            return
        msg = bridle._name(bridle.MSG_TYPE, msg_type)
        answered = bridle.is_loader_command(msg_type) if self.loader else bridle.is_known_command(msg_type)
        if self.loader and self.bug == "loader-answers-application-commands" and msg == "get_stats":
            answered = True
        if not answered:
            self.reply(link, "error", {"cmd_seq": seq, "code": "unknown_type", "detail": 0})
            return
        if msg == "enter_loader" and self.bug == "enter-loader-ignores-magic":
            self.reply(link, "ack", {"cmd_seq": seq})
            self.enter_loader = True
            self.boot("soft")
            return
        try:
            fields = bridle.decode_body(msg, body)
        except ValueError:
            self.reply(link, "error", {"cmd_seq": seq, "code": "malformed", "detail": 0})
            return
        if self.host is None and not self.released:
            self.host = link  # after a reset the first valid command takes the claim
        elif self.host is None or (link != self.host and self.bug != "both-links"):
            expired = self.host is not None and self.now - self.last_command >= CLAIM_EXPIRY_US \
                and self.bug != "no-expiry"
            taker = msg == "hello" or self.bug == "takeover-by-any"
            if (self.host is None or expired) and taker:
                return self.take_over(link, seq)
            self.reply(link, "error", {"cmd_seq": seq, "code": "link_in_use", "detail": 0})
            return
        self.last_command = self.now
        self.command(link, msg, seq, fields)

    def error(self, link: int, seq: int, code: str, detail: int = 0) -> None:
        self.reply(link, "error", {"cmd_seq": seq, "code": code, "detail": detail})

    @property
    def configured(self) -> bool:
        return bool(self.profile_set and self.sfd is not None)

    def loader_command(self, link: int, msg: str, seq: int, f: dict) -> None:
        """One command to the loader (SPECIFICATION.md §3.3): `hello` and the update messages, in the order of §2.2."""
        if msg == "hello":
            return self.reply(link, "ready", self.ready_fields(self.cause, seq))
        if msg == "get_stats":  # bug `loader-answers-application-commands`
            return self.reply(link, "stats", {"cmd_seq": seq, **{n: 0 for n in bridle.STATS_FIELDS}, **self.stats})
        if msg == "fw_begin":
            return self.fw_begin(link, seq, f)
        if msg == "fw_data":
            return self.fw_data(link, seq, f)
        if msg == "fw_end":
            return self.fw_end(link, seq)
        if self.app_valid:  # loader_exit
            self.reply(link, "ack", {"cmd_seq": seq})
            return self.boot("soft")
        self.error(link, seq, "no_app")

    def fw_begin(self, link: int, seq: int, header: dict) -> None:
        if header["header_version"] != bridle.IMAGE_HEADER_VERSION or not 0 < header["body_bytes"] <= SIM_LOADER_ROOM_BYTES:
            return self.error(link, seq, "bad_image")
        if header["board"] != SIM_BOARD and self.bug != "loader-board-unchecked":
            return self.error(link, seq, "wrong_board")
        if self.bug != "loader-keeps-app-valid":
            self.app_valid = False  # before anything is written: an interrupted update ends in the loader
        if self.update is not None and self.bug == "loader-restart-ignored":
            return self.reply(link, "ack", {"cmd_seq": seq})
        self.update = {"header": header, "body": bytearray(), "last": None}
        self.reply(link, "ack", {"cmd_seq": seq})

    def fw_data(self, link: int, seq: int, f: dict) -> None:
        data, field = bytes.fromhex(f["data"]), bridle.field_index("fw_data", "data")
        if not 0 < len(data) <= bridle.FW_DATA_MAX_BYTES:
            return self.error(link, seq, "out_of_range", field)
        update = self.update
        if update is None:
            return self.out_of_order(link, seq, 0)
        have = len(update["body"])
        if (f["offset"], len(data)) == update["last"] and self.bug != "loader-repeat-refused":
            return self.reply(link, "ack", {"cmd_seq": seq})  # the host lost the reply: acked again, not written again
        if f["offset"] != have and not (self.bug == "loader-gap-accepted" and f["offset"] > have):
            return self.out_of_order(link, seq, have)
        if f["offset"] + len(data) > update["header"]["body_bytes"]:
            return self.error(link, seq, "out_of_range", field)
        update["body"] += data
        update["last"] = (f["offset"], len(data))
        self.reply(link, "ack", {"cmd_seq": seq})

    def out_of_order(self, link: int, seq: int, expected: int) -> None:
        """`error(out_of_order)` naming the offset the loader expects next (SPECIFICATION.md §3.3)."""
        self.reply(link, "error", {"cmd_seq": seq, "code": "out_of_order", "detail": 0, "expected_offset": expected})

    def fw_end(self, link: int, seq: int) -> None:
        update = self.update
        have = 0 if update is None else len(update["body"])
        if update is None or have != update["header"]["body_bytes"]:
            return self.out_of_order(link, seq, have)
        self.update = None
        if hashlib.sha256(update["body"]).hexdigest() != update["header"]["sha256"] and self.bug != "loader-hash-unchecked":
            return self.error(link, seq, "bad_hash")
        self.app_valid = True
        self.reply(link, "ack", {"cmd_seq": seq})
        self.boot("soft")  # the loader starts the application

    def command(self, link: int, msg: str, seq: int, f: dict) -> None:
        """One command, checked in the order of spec §2.2."""
        if self.loader:
            return self.loader_command(link, msg, seq, f)
        radio = f.get("radio")
        if radio is not None and radio not in (0, 1, bridle.DEVICE_SCOPE):
            return self.error(link, seq, "no_such_radio", radio)
        if radio == 1 and msg in ("rx_on", "idle", "rx_scan", "tx", "get_rssi"):
            return self.g.command(link, msg, seq, f)
        cap = missing_cap(RADIO_154, msg, f) if radio == 0 else None
        if cap is not None:
            return self.error(link, seq, "unsupported", cap)
        if msg in ("rx_on", "tx", "rx_scan", "get_rssi") and not self.configured:
            return self.error(link, seq, "not_configured")
        if msg == "tx" and len(f["payload"]) // 2 > RADIO_154["max_payload_bytes"]:
            if self.bug == "refused-tx-idles":
                self.mode, self.locked = "idle", None
            return self.error(link, seq, "payload_too_long")
        if msg == "rx_scan" and f["dwell_us"] < 200:
            if self.bug == "refused-scan-idles":
                self.mode, self.locked = "idle", None
            if self.bug == "refused-drops-waiting":
                self.pending_tune = None
            return self.error(link, seq, "out_of_range", bridle.field_index("rx_scan", "dwell_us"))
        if msg == "get_rssi" and self.tx_busy:
            return self.error(link, seq, "radio_busy")
        if msg == "get_rssi" and self.mode not in ("rx", "scan"):
            return self.error(link, seq, "not_receiving")
        if msg == "get_rssi" and (self.pending_tune is not None or self.pending_scan is not None or self.rssi_stuck):
            if self.bug == "rssi-held-behind-retune" and self.pending_tune is not None:
                self.held_rssi.append((link, seq))
                return
            self.rssi_stuck = self.bug == "rssi-stays-busy"
            return self.error(link, seq, "radio_busy")
        if msg == "tx" and self.tx_busy:
            if self.bug == "refused-drops-waiting":
                self.after_tx = None
            return self.error(link, seq, "radio_busy")
        if msg == "tx" and self.bug != "late-strobe-accepted" and bridle.untimely_tx(
                f, f.get("t_main_start_us", 0) - self.now, RAMP_US):
            return self.error(link, seq, "out_of_range", bridle.field_index("tx", "t_main_start_us"))
        if (msg == "tx" and "strobe" in f and self.bug != "strobe-gap-ignored"
                and air_module.strobe_gap_us(f["strobe"]) < max(RAMP_US, RADIO_154["strobe_min_gap_us"])):
            return self.error(link, seq, "out_of_range", bridle.field_index("tx", "strobe"))
        if msg in ("rx_on", "idle", "rx_scan") and self.tx_busy:
            return self.during_tx(link, msg, seq, f)
        if msg == "hello":
            self.reply(link, "ready", sim_ready(self.cause, seq, link in self.loader_links))
        elif msg == "soft_reset":
            self.reply(link, "ack", {"cmd_seq": seq})
            self.boot("soft")
        elif msg == "enter_bootloader":
            self.error(link, seq, "unsupported", bridle.DEVICE_CAPS_BITS.index("bootloader"))
        elif msg == "enter_loader" and link not in self.loader_links and self.bug != "enter-loader-unserved-link":
            self.error(link, seq, "unsupported", bridle.DEVICE_CAPS_BITS.index("loader_entry"))  # the loader does not serve this link
        elif msg == "enter_loader":
            self.reply(link, "ack", {"cmd_seq": seq})
            self.enter_loader = True
            self.boot("soft")
        elif msg == "get_stats":
            self.reply(link, "stats", {"cmd_seq": seq, **{n: 0 for n in bridle.STATS_FIELDS}, **self.stats,
                                       "uptime_ms": self.now // 1000})
        elif msg == "set_params":
            self.set_params(link, seq, f)
        elif msg == "rx_on":
            self.idle_other(0)
            if (self.bug == "ack-after-retune" and self.locked and not f["force"] and f["freq_hz"] != self.freq
                    and self.mode in ("rx", "scan")):
                self.pending_ack = (link, seq)  # held back until the deferred retune is applied
            else:
                self.reply(link, "ack", {"cmd_seq": seq})  # the ack comes first, before any retune or abort
            self.receive_on(f["freq_hz"], f["force"] and self.bug != "force-ignored")
        elif msg == "idle":
            self.stop_scan()
            self.pending_scan = None  # an idle replaces a command that waits (SPECIFICATION.md §2.2)
            if self.bug != "waiting-outlives-idle":
                self.pending_tune = None
            if self.bug != "no-ack-for-idle":
                self.reply(link, "ack", {"cmd_seq": seq})
            if self.locked and self.bug == "idle-aborts-frame" and "rx_abort" in self.mask:
                self.event("rx_abort", {"radio": 0, "t_us": self.now % (1 << 32), "freq_hz": self.freq,
                                        "reason": "forced_retune"})
            keep = self.locked if self.bug == "idle-delivers-frame" else None  # the frame is still delivered at its end
            self.mode, self.locked = "idle", keep
        elif msg == "rx_scan":
            self.idle_other(0)
            self.reply(link, "ack", {"cmd_seq": seq})
            if self.locked and self.mode in ("rx", "scan") and self.bug != "scan-cuts-frame":
                self.pending_scan, self.pending_tune = f, None  # starts when the frame ends, as a retune does
            else:
                self.pending_scan = None
                self.start_scan(f)
        elif msg == "tx":
            self.idle_other(0)
            self.transmit(link, seq, f)
        elif msg == "get_rssi":
            self.read_rssi(link, seq)

    def read_rssi(self, link: int, seq: int) -> None:
        """`get_rssi` on radio 0. During a scan a reading takes `reading_us()`; the current dwell is extended once, to the
        moment the reading is taken, and the scan goes on after it (SPECIFICATION.md section 3.1)."""
        if self.scan is None:
            return self.answer_rssi(link, seq, 0, self.freq, self.ready_at)
        if self.bug == "rssi-scan-silent" and self.scan["dwell"] < reading_us(self.bug):
            return  # the reading never finishes inside a dwell that short
        if self.bug == "rssi-scan-early":
            return self.answer_rssi(link, seq, 0, self.freq, self.ready_at, stale=True)
        taken_at = max(self.now, self.ready_at) + reading_us(self.bug)
        if taken_at > self.scan["due"]:
            if self.bug == "scan-dwell-not-extended":
                return  # the hop that falls due restarts the receiver and the reading is lost
            self.scan["due"] = taken_at
            self.arm_scan(taken_at)
        self.answer_rssi(link, seq, 0, self.freq, self.ready_at, settle_us=reading_us(self.bug))

    def hold_rssi_over_send(self, radio: int, freq: int) -> None:
        """Bug `rssi-held-over-send`: keep the level a `tx` finds, which `get_rssi` answers until the next retune."""
        if self.bug == "rssi-held-over-send":
            self.rssi_held[radio] = self.energy(freq, self.now)

    @staticmethod
    def count_reading(reads: dict[tuple[int, int], int], radio: int, ready_at: int) -> int:
        """How many readings of its kind this receiver start has given before this one."""
        before = reads.get((radio, ready_at), 0)
        reads[(radio, ready_at)] = before + 1
        return before

    def answer_rssi(self, link: int, seq: int, radio: int, freq: int, ready_at: int, settle_us: int = 0,
                    stale: bool = False) -> None:
        """`get_rssi` (SPECIFICATION.md §3.1): the level is read on `freq` once the receiver listens, which is after the command
        arrives, and the reply waits for it."""
        arrived = self.now
        when = arrived if self.bug == "rssi-not-held" else max(arrived, ready_at)
        when += settle_us + (RSSI_SLOW_US if self.bug == "rssi-slow" else 0)

        def reply() -> None:
            now = self.now
            if stale:
                level = QUIET_DBM  # bug `rssi-scan-early`: answered before the reading was taken
            elif self.bug == "rssi-cached":
                level = self.energy(freq, now - RSSI_CACHE_AGE_US)
            elif self.bug == "rssi-no-reading" and now < ready_at + RSSI_WARM_UP_US:
                level = RSSI_NO_READING_DBM
            elif self.bug == "rssi-not-held" and now < ready_at:
                level = QUIET_DBM  # the receiver is not on yet
            elif self.bug == "rssi-held-over-send" and radio in self.rssi_held:
                level = self.rssi_held[radio]
            else:
                level = self.energy(freq, now)
            if self.bug == "rssi-blind":
                level = QUIET_DBM
            elif self.bug == "rssi-loud" and level > QUIET_DBM:
                level = RSSI_LOUD_DBM
            elif self.bug in FOREIGN_ORDINAL and level > QUIET_DBM:
                level += FOREIGN_LIFT_DB if self.count_reading(self.carrier_reads, radio, ready_at) == FOREIGN_ORDINAL[self.bug] else 0
            elif self.bug in DIP_ORDINALS and level > QUIET_DBM:
                if self.count_reading(self.carrier_reads, radio, ready_at) in DIP_ORDINALS[self.bug] and not self.dip_spent:
                    level = QUIET_DBM  # the reading fell in a gap of the carrier
                    self.dip_spent = self.bug == "rssi-dip-first-once"  # once per boot
            elif self.bug == "rssi-stale-later" and level > QUIET_DBM:
                if self.count_reading(self.carrier_reads, radio, ready_at) > 0:
                    level = QUIET_DBM  # the later readings return the level from before the carrier
            elif self.bug == "rssi-loud-quiet" and level <= QUIET_DBM:
                level = RSSI_LOUD_DBM
            elif self.bug == "rssi-foreign-quiet" and level <= QUIET_DBM:
                if self.count_reading(self.quiet_reads, radio, ready_at) == 0:
                    level = QUIET_FOREIGN_DBM
            self.reply(link, "rssi", {"cmd_seq": seq, "radio": radio, "rssi_dbm": level})

        self.at(when, reply)  # after what is already due now, such as a frame that has just gone onto the air

    def during_tx(self, link: int, msg: str, seq: int, f: dict) -> None:
        """`rx_on`, `idle` or `rx_scan` while the radio transmits: acked at once, applied when the transmission ends
        (SPECIFICATION.md section 3.1); a newer one replaces an older."""
        self.idle_other(0)
        if self.bug == "tx-defers-ack":
            self.tx_acks.append((link, seq))
        else:
            self.reply(link, "ack", {"cmd_seq": seq})
        if self.bug != "tx-drops-commands" and not (self.bug == "tx-ignores-idle" and msg == "idle"):
            self.after_tx = (msg, f)

    def end_tx(self, then_rx: bool, freq: int) -> None:
        """The transmission is over: what a command that arrived meanwhile asked for, else the `tx`'s own `then_rx`."""
        after, self.after_tx = self.after_tx, None
        if after is not None:
            msg, f = after
            if msg == "rx_on":
                self.start_rx(f["freq_hz"])
            elif msg == "rx_scan":
                self.start_scan(f)
            else:
                self.mode, self.locked = "idle", None
        elif then_rx:
            self.start_rx(freq)
            if self.bug == "slow-turnaround":
                self.ready_at = self.now + 600
        else:
            self.mode = "idle"

    def receive_on(self, freq: int, force: bool) -> None:
        """`rx_on` on radio 0: receive on `freq`; another frequency is a retune, deferred while a frame arrives
        (SPECIFICATION.md section 3.1) and cancelled by a later `rx_on` on the current one; a scan ends."""
        was_scan = self.mode == "scan"
        self.pending_scan = None  # an rx_on ends a scan, a waiting one too
        self.stop_scan()
        if self.mode != "rx":
            self.start_rx(freq)
        elif freq == self.freq and not was_scan:
            if force and self.bug == "forced-same-frequency-restarts":
                self.tune(freq, force)  # `force` read as a retune, though there is none to make
            elif self.bug != "cancel-ignored" and not (force and self.bug == "forced-cancel-ignored"):
                self.pending_tune = None
        elif freq != self.freq:
            self.tune(freq, force)

    def idle_other(self, radio: int) -> None:
        """A command to `radio` that receives or transmits puts the other radio into idle (SPECIFICATION.md §1)."""
        if self.bug == "both-radios-active":
            return
        if radio == 0:
            self.g.go_idle()
        else:
            self.stop_scan()
            self.mode, self.locked = "idle", None

    def set_params(self, link: int, seq: int, f: dict) -> None:
        """All or nothing, like the gfsk unit's: every TLV is checked first and the first bad one refuses the command."""
        if f["radio"] == 1:
            return self.g.set_params(link, seq, f)
        known = ("event_mask",) if f["radio"] == bridle.DEVICE_SCOPE else \
            ("phy_profile", "sfd", "tx_power_dbm", "rx_min_psdu")
        for i, param in enumerate(f["params"]):
            if isinstance(param["id"], int) or param["id"] not in known:
                pid = param["id"] if isinstance(param["id"], int) else bridle.PARAM_ID[param["id"]]
                return self.error(link, seq, "unsupported", pid)
            if param["id"] == "phy_profile" and i != 0:
                return self.error(link, seq, "out_of_range", bridle.PARAM_ID["phy_profile"])
            if param["id"] == "rx_min_psdu" and param["value"] > 127:
                return self.error(link, seq, "out_of_range", bridle.PARAM_ID["rx_min_psdu"])
        if self.tx_busy and f["radio"] != bridle.DEVICE_SCOPE and self.bug != "param-during-tx":
            return self.error(link, seq, "radio_busy", 0)
        applied = []
        for param in f["params"]:
            value = param["value"]
            if param["id"] == "tx_power_dbm":
                value = max(RADIO_154["tx_power_min_dbm"], min(RADIO_154["tx_power_max_dbm"], value))
            elif param["id"] == "phy_profile":
                self.profile_set, self.sfd, self.min_psdu = True, None, 0
            elif param["id"] == "sfd":
                self.sfd = value
            elif param["id"] == "rx_min_psdu":
                self.min_psdu = value
            elif param["id"] == "event_mask":
                self.mask = {bit for bit, on in value.items() if on}
                continue
            applied.append({"id": param["id"], "value": value})
        self.reply(link, "params_ack", {"cmd_seq": seq, "radio": f["radio"], "applied": applied})

    # === Air ===

    def energy(self, freq: int, t: float) -> int:
        cut = self.air_cuts.get(freq, 0)  # a peer ended what was on `freq` then: a frame that began before is gone after
        levels = [fr["level"] for fr in self.frames
                  if fr["freq"] == freq and fr["start"] <= t < fr["end"] and not fr["start"] < cut <= t]
        return max(levels, default=QUIET_DBM)

    def add_frame(self, frame: dict) -> None:
        """Put a frame on the air now-or-later: the air holds it from its start, receivers see its start, its
        SFD or sync word and its end."""
        gfsk = frame.get("gfsk")
        self.at(frame["start"], lambda: (self.frames.append(frame), gfsk and self.g.on_start(frame)))
        self.at(frame["sync"], lambda: self.g.on_sync(frame) if gfsk else self.on_sync(frame))
        if not gfsk:
            self.at(frame["end"], lambda: self.on_end(frame))

    def on_sync(self, frame: dict) -> None:
        if frame.get("device") or self.mode not in ("rx", "scan") or frame["freq"] != self.freq or self.locked:
            return
        if frame["sfd"] != self.sfd and self.bug != "sfd-ignored":
            return
        if self.ready_at + 32 > frame["sync"]:
            return
        self.locked = frame
        if self.is_short(frame):
            return
        if "rx_start" in self.mask:
            self.event("rx_start", {"radio": 0, "t_us": frame["sync"] % (1 << 32), "freq_hz": frame["freq"],
                                       "stage": "sync"})

    def is_short(self, frame: dict) -> bool:
        """The PHR length (the PSDU with its FCS) is below `rx_min_psdu`: the frame produces no event."""
        if self.bug == "min-psdu-ignored":
            return False
        return len(frame["psdu"]) < self.min_psdu + (1 if self.bug == "min-psdu-inclusive" else 0)

    def on_end(self, frame: dict) -> None:
        if self.locked is not frame:
            return
        self.locked = None
        if self.is_short(frame):
            if self.bug != "short-not-counted":
                self.stats["rx_short"] += 1
            self.after_frame(short=True)
            return
        collided = any(o is not frame and o["freq"] == frame["freq"] and o["start"] < frame["end"] and
                       o["end"] > frame["start"] for o in self.frames)
        good = fcs_ok(frame["psdu"]) and not collided
        if not good and self.bug == "crc-always-ok":
            good = True
        self.stats["rx_ok" if good else "rx_fcs_bad"] += 1
        if good or "rx_fcs_bad" in self.mask:
            self.event("rx_frame", {"radio": 0, "t_sync_us": frame["sync"] % (1 << 32), "freq_hz": frame["freq"],
                              "rssi_dbm": frame["level"], "lqi": 0, "fcs": "ok" if good else "bad",
                              "payload": frame["psdu"].hex()})
            if "log" in self.mask:
                self.event("log", {"level": "info", "text": "rx"})
        self.after_frame()

    def after_frame(self, short: bool = False) -> None:
        """What follows any frame that ended, reported or dropped: a waiting retune, then the scan's hold."""
        if self.pending_tune is not None:
            freq, self.pending_tune = self.pending_tune, None
            self.retune(freq)
            if self.pending_ack is not None:
                (ack_link, ack_seq), self.pending_ack = self.pending_ack, None
                self.reply(ack_link, "ack", {"cmd_seq": ack_seq})
        elif self.pending_scan is not None:
            scan, self.pending_scan = self.pending_scan, None
            self.start_scan(scan)  # the frame was not the scan's: no hold
            return
        if self.scan is not None:
            self.frame_ended_in_scan(short)

    # === Receive, retune, scan ===

    def listen_delay(self) -> int:
        """From the command to the receiver listening."""
        return 1200 if self.bug == "slow-listen" else RAMP_US

    def start_rx(self, freq: int) -> None:
        self.mode, self.freq, self.ready_at, self.locked = "rx", freq, self.now + self.listen_delay(), None

    def retune(self, freq: int) -> None:
        self.rssi_held.pop(0, None)
        self.freq, self.ready_at, self.locked = freq, self.now + self.listen_delay(), None
        for link, seq in self.held_rssi:
            self.answer_rssi(link, seq, 0, self.freq, self.ready_at)
        self.held_rssi = []

    def abort_fields(self, freq: int, new_freq: int, force: bool) -> dict:
        """The `freq_hz` and `reason` of the `rx_abort` for a reception on `freq` that a retune to `new_freq` cuts, as the
        bugs `forced-abort-wrong-freq` and `forced-abort-wrong-reason` misreport a forced one."""
        if force and self.bug == "forced-abort-wrong-freq":
            return {"freq_hz": new_freq, "reason": "forced_retune"}
        if force and self.bug == "forced-abort-wrong-reason":
            return {"freq_hz": freq, "reason": "tx_started"}
        return {"freq_hz": freq, "reason": "forced_retune" if force else "tx_started"}

    def tune(self, freq: int, force: bool) -> None:
        if self.mode not in ("rx", "scan"):
            self.freq = freq
            return
        self.stop_scan()
        if self.locked and force and self.bug == "forced-gap-once" and not self.gap_spent:
            self.gap_spent = True
            self.on_end(self.locked)  # the frame ended just before the command, which finds the next one's preamble
        if self.locked and not force and self.bug != "retune-cuts-frame":
            if not (self.bug == "retune-keeps-first" and self.pending_tune is not None):
                self.pending_tune = freq
            return
        if self.locked:
            if "rx_abort" in self.mask and not (force and self.bug == "forced-retune-silent"):
                self.event("rx_abort", {"radio": 0, "t_us": self.now % (1 << 32),
                                        **self.abort_fields(self.freq, freq, force)})
        self.mode = "rx"
        if force and self.bug != "forced-keeps-waiting-retune":
            self.pending_tune = None  # the forced `rx_on` replaces a waiting retune (SPECIFICATION.md section 2.2)
        self.retune(freq)

    def stop_scan(self) -> None:
        self.scan = None
        self.mode = "rx" if self.mode == "scan" else self.mode

    def start_scan(self, f: dict) -> None:
        self.stop_scan()
        self.rssi_held.pop(0, None)
        self.mode, self.freq, self.ready_at, self.locked = "scan", f["freqs_hz"][0], self.now + RAMP_US, None
        self.scan = {"freqs": f["freqs_hz"], "dwell": f["dwell_us"], "hold": f["hold_us"], "idx": 0,
                     "due": self.now + f["dwell_us"], "hold_until": 0, "token": 0}
        self.arm_scan(self.scan["due"])

    def arm_scan(self, when: int) -> None:
        scan = self.scan
        scan["token"] += 1
        token = scan["token"]
        self.at(when, lambda: self.scan_tick(scan, token))

    def scan_tick(self, scan: dict, token: int) -> None:
        if self.scan is not scan or scan["token"] != token:
            return  # ended or superseded
        following = scan["freqs"][(scan["idx"] + 1) % len(scan["freqs"])]
        if following == self.freq and self.bug != "scan-restarts-same-frequency":
            # A hop to the frequency the radio is on keeps the receiver running and any frame in progress.
            scan["idx"] = (scan["idx"] + 1) % len(scan["freqs"])
            scan["due"] = self.now + scan["dwell"]
            return self.arm_scan(scan["due"])
        if self.locked and not (following == self.freq):
            return  # waiting for the frame: its end re-arms
        self.locked = None
        scan["idx"] = (scan["idx"] + 1) % len(scan["freqs"])
        self.retune(scan["freqs"][scan["idx"]])
        scan["due"] = self.now + scan["dwell"]
        self.arm_scan(scan["due"])

    def frame_ended_in_scan(self, short: bool = False) -> None:
        scan = self.scan
        if scan["hold"] and self.bug != "scan-no-hold" and not (self.bug == "short-no-hold" and short):
            scan["hold_until"] = max(scan["hold_until"], self.now + scan["hold"])
            scan["due"] = max(scan["due"], scan["hold_until"])
        self.arm_scan(scan["due"])

    # === Transmit ===

    def transmit(self, link: int, seq: int, f: dict) -> None:
        self.hold_rssi_over_send(0, f["freq_hz"])
        self.pending_scan = self.pending_tune = None  # a tx replaces a command that waits (SPECIFICATION.md §2.2)
        self.stop_scan()
        if self.locked:
            self.locked = None
        payload = bytes.fromhex(f["payload"])
        strobe = f.get("strobe")
        earliest = self.now + LEAD_US
        if strobe:
            train_ns = (strobe["count"] - 1) * strobe["period_ns"] + strobe["main_gap_ns"]
            t_main = f.get("t_main_start_us", earliest + -(-train_ns // 1000))
        else:
            t_main = f.get("t_main_start_us", earliest)
        plan = []  # (start µs, psdu)
        if strobe:
            template = bytes.fromhex(strobe["frame_template"])
            for k in range(strobe["count"]):
                back_ns = strobe["main_gap_ns"] + (strobe["count"] - 1 - k) * strobe["period_ns"]
                start = t_main - back_ns / 1000 if self.bug != "strobe-drift" else \
                    t_main - strobe["main_gap_ns"] // 1000 - (strobe["count"] - 1 - k) * (strobe["period_ns"] // 1000 + 1)
                start = int(start + 0.5)
                counter = ((t_main - start) * 1000 // strobe["counter_unit_ns"] + strobe["counter_adjust"]) \
                    % (1 << (8 * strobe["counter_width"]))
                frame = bytearray(template)
                frame[strobe["counter_offset"]:strobe["counter_offset"] + strobe["counter_width"]] = \
                    counter.to_bytes(strobe["counter_width"], "big")
                plan.append((start, bytes(frame)))
        plan.append((t_main, payload))
        self.tx_busy, self.mode = True, "tx"
        self.tx_token += 1
        token, epoch = self.tx_token, self.epoch
        cca = f.get("cca_threshold_dbm")
        if cca is not None and self.bug != "cca-ignored":
            def check(start=plan[0][0]):
                if token != self.tx_token or epoch != self.epoch:
                    return
                level = self.energy(f["freq_hz"], self.now)
                if level >= cca and self.bug == "cca-miss-once" and not self.cca_missed:
                    self.cca_missed = True  # this check sampled a gap of the carrier: the frame goes out
                elif level >= cca:
                    self.tx_token += 1
                    self.tx_busy = False
                    self.mode = "rx" if f.get("then_rx") else "idle"
                    if self.mode == "rx":
                        self.start_rx(f["freq_hz"])
                    self.error(link, seq, "channel_busy", level & 0xFFFF)
            self.at(plan[0][0] - RAMP_US, check)
        self.freq = f["freq_hz"]
        for i, (start, psdu) in enumerate(plan):
            last = i == len(plan) - 1
            self.at(start, lambda s=start, p=psdu, last=last: self.send_frame(token, epoch, f, seq, link, s, p, last,
                                                                               len(plan) - 1))

    def send_frame(self, token, epoch, f, seq, link, start, psdu, last, strobe_count) -> None:
        if token != self.tx_token or epoch != self.epoch:
            return
        wire = air_module.with_fcs(psdu, bad=self.bug == "tx-bad-fcs")
        end = start + (5 + 1 + len(wire)) * 32
        frame = {"freq": f["freq_hz"], "start": start, "sync": start + 160, "end": end, "sfd": self.sfd,
                 "psdu": wire, "level": self.power - 40, "device": True}
        self.device_frames.append(frame)
        self.add_frame(frame)
        if last:
            def done():
                if token != self.tx_token or epoch != self.epoch:
                    return
                self.tx_busy = False
                self.stats["tx_ok"] += 1
                self.end_tx(bool(f.get("then_rx")), f["freq_hz"])
                self.reply(link, "tx_done", {"cmd_seq": seq, "radio": 0, "t_main_start_us": start % (1 << 32),
                                             "t_main_end_us": end % (1 << 32), "strobe_sent": strobe_count,
                                             "strobe_late": 0})
                for ack_link, ack_seq in self.tx_acks:
                    self.reply(ack_link, "ack", {"cmd_seq": ack_seq})
                self.tx_acks = []
            self.at(end, done)

    # === Control channel ===

    def respond(self, lines: list[str]) -> None:
        text = "".join(f"frame {link} {t} {decoded.hex()} {lead}\n" for link, t, decoded, lead in self.out)
        self.out = []
        os.write(self.control_out, (text + "".join(line + "\n" for line in lines) + "ok\n").encode("ascii"))

    def control(self, line: str) -> list[str]:
        self.read_links()
        cmd, *args = line.split(None, 1)
        rest = args[0] if args else ""
        if cmd == "now":
            return [f"now {self.now}"]
        if cmd == "advance":
            parts = rest.split()
            self.run(self.now + int(parts[0]), stop=len(parts) > 1)
            return [f"now {self.now}"]
        if cmd == "reset":
            self.boot("pin")
        elif cmd == "hold":
            parts = rest.split()
            self.hold(int(parts[0]), parts[1] == "on")
        elif cmd in ("link_close", "link_open"):
            (self.close_link if cmd == "link_close" else self.open_link)(int(rest))
        elif cmd == "air":
            f = json.loads(rest)
            if "psdu_hex" not in f:
                self.air_gfsk(f)
                return []
            psdu = bytes.fromhex(f["psdu_hex"])
            start, sync, end = air_module.frame_times(f["t_us"], len(psdu))
            self.add_frame({"freq": f["freq_hz"], "start": int(start), "sync": int(sync), "end": int(end),
                            "sfd": f.get("sfd", air_module.IO_SFD), "level": f.get("level_dbm", -60),
                            "psdu": air_module.with_fcs(psdu, f.get("fcs") == "bad")})
        elif cmd == "air_cut":
            self.air_cuts[int(rest)] = self.now  # a transmitter that is stopped: its carrier ends now, not at its frame's end
        elif cmd == "air_log":
            return [f"txg {fr['freq']} {fr['start']} {fr['sync']} {fr['end']} {fr['bitrate']} {fr['preamble']} "
                    f"{fr['sync_word'].hex() or '-'} {fr['payload'].hex() or '-'}" if fr.get("gfsk") else
                    f"tx {fr['freq']} {fr['start']} {fr['sync']} {fr['end']} {fr['sfd']} {fr['psdu'].hex()}"
                    for fr in self.device_frames]
        else:
            raise ValueError(f"unknown control command {line!r}")
        return []

    def air_gfsk(self, f: dict) -> None:
        """A peer's `gfsk_raw` frame (SPECIFICATION.md §11.1), timed as the spec's scenarios time it."""
        rate, pre = f["bitrate_bps"], f["preamble_bytes"]
        sync, payload = bytes.fromhex(f.get("sync_hex", "")), bytes.fromhex(f.get("payload_hex", ""))
        start = f["t_us"]
        self.add_frame({"gfsk": True, "freq": f["freq_hz"], "start": start,
                        "sync": start + bytes_us(pre + len(sync), rate),
                        "end": start + bytes_us(pre + len(sync) + len(payload), rate),
                        "level": f.get("level_dbm", -60), "bitrate": rate, "preamble": pre, "sync_word": sync,
                        "payload": payload})

    def serve(self) -> None:
        for line in self.control_in:
            try:
                lines = self.control(line.strip())
            except (ValueError, KeyError, IndexError) as exc:
                self.out = []
                os.write(self.control_out, f"error {exc}\n".encode("ascii"))
                continue
            self.respond(lines)


def fcs_ok(psdu: bytes) -> bool:
    return air_module.AirFrame(0, 0, 0, 0, 0, psdu).fcs_ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    bugs = ["no-link-err", "late-stats", "extra-log", "lax-errors", "ignore-magic",
            "sfd-ignored", "crc-always-ok", "tx-bad-fcs", "strobe-drift", "slow-turnaround", "retune-cuts-frame",
            "late-rx", "overflow-silent", "scan-no-hold", "both-links", "cca-ignored", "cca-miss-once", "logs-first", "replies-take-no-slot",
            "forced-same-frequency-restarts", "forced-cancel-ignored", "forced-keeps-waiting-retune",
            "param-during-tx", "late-strobe-accepted", "gfsk-sync-wrong", "gfsk-short-preamble", "gfsk-rx-len",
            "gfsk-no-timeout", "gfsk-retune-cuts-frame", "gfsk-scan-hops-in-preamble", "gfsk-cca-ignored", "gfsk-sends-twice", "gfsk-sends-nothing",
            "both-radios-active", "ack-after-retune", "gfsk-slow-turnaround", "refused-scan-idles", "no-ack-for-idle",
            "set-params-partial",
            "retune-keeps-first", "cancel-ignored", "tx-defers-ack", "tx-drops-commands", "tx-ignores-idle", "strobe-gap-ignored", "slow-listen",
            "gfsk-slow-listen", "idle-aborts-frame", "idle-delivers-frame", "no-release-on-close", "takeover-by-any",
            "takeover-keeps-radios", "no-expiry", "rssi-cached", "rssi-no-reading", "rssi-not-held", "rssi-slow",
            "rssi-held-over-send", "rssi-blind", "rssi-loud", "rssi-foreign-first", "rssi-foreign-later", "rssi-stale-later", "rssi-dip-later", "rssi-dip-two-later", "rssi-dip-first-once", "rssi-loud-quiet", "rssi-foreign-quiet", "rssi-held-behind-retune", "rssi-scan-early", "rssi-scan-silent", "scan-dwell-not-extended", "scan-restarts-same-frequency", "reading-immediate", "reading-213us", "scan-cuts-frame", "rssi-stays-busy",
            "waiting-outlives-idle", "refused-drops-waiting", "refused-tx-idles", "min-psdu-ignored", "min-psdu-inclusive", "short-no-hold",
            "short-not-counted", "force-ignored", "forced-retune-silent", "forced-abort-wrong-freq",
            "forced-abort-wrong-reason", "forced-gap-once", "app-takes-update-messages", "enter-loader-ignores-magic",
            "loader-keeps-app-valid", "loader-hash-unchecked", "loader-repeat-refused", "loader-board-unchecked",
            "loader-gap-accepted", "loader-answers-application-commands", "loader-restart-ignored",
            "loader-ready-hides-app", "loader-reply-limit-unstated", "loader-reply-limit-over-cap",
            "enter-loader-unserved-link", "no-leading-delimiter"]
    parser.add_argument("--bug", choices=bugs)
    parser.add_argument("--control-fd-in", type=int)
    parser.add_argument("--control-fd-out", type=int)
    parser.add_argument("--link2-fd-in", type=int)
    parser.add_argument("--loader-links", choices=sorted(LOADER_LINKS), default="both",
                        help="the links its loader serves, in the lockstep form: link 0 is UART-like, link 1 USB-like")
    args = parser.parse_args()
    if args.control_fd_in is not None:
        SimStub(args.bug, args.control_fd_in, args.control_fd_out, args.link2_fd_in, LOADER_LINKS[args.loader_links]).serve()
    else:
        Stub(args.bug).serve()
