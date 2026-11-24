# ADR 0009: A signal reading is fresh, never unknown, and its reply is bounded

**Status:** Accepted

## Context

`get_rssi` returned "the level" of a receiving radio and promised nothing about when the level was taken. Two ports
differed. One waited for its receiver to start and then sampled, so every reading was fresh. The other answered from a
value it refreshed in the background, and with a fixed level near the bottom of the range while no reading existed, after
a retune or after a send. That level was not marked as "unknown" on the wire, so a host that treated it as "no reading"
counted it as a quiet channel, and one that did not counted it as a real, very quiet reading. Either way a clear-channel
check of an io-homecontrol host (a series of readings about 1 ms apart,
[ADR 0096](https://github.com/laberning/home_io_control/blob/main/docs/adr/0096-the-hubs-requests-take-a-free-channel-and-are-never-forced-onto-a-busy-one.md)
of Home IO Control) could pass on a channel that carried a transmission, which only a co-processor's own `tx.cca` right
before the send would have caught. The
defect was not limited to the moments after a retune: a cached level is stale on a channel listened on for a long time
as well.

A series of readings a millisecond apart also needs the replies to come promptly, and a host must be able to rely on
that for any co-processor. A reply whose time is whatever the port happens to need is a timing a host cannot plan with.

## Options considered

- **Keep the reading unspecified and let each port document its settle time.** The host would carry one figure per
  firmware, which is what a protocol is meant to remove. The cached level would stay legal.
- **A level that means "unknown".** A reserved value (or a flag in the reply) saying that no reading exists. Every host then
  needs a rule for what to do with it, and a reading that is available but late is easier to give than a reply that says
  "ask again". A radio that cannot take a reading at all has `radio_fault`.
- **A cache with a stated maximum age.** The age is another per-port figure, and a reading 1 ms old is the wrong answer
  to a check that asks whether a carrier is on the air now.
- **One command that measures for a given time and reports the highest level** (`measure for this long`). It would save
  UART round trips, but both checks a host needs are readings spaced in time, which `get_rssi` already expresses once its
  reading is fresh. The host's rule for when a channel counts as free lives in the host, and a host would not use the new
  command. A feature no host uses is what [ADR 0012](0012-nothing-is-released-that-no-port-has-passed-a-check-for.md) keeps
  out of a release.

## Decision

- **The reading is taken after the command arrives**, on the frequency the radio receives on, with the receiver
  listening, and never from a value measured earlier: not from a cache, not from the previous frequency or state. The
  co-processor holds the reply until then. This holds right after a retune, right after a transmission and on a channel
  listened on for a long time alike, on every profile.
- **A reading behind a command that waits is refused.** One rule in README §2.2 covers every command that waits behind a
  frame in progress or a transmission (today an `rx_on` that retunes and an `rx_scan` behind a frame, and an `rx_on`,
  `rx_scan` or `idle` during a transmission): until it takes effect the radio is not in the state the host asked for,
  and a later `rx_on`, `rx_scan`, `idle` or `tx` replaces it unless it is refused (a `tx` answered `channel_busy` has
  begun and replaces it, [ADR 0010](0010-a-refused-command-changes-nothing.md)). `get_rssi` is answered `error(busy)` at once (the definition of
  `busy` is widened), instead of being held for as long as the frame lasts, which on `gfsk_raw` can be a second or more. The
  scenarios `get_rssi_behind_a_waiting_retune_is_busy` and `get_rssi_behind_a_waiting_scan_is_busy` and their `gfsk_` counterparts
  check it.
- **No value stands for "unknown".** `rssi_dbm` is a measurement. A radio that cannot take a reading answers
  `error(radio_fault)`.
- **Each profile states a `get_rssi` reply bound**, in the table of README §4: the time from the arrival of the command's
  last byte at the co-processor to the first byte of the reply being queued. The transit over the link and the host's
  processing are outside it. It is measured on the co-processor's own clock, on every port of the profile, and covers the
  wait for a receiver that is starting. The bound has no exception.
- **A conformance check holds a port to it** (C20 for 802.15.4, F10 for `gfsk_raw`; the external transmitter of README §11,
  `--ref-cmd`, supplies the carrier where the reference radio cannot send one): with the reference radio sending a
  carrier on the frequency from the moment the command arrives, a reading right after a retune, right after a send and on a
  channel listened on for a long time must all see it, and each reply must come within the bound. A figure that is not
  measured yet is a placeholder (`pending`) that the checker accepts and the release build refuses (ADR 0012).
- **A bridge firmware's own settle figures stay inside the firmware.** A host carries none of them.

## Consequences

- A host can build any channel check from readings, whatever co-processor it talks to, and a missing reading never has to
  be judged.
- A port that answered from a cache or with a level that meant "no reading" has to change, which is allowed in a 0.y
  version; a port that already waited for its receiver passes unchanged.
- The bound is a figure per profile in the specification and in the generated headers (`RSSI_REPLY_US`, present once it is
  stated), so a host's reply timeout is the bound plus its own transit, not a per-firmware constant.
- A host reading during an `rx_scan` gets the level of the frequency the scan is on at that moment, and `rssi` does not name
  it, so the host cannot attribute the reading to a channel and does not use it as the level of one; a host that needs a
  given frequency sends `rx_on` first. C20 and F10 check that a reading during a scan over one frequency is still fresh.
- A host that meets `busy` behind a waiting command asks again once the frame or transmission is over.
