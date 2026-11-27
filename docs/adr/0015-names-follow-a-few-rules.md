# ADR 0015: Names follow a few rules

**Status:** Accepted

## Context

Up to protocol 0.8 the names of messages, fields, codes and constants had grown one at a time. Some said the wrong
thing: `rx_queue_depth` bounded a queue that holds every event, and `ready.chip_id` named the MCU while each radio
descriptor had a `chip` of its own. One word meant two things: "CRC" was both the check of a message on the link and
the check of a frame on the air, and an `rx` event carried one and was protected by the other. The same thing went by
several names: a frame with a bad check was `crc_error_rx` in the event mask, `rx_crc_err` in the counters and `bad` in
the event. One name was not usable at all: a field called `template` gives a C++ parser that does not compile, because
the Kaitai compiler turns a field into a method of the same name.

While one firmware and one host speak the protocol, a rename costs one coordinated change. Once it is published, every
rename has to keep the old name alive (§10.2 of the specification).

## Options considered

- **Fix only the names that are wrong.** The rest stays inconsistent, and each later addition is named by whatever is
  nearest.
- **Rename by rules, written down, in one release that changes nothing else** (chosen).

## Decision

Names in `bridle.ksy`, in the specification's prose and in the generated headers follow these rules.

1. **CRC is the link's check, FCS is the radio frame's check.** The trailer of a message is `crc`. Everything about
   the check of a received frame says `fcs`: the field `rx_frame.fcs`, the enum `fcs_state`, the event-mask bit and the
   counter `rx_fcs_bad`, the profile key `-fcs`.
2. **Everything about reception starts with `rx_`:** the events `rx_start`, `rx_frame`, `rx_abort` and `rx_overflow`,
   the event-mask bits and the counters. A bare `rx` is not a name.
3. **A unit suffix means a quantity in that unit**: `_us`, `_ns`, `_ms`, `_hz`, `_dbm`, `_bps`, `_bits`. A length in
   bytes ends in `_bytes`. A count has no unit suffix. The two prefixes the Kaitai compiler asks for are kept as it
   writes them: `len_<field>` for the length of a field and `num_<field>` for the count of a repeated one, so the
   count of `freqs_hz` is `num_freqs_hz`.
4. **A capability has the name of the flag or command it unlocks**: `strobe`, `at_time`, `cca`, `rx_scan`.
5. **An error code says what failed.** Where two codes could both be read as "busy", each says what is busy:
   `radio_busy`, `channel_busy`, `link_in_use`. A code that answers more than one kind of mistake is named for all of
   them: `out_of_range` for any value outside its range, `malformed` for any body that does not match its layout.
6. **A timing bound is named after the command it bounds, a time field after the moment it marks**:
   `-rx-on-latency-us`, `-tx-latency-us`, `-then-rx-turnaround-us`, `-get-rssi-reply-us`; `t_sync_us`,
   `t_main_start_us`, `t_main_end_us`.
7. **One spelling per thing in examples and prose.** The two io-homecontrol bands are `io2g4` and `io868`. A command
   that takes effect later is *waiting*. A *message* travels over the link in a *link frame*; a *frame* is on the air.
   A *port* is an implementation for a chip; a connector is a *serial port* or a *USB port*. The *device* is the whole
   co-processor.
8. **A name must be usable in every target the specification is compiled for.** `make check` compiles the generated
   C++ parser, so a reserved word fails there.

A conformance check is named by the group it belongs to: `C` for the checks common to every co-processor, `Q` for the
802.15.4 O-QPSK profile, `F` for `gfsk_raw`, each numbered from 1 without gaps. A new profile takes a new letter.

Kept as they were, on purpose: what §10.3 freezes (`hello`, the first three bytes of `ready`, the error code
`unknown_type`); `get_rssi` and `rssi`, because RSSI is the word of every chip datasheet; `has_strobe`, which the
Kaitai compiler needs distinct from the field `strobe`; `rx_min_psdu`, because a PSDU length is in bytes by definition.

## Consequences

- Protocol 0.9 applied the rules to everything that existed and changed no byte. The table of old and new names is
  `RENAMES_0_9` in `python/bridle/migrate.py`; the migration step, the names guard and the release notes read it.
- A new message, field, code or constant is reviewed against these rules. From 1.0 on a name is not changed any more:
  a better one is added and the old one deprecated (§10.2).
- The rules cover names. They do not decide what a field means; that stays in the specification.
