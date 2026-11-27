# ADR 0003: A profile states what every radio of it does

**Status:** Accepted, amended by [ADR 0011](0011-antenna-and-front-end-control-are-retired.md) (the capabilities `antenna_diversity` and `fem_control` are retired)

## Context

Radio capabilities that mix what varies between radios with what every radio of a profile does let a
radio be non-conforming in ways no host can use. An optional capability for a behaviour the profile
requires (a custom SFD, while the `sfd` parameter is required before `tx`) would mean a radio without it
could never be configured; a capability named after an implementation shortcut rather than a behaviour,
or one repeating what `event_mask` already says, tells a host nothing. Two profiles also differ in more than
modulation: `gfsk_raw` has no framing and no CRC, so a wake-up is a long per-packet preamble, where
`ieee802154_oqpsk_250k` wakes a receiver with a strobe.

## Options considered

- **Capabilities for everything.** A capability is a promise a host may check before it relies on a
  behaviour. Where every radio of a profile does the same thing, a capability is a way to be
  non-conforming that no host can use.
- **A profile per chip.** Each chip would need its own profile and every host a table of chips.
  Radios differ in what they can do, not in what a profile means.

## Decision

- **A profile defines what every radio of it does.** The `.ksy` states, per profile, the events it
  sends, the FCS state its frames carry, the longest `then_rx` turnaround, the standard preamble and
  the start latencies (`rx_on` to listening, `tx` to main frame, with and without `cca`). The
  conformance checks test these once.
- **Radio capabilities exist only for what varies between radios**: `strobe`, `at_time`,
  `rx_scan`, `cca`. The radio descriptor adds `chip`,
  `max_preamble_bytes` and `strobe_jitter_us`, so a host checks "a preamble of up to 4096 bytes" at the
  handshake instead of at the first wake-up.
- **`gfsk_raw` is raw.** It sends a preamble, a sync word and the bytes it is given, and receives
  exactly `rx_capture_bytes` bytes behind the sync word, whatever they mean. The preamble length is per packet
  (`tx.preamble_bytes`; `0` is the profile's standard). Framing, whitening and checksums are the host's,
  which is what lets one radio carry a protocol such as 868 MHz io-homecontrol, whose frames the host
  encodes itself.
- **`rx_on(radio, freq_hz, force)` tunes and listens.** One command carries the frequency, the radio
  and whether to retune during a frame.

## Consequences

- A host reads the profile table once and relies on it for every radio that offers the profile.
- A new band is a new profile with its own parameters under the same message set.
- A radio that cannot do what its profile states is not a radio of that profile; it does not list it.
