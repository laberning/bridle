# ADR 0001: One protocol for every band, with radios offering PHY profiles

**Status:** Accepted

## Context

A host such as [Home IO Control](https://github.com/laberning/home_io_control) speaks to radios it
cannot drive itself. io-homecontrol has a second radio variant: in the US, VELUX devices speak it on
2.4 GHz, as IEEE 802.15.4 O-QPSK frames with a non-standard start-of-frame delimiter (`0x56` instead
of `0xA7`). The io frames inside are the 868 MHz frames byte for byte, and the same cryptography
verifies them (corpus capture
[`velux_klr200_exchange_execute_open_2g4`](https://github.com/laberning/home_io_control/blob/main/tests/corpus/captures/exchange/velux_klr200_exchange_execute_open_2g4.yaml)).
Low-power receivers are woken by a train of short frames sent about once per millisecond, and idle
controllers hop between three channels every millisecond.

None of the sub-GHz transceivers a host reaches over SPI can send or receive 802.15.4 O-QPSK. A
2.4 GHz radio has to set the SFD, send the wake train with sub-millisecond timing and follow the idle
hopping, which a host behind a slow link cannot drive frame by frame.

## Options considered

- **A radio co-processor behind a UART, with a protocol of its own** (chosen). An nRF52840 sets the
  SFD in a documented register and times transmissions in hardware; the host keeps the application
  protocol and talks to it over two wires.
- **A host chip with a native 802.15.4 radio.** One chip, no second firmware. Rejected: the driver of
  the ESP32-C6 and C5 has no public way to set the SFD.
- **A transceiver on the host's SPI bus.** It would be one more driver in the host. Rejected: no
  end-user board carries one, and the wake train's timing would load the host's loop.
- **Spinel, the OpenThread radio co-processor protocol.** An existing protocol with existing firmware.
  Rejected: it has no custom SFD, no timed burst of frames and no receive-while-hopping, the three
  things this variant needs, and extending it would fork it.
- **A protocol for 2.4 GHz only.** Smaller, but a sub-GHz radio behind the same co-processor would
  need a second protocol or a new major version.

## Decision

The link between a host and a radio co-processor is the Bridle protocol, one message set for every
band.

- The co-processor has one or more radios. Each radio is listed in the handshake with the PHY
  profiles it speaks (`ieee802154_oqpsk_250k`, `gfsk_raw`), its capabilities and its limits.
- The co-processor is a set of raw radios: payloads in and out per profile, a per-packet preamble
  length, a timed burst of frames before a main frame (the strobe), receive while cycling through a
  frequency list (`rx_scan`), a retune guard while a frame arrives, timestamps. The host keeps
  everything above the air: the application framing, the checksums a profile does not cover, and every
  decision about when and where to send.
- Frequencies are in hertz, so a new band or a second radio is a new `phy_profile` value or a new
  descriptor, not a new major version.
- A co-processor must offer the UART binding and may add USB CDC-ACM. UART is the transport every
  candidate host and radio chip has, where USB host mode exists on few ESP32 variants. It also comes
  with a hardware reset line, the one recovery that works when the co-processor's firmware has hung.
- A `tx` carries an optional clear-channel check: the co-processor measures the target frequency right
  before the first frame and either sends or answers `error(channel_busy)` with the level, without a
  backoff of its own. The host keeps its retry policy.
- `log` carries debug text under rules: off until the host enables it, lowest queue priority, dropped
  before any received frame and counted, never acted on by a host.
- Versions are `major.minor`. While the major is 0 the protocol is in development: any change may
  break compatibility, and host and co-processor must match exactly. A small handshake (framing,
  `hello`, the start of `ready` and `error`) never changes, so any host can read any co-processor's
  version and refuse it clearly.

## Consequences

- Any firmware that passes the conformance checks for its profiles works with any conforming host.
- A 2.4 GHz installation needs a second board and a second firmware next to the host.
- A profile can be specified before anything implements it; its parameters are checked against the
  chips' datasheets again before version 1.0 freezes them.
