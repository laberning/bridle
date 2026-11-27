# ADR 0008: A receiver drops frames shorter than the host asked for

**Status:** Accepted

## Context

A transmitter that wants to wake a sleeping receiver sends a wake-up train: one short frame about every
millisecond, for about half a second. On `ieee802154_oqpsk_250k` every one of those frames reached the host
as a `rx_start` and an `rx_frame`, about 1 000 messages per second. A host that does any work per message, such
as writing a trace line at 115 200 baud, falls behind; its UART buffer overflows and real frames are lost.
One host was reset by its watchdog. The host drops those frames anyway, so the co-processor should not send
them. The co-processor also has to keep following the train: a radio that stays on a frequency while frames
arrive is how `rx_scan` finds the frame that follows.

## Options considered

- **Host-side filter only.** The frames still cross the link, and the host still reads and decodes each one.
  This is the cost that failed.
- **A baud minimum only.** The 460 800 baud rule of §2.1 carries the stream, but a host that wants to log, or
  that has a slower link, still pays for every frame.
- **A per-train event.** One message per train instead of one per frame. It needs the co-processor to know what
  a train is, which is knowledge of a particular protocol.
- **A prefix filter.** The host gives the leading bytes a frame must have. It is more selective, but it puts
  frame layout into the spec, and a receiver has to buffer the prefix before deciding.
- **A length threshold** (chosen). A frame's length is known at the `rx_start` point, needs no knowledge of
  any protocol, and a host knows its smallest frame.

A CCA window parameter and a longer default hold were not taken: neither reduces the message rate.

## Decision

- `ieee802154_oqpsk_250k` gains radio param `rx_min_psdu` (`0x0F`, u8, 0…127, default 0).
- A frame whose PHR length is below it produces no `rx_start`, no `rx_frame` and no `rx_abort`, whatever
  `event_mask` says. A short frame with a bad FCS is dropped as well.
- It is counted only in the new `stats.rx_short`, appended to the `stats` body.
- It still counts as a frame for `rx_scan`: it starts or restarts the hold.
- On a `gfsk_raw` radio the param is `unsupported`, as any param of another profile is. A profile param is
  reset by `phy_profile`, so a host sends it after `phy_profile` on every configuration.
- Informative host rule (§7): a host reads the link in bounded slices and keeps per-message work out of its
  main loop.

## Consequences

- A host that sets `rx_min_psdu` to its smallest frame is not affected by a foreign strobe; the 460 800 baud
  minimum stays for hosts that leave it at 0.
- The hold still follows the strobe, so an `rx_scan` stays on a busy frequency, and `rx_short` keeps the
  dropped frames visible.
- The spec names no protocol: the length is the only property used.
- A host that raises the threshold above a frame it needs loses that frame without any event; the counter is
  the only trace.
